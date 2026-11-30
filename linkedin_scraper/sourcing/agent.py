"""The sourcing agent: LinkedIn search (or the user's list) -> profile visits -> one AI scoring call -> tracker."""

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from playwright.async_api import Page

from ..core.exceptions import AuthenticationError, RateLimitError, RestrictedAccountError, ScrapingError
from ..models.candidate import Candidate, HiringRequirement, PersonSearchResult
from ..models.person import Education, Experience, Person
from ..scrapers.people_search import PeopleSearchScraper, normalize_profile_url
from ..scrapers.person import PersonScraper
from .candidates import company_from_text
from .config import SourcingConfig
from .llm import LLMClient
from .requirement import default_search_queries
from .scoring import detect_open_to_work, last_role_end, score_candidates, score_rules, years_of_experience
from .tracker import CandidateTracker
from .vocabulary import location_matches

logger = logging.getLogger(__name__)

_SIGNAL_RANK = {"None found": 0, "Likely": 1, "Confirmed": 2}


@dataclass
class SourcingReport:
    """What a run found, scored and saved, and why a search stopped."""

    candidates: List[Candidate] = field(default_factory=list)
    queries_run: List[str] = field(default_factory=list)
    pages_loaded: int = 0
    profiles_enriched: int = 0
    skipped_known: int = 0
    skipped_location: int = 0
    skipped_excluded: int = 0
    blocked: bool = False
    stopped_reason: Optional[str] = None
    tracker_path: Optional[Path] = None
    new_in_tracker: int = 0


def _clean_company(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    return re.split(r"\s+[·•]\s+", name.strip())[0] or None


def _experience_line(exp: Experience) -> str:
    company = _clean_company(exp.institution_name) or ""
    dates = " - ".join(d for d in (exp.from_date, exp.to_date) if d)
    if exp.duration:
        dates = f"{dates} · {exp.duration}" if dates else exp.duration
    line = " — ".join(p for p in (exp.position_title, company) if p)
    if dates:
        line += f" ({dates})"
    if exp.description:
        line += f": {' '.join(exp.description.split())[:300]}"
    return line


def _education_line(edu: Education) -> str:
    return " — ".join(p for p in (edu.degree, edu.institution_name) if p)


class SourcingAgent:
    """
    Finds and scores candidates for a hiring requirement.

    Example:
        agent = SourcingAgent(requirement, SourcingConfig(), llm=LLMClient.from_env())
        async with BrowserManager(headless=False) as browser:
            await browser.load_session("linkedin_session.json")
            report = await agent.search(browser.page)   # LinkedIn search
        report = agent.run(load_candidates("candidates.csv"))   # or your own list
    """

    def __init__(
        self,
        requirement: HiringRequirement,
        config: Optional[SourcingConfig] = None,
        llm: Optional[LLMClient] = None,
        tracker: Optional[CandidateTracker] = None,
    ):
        self.requirement = requirement
        self.config = config or SourcingConfig()
        self.llm = llm
        self.tracker = tracker or CandidateTracker(self.config.tracker_path)

    async def search(self, page: Page) -> SourcingReport:
        """Run the requirement's LinkedIn search queries, open the top profiles, then score and track."""
        report = SourcingReport()
        known = self.tracker.known_urls()
        candidates = [self._from_search(r) for r in await self._search(page, known, report)]
        if candidates and not report.blocked and self.config.enrich_limit > 0:
            # Open the most promising profiles first; this ranking uses keyword rules, not the AI model.
            candidates.sort(key=lambda c: score_rules(c, self.requirement).percent, reverse=True)
            dropped = await self._enrich(page, candidates[: self.config.enrich_limit], known, report)
            candidates = [c for c in candidates if c.profile_url not in dropped]
        return self.run(candidates, report)

    def run(self, candidates: List[Candidate], report: Optional[SourcingReport] = None) -> SourcingReport:
        """Score the whole list (one AI call, or keyword rules without a model) and update the tracker."""
        report = report or SourcingReport()
        kept = [c for c in candidates if not self._is_excluded(c.company, c.headline, c.summary)]
        report.skipped_excluded += len(candidates) - len(kept)
        for candidate, fit in zip(kept, score_candidates(kept, self.requirement, self.llm)):
            candidate.fit = fit
        kept.sort(key=lambda c: c.fit.percent, reverse=True)

        report.candidates = kept
        report.new_in_tracker = self.tracker.upsert(kept)
        if kept:
            report.tracker_path = self.tracker.save()
        return report

    async def _search(self, page: Page, known: Set[str], report: SourcingReport) -> List[PersonSearchResult]:
        scraper = PeopleSearchScraper(page, debug_dir=self.config.debug_dir)
        allowed = self.requirement.candidate_locations + self.requirement.nearby_locations
        found: Dict[str, PersonSearchResult] = {}
        seen: Set[str] = set()
        queries = self.requirement.search_queries or default_search_queries(self.requirement)

        for number, query in enumerate(queries, 1):
            if len(found) >= self.config.max_candidates or report.pages_loaded >= self.config.max_search_pages:
                break
            report.queries_run.append(query)
            for page_number in range(1, self.config.pages_per_query + 1):
                if report.pages_loaded >= self.config.max_search_pages:
                    break
                if report.pages_loaded:
                    await self._pause(self.config.search_delay)
                report.pages_loaded += 1
                try:
                    results = await scraper.search_page(query, page_number)
                except (RateLimitError, RestrictedAccountError) as e:
                    report.blocked = True
                    report.stopped_reason = f"Search stopped: {e}"
                    return list(found.values())

                new = 0
                for result in results:
                    if result.profile_url in seen:
                        continue
                    seen.add(result.profile_url)
                    if result.profile_url in known:
                        report.skipped_known += 1
                    elif not location_matches(result.location, allowed):
                        report.skipped_location += 1
                    elif self._is_excluded(result.headline, result.summary):
                        report.skipped_excluded += 1
                    else:
                        found[result.profile_url] = result
                        new += 1
                logger.info(
                    f"Search {number}/{len(queries)} {query} (page {page_number}): "
                    f"{len(results)} profiles, {new} new, {len(found)} total"
                )
                if len(results) < 10 or len(found) >= self.config.max_candidates:
                    break

        return list(found.values())[: self.config.max_candidates]

    async def _enrich(
        self, page: Page, candidates: List[Candidate], known: Set[str], report: SourcingReport
    ) -> Set[str]:
        """Open each profile for experience, education and the Open-to-Work badge.

        Returns URLs to drop (profiles that turned out to be already tracked).
        """
        scraper = PersonScraper(page)
        dropped: Set[str] = set()
        for number, candidate in enumerate(candidates, 1):
            await self._pause(self.config.profile_delay)
            logger.info(f"Opening profile {number}/{len(candidates)}: {candidate.name}")
            try:
                person = await scraper.scrape_summary(candidate.profile_url)
            except ScrapingError as e:
                cause = e.__context__
                if isinstance(cause, (RateLimitError, AuthenticationError)):
                    report.blocked = True
                    report.stopped_reason = f"Stopped opening profiles: {cause}"
                    logger.warning(report.stopped_reason)
                    break
                logger.warning(f"Could not open {candidate.profile_url}: {e}")
                continue

            canonical = normalize_profile_url(page.url)
            if canonical and canonical != candidate.profile_url:
                if canonical in known:
                    dropped.add(candidate.profile_url)
                    report.skipped_known += 1
                    continue
                candidate.profile_url = canonical
            self._apply_profile(candidate, person)
            report.profiles_enriched += 1
        return dropped

    def _from_search(self, result: PersonSearchResult) -> Candidate:
        signal, evidence = detect_open_to_work(result.open_to_work_hint, [result.headline, result.summary])
        return Candidate(
            name=result.name,
            profile_url=result.profile_url,
            headline=result.headline,
            company=company_from_text(result.headline) or company_from_text(result.summary),
            location=result.location,
            source=result.source,
            summary=result.summary,
            open_to_work=signal,
            open_to_work_evidence=evidence,
        )

    def _apply_profile(self, candidate: Candidate, person: Person) -> None:
        candidate.headline = candidate.headline or person.headline
        candidate.location = candidate.location or person.location
        candidate.about = person.about
        candidate.experience_lines = [_experience_line(e) for e in person.experiences[:10]]
        candidate.education_lines = [line for line in map(_education_line, person.educations[:5]) if line]
        candidate.company = _clean_company(person.company) or candidate.company
        candidate.years_experience = years_of_experience(person.experiences)

        signal, evidence = detect_open_to_work(
            person.open_to_work, [candidate.headline, person.about], last_role_end(person.experiences)
        )
        if _SIGNAL_RANK[signal] > _SIGNAL_RANK.get(candidate.open_to_work, 0):
            candidate.open_to_work, candidate.open_to_work_evidence = signal, evidence

    async def _pause(self, delay: Tuple[float, float]) -> None:
        await asyncio.sleep(random.uniform(*delay))

    def _is_excluded(self, *texts: Optional[str]) -> bool:
        blob = " ".join(t for t in texts if t).lower()
        return any(
            re.search(rf"(?<!\w){re.escape(c.lower())}(?!\w)", blob) for c in self.requirement.exclude_companies
        )


def iter_follow_ups(tracker: CandidateTracker) -> Iterable[str]:
    for row, days, action in tracker.follow_ups():
        yield f"{row.get('Candidate')} (contacted {days} days ago): {action}"
