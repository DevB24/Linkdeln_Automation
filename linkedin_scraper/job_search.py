"""Search LinkedIn jobs by designation and location, then apply with Easy Apply from your saved preferences.

    python -m linkedin_scraper.job_search setup
    python -m linkedin_scraper.job_search search             # list new matching jobs
    python -m linkedin_scraper.job_search search --dry-run   # fill every form, stop before Submit
    python -m linkedin_scraper.job_search search --apply     # submit, at most 5 applications per run
    python -m linkedin_scraper.job_search search --apply --resume-mode original  # upload the configured PDF/DOCX
    python -m linkedin_scraper.job_search search --apply --resume-mode tailored  # generate a PDF for each job
    python -m linkedin_scraper.job_search search --apply --days 3   # only jobs posted in the last 3 days
    python -m linkedin_scraper.job_search search --apply --min-company-members 50 --max-company-members 1000
    python -m linkedin_scraper.job_search tailor 4484922562  # make the resume for one job and show what changed
    python -m linkedin_scraper.job_search status
    python -m linkedin_scraper.job_search report             # Excel review sheet of every job and its status
    python -m linkedin_scraper.job_search report --company-sizes   # also read each company's size (uses your login)
    python -m linkedin_scraper.job_search answers            # answer the form questions earlier runs could not
    python -m linkedin_scraper.job_search answers --apply    # ...then apply again to the jobs they held

Apply and dry-run use the saved "tailor_resume" preference unless you pass --resume-mode. Original uses the PDF/DOCX
in "resume"; tailored uses job_data/resume_master.md and keeps the existing original-resume fallback.
With an LLM key in .env (LLM_API_KEY, or AZURE_OPENAI_*) the AI rewords it in the job's terms and adds skills closely
related to ones your roles and projects already show, every change checked against your resume (see llm_tailor.py;
--no-llm-tailor turns it off). Otherwise, or if that fails, it is only reordered (see tailor.py). Tailored PDFs keep
the original resume's file name and are saved in job_data/resumes/<company>/<job id>/.
A run never stops to ask anything. A form question that the preferences, facts
and resume cannot answer leaves that job as "Needs review" and is added, as soon as it is seen, to
job_data/pending_questions.json. When the run ends (in a terminal) you are asked each of those questions; your answers
are saved under "answers" in the preferences and every held job whose questions are now all answered is applied to
again, in the same run mode. Later, `answers --apply` (or `--dry-run`) asks the waiting questions and does the same.

Automating LinkedIn breaks its terms of service and can get the account restricted.
"""

import argparse
import asyncio
import json
import random
import re
import sqlite3
import sys
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from getpass import getpass
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

if __package__ in (None, ''):  # run as a file path: make the relative imports below work
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'linkedin_scraper'

from lxml import etree, html as lxml_html
from playwright.async_api import Error as PlaywrightError, Page

from . import company_size, easy_apply, llm_tailor, tailor as tailoring
from .core.auth import is_logged_in, load_credentials_from_env, login_with_credentials
from .core.browser import BrowserManager
from .core.exceptions import AuthenticationError, LinkedInScraperException, RateLimitError
from .facts import PROMPTS, Facts, derive_facts, parse_fact, plausible, validate_facts
from .resume import ResumeProfile, parse_resume, read_resume_text
from .sourcing.llm import LLMClient

MAX_APPLICATIONS = 1000
MAX_JOBS_PER_RUN = 30
MAX_FAILURES_IN_A_ROW = 3
MAX_POSTED_DAYS = 365
PAGES_PER_QUERY = 2
PAGE_SIZE = 10
VIEWPORT = {'width': 1400, 'height': 900}

GUEST_SEARCH = 'https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search'
GUEST_DETAIL = 'https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}'
WORK_TYPES = ('onsite', 'remote', 'hybrid')
LOCATION_ALIASES = {
    'banglore': 'Bengaluru', 'bangalore': 'Bengaluru', 'bengalore': 'Bengaluru',
    'gurgaon': 'Gurugram', 'bombay': 'Mumbai', 'madras': 'Chennai', 'calcutta': 'Kolkata',
}

FOUND = 'Found'
SEARCH, DRY_RUN, APPLY = 'search', 'dry-run', 'apply'
COUNTED = (easy_apply.APPLIED, easy_apply.UNCERTAIN)
MASTER_RESUME = 'resume_master.md'  # beside the preferences file
PENDING_QUESTIONS = 'pending_questions.json'  # beside the preferences file
TAILORED_RESUMES = 'resumes'  # folder, beside the preferences file
NEEDS_ANSWER = 'Needs your answer:'  # how easy_apply.apply describes a job held for an unanswered question
JOB_LINK = re.compile(r'https://www\.linkedin\.com/jobs/view/(\d+)/')


@dataclass
class JobPreferences:
    designations: List[str]
    locations: List[str]
    roles: List[str] = field(default_factory=list)
    work_types: List[str] = field(default_factory=lambda: ['remote'])
    resume: str = ''
    email: str = ''
    phone: str = ''
    answers: Dict[str, str] = field(default_factory=dict)
    max_applications: int = MAX_APPLICATIONS
    experience_years: Optional[float] = None  # overrides the years worked out from the resume
    extra_skills: List[str] = field(default_factory=list)  # skills you have that the resume does not show
    facts: Dict[str, Any] = field(default_factory=dict)  # pay, notice period, city: set once, used for every job
    tailor_resume: bool = True  # reorder the master resume to match each job's description before applying
    posted_within_days: Optional[int] = None  # only jobs posted in the last N days; None for any date
    # Only companies with this many associated members on LinkedIn ("N on LinkedIn" on a job page); None for no limit.
    min_company_members: Optional[int] = None
    max_company_members: Optional[int] = None

    def __post_init__(self):
        for values in (self.designations, self.locations):
            if not values or any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError('Provide at least one designation and location.')
        if not self.work_types or set(self.work_types) - set(WORK_TYPES):
            raise ValueError('Work types must be remote, onsite, or hybrid.')
        if type(self.max_applications) is not int or not 1 <= self.max_applications <= MAX_APPLICATIONS:
            raise ValueError('max_applications must be between 1 and 5.')
        if not isinstance(self.answers, dict) or any(
            not isinstance(key, str) or not isinstance(value, str) for key, value in self.answers.items()
        ):
            raise ValueError('Answers must map form questions to string answers.')
        validate_facts(self.facts)
        if self.experience_years is not None and (
            isinstance(self.experience_years, bool) or not isinstance(self.experience_years, (int, float))
            or not 0 <= self.experience_years <= 60
        ):
            raise ValueError('experience_years must be a number between 0 and 60.')
        if not isinstance(self.extra_skills, list) or any(not isinstance(skill, str) for skill in self.extra_skills):
            raise ValueError('extra_skills must be a list of skill names.')
        if not isinstance(self.tailor_resume, bool):
            raise ValueError('tailor_resume must be true or false.')
        if self.posted_within_days is not None and (
            type(self.posted_within_days) is not int or not 1 <= self.posted_within_days <= MAX_POSTED_DAYS
        ):
            raise ValueError(f'posted_within_days must be a whole number of days from 1 to {MAX_POSTED_DAYS}, or null.')
        for name in ('min_company_members', 'max_company_members'):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f'{name} must be a whole number of 0 or more, or null.')
        if (self.min_company_members is not None and self.max_company_members is not None
                and self.min_company_members > self.max_company_members):
            raise ValueError('min_company_members cannot be more than max_company_members.')

    @property
    def company_members_limited(self) -> bool:
        return self.min_company_members is not None or self.max_company_members is not None

    def company_members_reason(self, members: Optional[int]) -> str:
        """Why a company with this many associated members is left out; '' when it fits or the count is unknown."""
        if members is None:
            return ''
        if self.min_company_members is not None and members < self.min_company_members:
            return f'The company has {members:,} associated members; your minimum is {self.min_company_members:,}.'
        if self.max_company_members is not None and members > self.max_company_members:
            return f'The company has {members:,} associated members; your maximum is {self.max_company_members:,}.'
        return ''


@dataclass
class JobCard:
    job_id: str
    title: str
    company: str
    location: str
    posted: str = ''  # date LinkedIn gives for the posting, as YYYY-MM-DD
    company_url: str = ''
    found_by: str = ''  # the designation and location whose search listed it

    @property
    def url(self) -> str:
        return f'https://www.linkedin.com/jobs/view/{self.job_id}/'

    @property
    def label(self) -> str:
        return f'{self.title} @ {self.company}' if self.company else self.title


class ApplicationTracker:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(path))
        self.connection.execute(
            'CREATE TABLE IF NOT EXISTS applications '
            '(url TEXT PRIMARY KEY, title TEXT, status TEXT, detail TEXT, updated TEXT)'
        )
        self.connection.commit()

    @staticmethod
    def _kind(status: Optional[str]) -> Optional[str]:
        if status is None:
            return None
        for kind in (easy_apply.NEEDS_REVIEW, easy_apply.SKIPPED):
            if status.startswith(kind):
                return kind
        return status

    def status(self, url: str) -> Optional[str]:
        row = self.connection.execute('SELECT status FROM applications WHERE url = ?', (url,)).fetchone()
        return self._kind(row[0]) if row else None

    def record(self, url: str, title: str, status: str, detail: str = '') -> None:
        with self.connection:
            self.connection.execute(
                'INSERT OR REPLACE INTO applications VALUES (?, ?, ?, ?, ?)',
                (url, title, status, detail, datetime.now(timezone.utc).isoformat()),
            )

    def reserve(self, url: str, title: str) -> bool:
        """Mark the job as submitted-but-unconfirmed right before the Submit click, so a crash is never retried."""
        with self.connection:
            if self.status(url) in easy_apply.FINAL_STATUSES:
                return False
            self.connection.execute(
                'INSERT OR REPLACE INTO applications VALUES (?, ?, ?, ?, ?)',
                (url, title, easy_apply.UNCERTAIN, 'Submitting. If the run stopped here, check LinkedIn.',
                 datetime.now(timezone.utc).isoformat()),
            )
        return True

    def should_skip(self, url: str, mode: str = APPLY, retry: bool = False) -> bool:
        status = self.status(url)
        if status is None:
            return False
        if status in easy_apply.FINAL_STATUSES:
            return True
        if retry:
            return False
        if status == FOUND:
            return mode == SEARCH
        if status == easy_apply.READY:
            return mode != APPLY
        return True

    def rows(self):
        return self.connection.execute(
            'SELECT title, status, url, detail FROM applications ORDER BY updated DESC'
        ).fetchall()

    def entries(self):
        return self.connection.execute(
            'SELECT url, title, status, detail, updated FROM applications ORDER BY updated DESC'
        ).fetchall()

    def counts(self) -> Dict[str, int]:
        totals: Dict[str, int] = {}
        for (status,) in self.connection.execute('SELECT status FROM applications'):
            kind = self._kind(status) or ''
            totals[kind] = totals.get(kind, 0) + 1
        return totals

    def waiting_for_answers(self) -> List[Tuple[str, str]]:
        """(url, title) of every job held only because a form question had no answer."""
        return [(url, title) for url, title, status, detail, _updated in self.entries()
                if self._kind(status) == easy_apply.NEEDS_REVIEW and (detail or '').startswith(NEEDS_ANSWER)]

    def close(self):
        self.connection.close()


def _say(text: str) -> None:
    encoding = sys.stdout.encoding or 'utf-8'
    print(text.encode(encoding, 'replace').decode(encoding), flush=True)


async def _polite(low: float = 2.0, high: float = 4.0) -> None:
    await asyncio.sleep(random.uniform(low, high))


def canonical_location(name: str) -> str:
    name = name.strip()
    return LOCATION_ALIASES.get(name.casefold(), name)


def _company_url(href: str) -> str:
    """A company's LinkedIn page without tracking parameters; '' for any link that is not one."""
    parts = urlsplit(href.strip())
    host = parts.netloc.casefold()
    if parts.scheme != 'https' or not (host == 'linkedin.com' or host.endswith('.linkedin.com')):
        return ''
    return f'https://www.linkedin.com{parts.path}' if re.fullmatch(r'/company/[\w%.-]+/?', parts.path) else ''


def parse_cards(markup: str) -> List[JobCard]:
    if not markup.strip():
        return []
    try:
        root = lxml_html.fragment_fromstring(markup, create_parent='div')
    except etree.ParserError:  # LinkedIn sometimes answers with no elements at all, e.g. a bare doctype
        return []
    cards = []
    for node in root.xpath('.//div[starts-with(@data-entity-urn, "urn:li:jobPosting:")]'):
        job_id = node.get('data-entity-urn', '').rsplit(':', 1)[-1]
        if not job_id.isdigit():
            continue

        def text(path: str) -> str:
            return ' '.join(''.join(node.xpath(path)).split())

        posted = text('.//time/@datetime')
        company_link = text('.//h4[contains(@class, "base-search-card__subtitle")]//a/@href')
        cards.append(JobCard(
            job_id,
            text('.//h3[contains(@class, "base-search-card__title")]//text()'),
            text('.//h4[contains(@class, "base-search-card__subtitle")]//text()'),
            text('.//span[contains(@class, "job-search-card__location")]//text()'),
            posted if re.fullmatch(r'\d{4}-\d{2}-\d{2}', posted) else '',
            _company_url(company_link),
        ))
    return cards


def parse_description(markup: str) -> str:
    if not markup.strip():
        return ''
    try:
        root = lxml_html.fromstring(markup)
    except etree.ParserError:
        return ''
    nodes = root.xpath('//div[contains(@class, "show-more-less-html__markup")]')
    return ' '.join(nodes[0].text_content().split()) if nodes else ''


def skill_hits(text: str, skills: List[str]) -> List[str]:
    found = []
    for skill in skills:
        skill = skill.strip()
        if skill and re.search(rf'(?<![\w+#]){re.escape(skill)}(?![\w+#])', text, re.I):
            found.append(skill)
    return found


async def _fetch(page: Page, url: str, params: Optional[dict] = None) -> str:
    target = f'{url}?{urlencode(params)}' if params else url
    for attempt in range(3):
        response = await page.context.request.get(target, timeout=30000)
        if response.status in (429, 999):
            raise RateLimitError('LinkedIn is limiting requests. Wait about an hour, then run again.', 3600)
        if response.ok:
            return await response.text()
        if response.status in (400, 404):
            return ''
        await asyncio.sleep(2 ** attempt)
    return ''


def _posted_too_long_ago(card: JobCard, days: Optional[int]) -> bool:
    """True when the card's own posting date is older than the period, with a day of slack for time zones."""
    if not days or not card.posted:
        return False
    try:
        return (date.today() - date.fromisoformat(card.posted)).days > days + 1
    except ValueError:  # LinkedIn's date is in the right shape but not a real day: keep the job
        return False


async def find_jobs(page: Page, preferences: JobPreferences, *, easy_apply: bool = True,
                    pages: int = PAGES_PER_QUERY, days: Optional[int] = None) -> AsyncIterator[JobCard]:
    """Yield jobs from every designation and location, reading one result page of each search before the next page
    of any, so a limit on the number of jobs cannot be used up by the first search.

    `days` keeps only jobs posted that recently (0 for any date); by default the preferences' `posted_within_days`.
    LinkedIn's public search ignores the work type, so that is checked on each job's own page instead.
    """
    days = preferences.posted_within_days if days is None else days
    seen = set()
    searches = [(designation, location) for designation in preferences.designations for location in preferences.locations]
    for start in range(0, pages * PAGE_SIZE, PAGE_SIZE):
        more = []
        for designation, location in searches:
            params = {'keywords': designation, 'location': canonical_location(location), 'start': start}
            if easy_apply:
                params['f_AL'] = 'true'
            if days:
                params['f_TPR'] = f'r{days * 86400}'
            cards = parse_cards(await _fetch(page, GUEST_SEARCH, params))
            for card in cards:
                if card.job_id not in seen and not _posted_too_long_ago(card, days):
                    seen.add(card.job_id)
                    card.found_by = f'{designation} | {location}'
                    yield card
            if len(cards) >= PAGE_SIZE:
                more.append((designation, location))
            await _polite(1.0, 2.0)
        searches = more
        if not searches:
            break


@dataclass
class RunSummary:
    counts: Dict[str, int] = field(default_factory=dict)
    unanswered: List[str] = field(default_factory=list)
    stopped: str = ''

    def count(self, status: str) -> None:
        self.counts[status] = self.counts.get(status, 0) + 1


class PendingQuestions:
    """Questions nothing could answer, saved to a JSON file the moment a job asks them, so you can answer them
    after the run (or later with the `answers` command) even if the run stops early."""

    def __init__(self, path: Path):
        self.path = path
        self._items: List[Dict[str, Any]] = []
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                loaded = []
            self._items = [item for item in loaded if isinstance(item, dict) and isinstance(item.get('question'), str)
                           and item['question'].strip()] if isinstance(loaded, list) else []

    def __len__(self) -> int:
        return len(self._items)

    def questions(self) -> List[Dict[str, Any]]:
        return [dict(item) for item in self._items]

    def add(self, questions: List[easy_apply.Question], job: str = '') -> None:
        for question in questions:
            item = next((item for item in self._items if item['question'] == question.label), None)
            if item is None:
                item = {'question': question.label, 'options': [], 'jobs': [],
                        'first_seen': datetime.now(timezone.utc).isoformat(timespec='seconds')}
                self._items.append(item)
            item['options'] = list(question.options) or list(item.get('options') or [])
            if job and job not in item.setdefault('jobs', []):
                item['jobs'].append(job)
        if questions:
            self.save()

    def remove(self, question: str) -> None:
        self._items = [item for item in self._items if item['question'] != question]
        self.save()

    def job_urls(self) -> set:
        """Links of the jobs that still wait for at least one of these questions."""
        return {match.group(0) for item in self._items for job in item.get('jobs') or []
                for match in [JOB_LINK.search(job)] if match}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + '.tmp')
        temporary.write_text(json.dumps(self._items, indent=2, ensure_ascii=False), encoding='utf-8')
        temporary.replace(self.path)


def answered_jobs(tracker: ApplicationTracker, pending: PendingQuestions) -> List[JobCard]:
    """The held jobs none of whose questions still wait for an answer, ready to be applied to again."""
    waiting = pending.job_urls()
    cards = []
    for url, label in tracker.waiting_for_answers():
        match = JOB_LINK.fullmatch(url)
        if match and url not in waiting:
            title, _, company = label.rpartition(' @ ')
            cards.append(JobCard(match.group(1), title or label, company if title else '', ''))
    return cards


def load_profile(preferences: JobPreferences) -> Optional[ResumeProfile]:
    """Read the resume into a profile. Contact details in the preferences win over the resume's."""
    if not preferences.resume:
        return None
    profile = parse_resume(read_resume_text(preferences.resume))
    profile.override_years = preferences.experience_years
    profile.declared = list(preferences.extra_skills)
    profile.__post_init__()
    return profile


_WORK_TYPE_JS = r'''() => {
  const lines = ((document.querySelector('main') || document.body).innerText || '').split('\n').map(s => s.trim());
  const end = lines.findIndex(line => /^about the job$/i.test(line));
  return lines.slice(0, end < 0 ? 40 : end).find(line => /^(on-?site|remote|hybrid)$/i.test(line)) || '';
}'''


async def job_work_type(page: Page) -> str:
    """'onsite', 'remote' or 'hybrid' as LinkedIn labels the open job at the top of its page; '' when it shows none."""
    try:
        await page.get_by_text('About the job', exact=True).first.wait_for(timeout=12000)
        label = (await page.evaluate(_WORK_TYPE_JS)).casefold()
    except PlaywrightError:
        return ''
    return 'onsite' if label.startswith('on') else label


async def company_members(page: Page, company: str, sizes: Optional[company_size.CompanySizes]) -> Optional[int]:
    """The company's associated members, from the saved sizes or else the open job page; None when LinkedIn hides it."""
    known = sizes.get(company) if sizes and company else None
    if known and isinstance(known.get('members'), int):
        return known['members']
    size, members = await company_size.read_company_size(page)
    try:
        await page.evaluate('() => window.scrollTo(0, 0)')  # back to the Easy Apply button
    except PlaywrightError:
        pass
    if sizes is not None and company and (size or members is not None):
        sizes.remember(company, size, members)
        sizes.save()
    return members


async def _applicant_for(applicant: easy_apply.Applicant, tailor: tailoring.ResumeTailor, card: JobCard,
                         description: str) -> Tuple[easy_apply.Applicant, str]:
    """The applicant with a resume made for this job. Any problem leaves your own resume in place, with the reason."""
    try:
        made = await tailor.for_job(card.job_id, card.company, description)
    except (tailoring.TailorError, OSError) as error:
        return applicant, f'Your own resume was sent: {error}'
    if made is None:
        return applicant, 'Your own resume was sent: nothing in it matches this job text.'
    return replace(applicant, resume=str(made.path)), made.note


async def search_and_apply(page: Page, preferences: JobPreferences, tracker: ApplicationTracker,
                           mode: str = SEARCH, retry: bool = False,
                           say: Callable[[str], None] = _say,
                           profile: Optional[ResumeProfile] = None,
                           tailor: Optional[tailoring.ResumeTailor] = None,
                           sizes: Optional[company_size.CompanySizes] = None,
                           pending: Optional[PendingQuestions] = None,
                           cards: Optional[List[JobCard]] = None) -> RunSummary:
    """Work through matching jobs. `max_applications` counts submissions, not attempts.

    `sizes` keeps the associated-member counts read for the company size limits, so each company is read once.
    `pending` collects, as the run goes, the questions you have no answer for yet.
    `cards` applies to just these jobs instead of searching, for example the ones held until you answered questions.
    """
    summary = RunSummary()
    applicant = easy_apply.Applicant(
        preferences.phone or (profile.phone if profile else ''), preferences.email or (profile.email if profile else ''),
        preferences.resume, preferences.answers, profile, Facts(preferences.facts, preferences.work_types),
    )
    examined = failures = submitted = 0

    async def given() -> AsyncIterator[JobCard]:
        for card in cards or []:
            yield card

    async for card in (given() if cards is not None else find_jobs(page, preferences)):
        if tracker.should_skip(card.url, mode, retry):
            continue
        if examined >= MAX_JOBS_PER_RUN:
            summary.stopped = f'Stopped after looking at {MAX_JOBS_PER_RUN} jobs. Run again to continue.'
            break
        examined += 1

        if mode == SEARCH:
            tracker.record(card.url, card.label, FOUND, card.location)
            summary.count(FOUND)
            say(f'{FOUND:<20} {card.label} | {card.location} | {card.url}')
            continue

        description = ''
        if preferences.roles or tailor:
            description = parse_description(await _fetch(page, GUEST_DETAIL.format(card.job_id)))
        if preferences.roles and description and not skill_hits(f'{card.title} {description}', preferences.roles):
            tracker.record(card.url, card.label, easy_apply.SKIPPED, 'None of your skills appear in the job text.')
            summary.count(easy_apply.SKIPPED)
            say(f'{easy_apply.SKIPPED:<20} {card.label} | none of your skills appear in the job text')
            continue

        try:
            await page.goto(card.url, wait_until='domcontentloaded', timeout=45000)
            await easy_apply.check_access(page)
            kind = await job_work_type(page)
            if kind and kind not in preferences.work_types:
                failures = 0
                reason = f'This job is {kind}; your preferences allow {", ".join(preferences.work_types)}.'
                tracker.record(card.url, card.label, easy_apply.SKIPPED, reason)
                summary.count(easy_apply.SKIPPED)
                say(f'{easy_apply.SKIPPED:<20} {card.label} | {reason}')
                continue
            if preferences.company_members_limited:
                reason = preferences.company_members_reason(await company_members(page, card.company, sizes))
                if reason:
                    failures = 0
                    tracker.record(card.url, card.label, easy_apply.SKIPPED, reason)
                    summary.count(easy_apply.SKIPPED)
                    say(f'{easy_apply.SKIPPED:<20} {card.label} | {reason}')
                    continue
            job_applicant, resume_note = applicant, ''
            if tailor and description:
                job_applicant, resume_note = await _applicant_for(applicant, tailor, card, description)
            result = await easy_apply.apply(
                page, job_applicant, lambda card=card: tracker.reserve(card.url, card.label), dry_run=mode == DRY_RUN,
            )
        except AuthenticationError:
            raise
        except (PlaywrightError, asyncio.TimeoutError) as error:
            failures += 1
            reason = ' '.join(str(error).split())[:160]
            if tracker.status(card.url) != easy_apply.UNCERTAIN:
                tracker.record(card.url, card.label, easy_apply.NEEDS_REVIEW, f'Browser error: {reason}')
            summary.count(easy_apply.NEEDS_REVIEW)
            say(f'{easy_apply.NEEDS_REVIEW:<20} {card.label} | browser error: {reason}')
            if failures >= MAX_FAILURES_IN_A_ROW:
                summary.stopped = f'Stopped after {MAX_FAILURES_IN_A_ROW} browser errors in a row.'
                break
            continue

        failures = 0
        notes = [result.detail] if result.detail else []
        if resume_note:
            notes.append(resume_note)
        if result.claims:
            notes.append('From your resume and saved facts: ' + '; '.join(result.claims))
        tracker.record(card.url, card.label, result.status, ' | '.join(notes))
        summary.count(result.status)
        summary.unanswered.extend(question for question in result.unanswered if question not in summary.unanswered)
        if pending is not None and result.questions:
            pending.add(result.questions, f'{card.label} | {card.url}')
        shown = 'Ready (NOT submitted: dry run)' if result.status == easy_apply.READY else result.status
        say(f'{shown:<20} {card.label} | {card.location} | {card.url}'
            + ''.join(f'\n{"":<20} {note}' for note in notes))

        if result.status in COUNTED or (mode == DRY_RUN and result.status == easy_apply.READY):
            submitted += 1
            if result.status == easy_apply.UNCERTAIN:
                summary.stopped = 'Stopped because a submission could not be confirmed. Check LinkedIn first.'
                break
            if submitted >= preferences.max_applications:
                summary.stopped = f'Reached the limit of {preferences.max_applications} applications for this run.'
                break
        await _polite()
    return summary


def save_preferences(preferences: JobPreferences, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(preferences), indent=2), encoding='utf-8')


def remember_facts(preferences: JobPreferences) -> List[str]:
    """Keep what earlier answers already say (pay, notice period) as facts. Returns what was added."""
    added = []
    for key, value in derive_facts(preferences.answers).items():
        if key not in preferences.facts:
            preferences.facts[key] = value
            added.append(f'{key}={value}')
    return added


def _split(value: str) -> List[str]:
    return [part.strip() for part in value.split(',') if part.strip()]


def _number(prompt: str, default: int) -> int:
    reply = input(prompt).strip()
    return int(reply) if reply else default


def collect_facts(preferences: JobPreferences) -> None:
    """Ask once for what never changes between jobs. Enter keeps the value shown."""
    _say('Facts used on every form. Press Enter to keep the value in brackets or to leave one blank.')
    for key, prompt in PROMPTS.items():
        while True:
            shown = preferences.facts.get(key)
            if isinstance(shown, bool):
                shown = 'yes' if shown else 'no'
            reply = input(f'{prompt} [{"" if shown is None else shown}]: ').strip()
            if not reply:
                break
            try:
                preferences.facts[key] = parse_fact(key, reply)
                break
            except ValueError as error:
                _say(f'  {error}')
    unit = input('When a form asks for pay without saying lakhs or rupees, type lakhs (12) or rupees (1200000)? '
                 f'[{preferences.facts.get("pay_unit", "")}] (lpa/inr): ').strip().casefold()
    if unit in ('lpa', 'inr'):
        preferences.facts['pay_unit'] = unit


def collect_preferences() -> JobPreferences:
    print('Example: Backend Engineer | Python, Django | Bengaluru, Pune | remote, hybrid')
    preferences = JobPreferences(
        designations=_split(input('Designations (comma separated): ')),
        roles=_split(input('Skills or roles a job must mention, at least one (comma separated, optional): ')),
        locations=_split(input('Locations (comma separated): ')),
        work_types=[value.lower() for value in _split(input('Work types: remote, onsite, hybrid [remote]: ') or 'remote')],
        resume=input('Resume PDF/DOCX path: ').strip().strip('"'),
        email=input('Contact email (used only when LinkedIn leaves it empty): ').strip(),
        phone=input('Mobile number (country code allowed, e.g. +91...): ').strip(),
        max_applications=_number(f'Applications per run, 1-{MAX_APPLICATIONS} [{MAX_APPLICATIONS}]: ', MAX_APPLICATIONS),
        posted_within_days=_number(f'Only jobs posted in the last N days, 1-{MAX_POSTED_DAYS}, 0 for any date [0]: ', 0) or None,
        min_company_members=_number('Only companies with at least N associated members on LinkedIn, Enter for no '
                                    'minimum: ', 0) or None,
        max_company_members=_number('Only companies with at most N associated members on LinkedIn, Enter for no '
                                    'maximum: ', 0) or None,
    )
    print('\nSaved answers for form questions (optional). Use a phrase from the question, e.g.')
    print('  Question phrase: years of experience with Python   Answer: 3')
    while True:
        phrase = input('Question phrase (Enter to finish): ').strip()
        if not phrase:
            collect_facts(preferences)
            return preferences
        preferences.answers[phrase] = input('Answer: ').strip()


def _settled(question: Dict[str, Any], answers: Dict[str, str]) -> bool:
    """True when a saved answer now fits the question, so it no longer needs asking."""
    saved = easy_apply.match_answer(question['question'], answers)
    return saved is not None and easy_apply.fits(saved, question.get('options') or []) and plausible(
        question['question'], saved)


def answer_pending(preferences_path: Path, pending: PendingQuestions,
                   ask: Optional[Callable[[str], str]] = None, say: Callable[[str], None] = _say,
                   sending: bool = False) -> int:
    """Ask for each question a run could not answer and save the replies under "answers". Returns how many were saved.

    The preferences are read again from the file, so options given for one run only are never written to it.
    `sending` says the jobs that asked them are applied to again straight after, instead of how to do it later.
    """
    ask = ask or input
    preferences = JobPreferences(**json.loads(preferences_path.read_text(encoding='utf-8')))
    for question in pending.questions():
        if _settled(question, preferences.answers):
            pending.remove(question['question'])
    waiting = pending.questions()
    if not waiting:
        say('No form questions are waiting for your answer.')
        return 0
    say(f'\n{len(waiting)} form question(s) had no answer during the run. Type each answer, press Enter to keep it '
        f'for later, or type q to stop. Answers are saved to {preferences_path}.')
    answered = 0
    for number, question in enumerate(waiting, 1):
        label, options = question['question'], question.get('options') or []
        say(f'\n[{number}/{len(waiting)}] {label}')
        if options:
            say('  Options: ' + ', '.join(options))
        jobs = question.get('jobs') or []
        if jobs:
            say('  Asked by: ' + '; '.join(jobs[:3]) + (f' and {len(jobs) - 3} more' if len(jobs) > 3 else ''))
        while True:
            reply = ask('  Answer: ').strip()
            if not reply or reply.casefold() == 'q':
                break
            index = easy_apply.choose_option(reply, options) if options else None
            if options and index is None:
                say('  That is not one of the options. Type one of them, or press Enter to skip.')
                continue
            reply = options[index] if index is not None else reply
            if not plausible(label, reply):
                say('  That looks like the wrong unit for this question (lakhs vs rupees, or days vs months). '
                    'Try again, or press Enter to skip.')
                continue
            break
        if reply.casefold() == 'q':
            break
        if not reply:
            continue
        preferences.answers[label] = reply
        save_preferences(preferences, preferences_path)
        pending.remove(label)
        answered += 1
    if answered and not sending:
        say(f'\nSaved {answered} answer(s). Apply again to the jobs that asked them with: '
            'python -m linkedin_scraper.job_search answers --apply')
    if len(pending):
        say(f'{len(pending)} question(s) still wait in {pending.path}. Answer them any time with: '
            'python -m linkedin_scraper.job_search answers --apply')
    return answered


async def _sign_in(browser: BrowserManager, args) -> Page:
    page = browser.page
    if args.session.exists():
        await browser.load_session(str(args.session))
        page = browser.page
        await page.goto('https://www.linkedin.com/feed/', wait_until='domcontentloaded')
    if not await is_logged_in(page):
        email, password = load_credentials_from_env()
        if not email or not password:
            if args.non_interactive:
                raise ValueError('Provide a valid session or local LINKEDIN_EMAIL/LINKEDIN_PASSWORD.')
            email = email or input('LinkedIn login email (not saved): ').strip()
            password = password or getpass('LinkedIn password (hidden, not saved): ')
        await login_with_credentials(page, email, password, warm_up=False)
    await easy_apply.check_access(page)
    if not await is_logged_in(page):
        raise AuthenticationError('Could not verify the LinkedIn login. Nothing was submitted.')
    return page


def _report(summary: RunSummary, mode: str, pending: Optional[PendingQuestions] = None,
            resume_mode: Optional[str] = None) -> None:
    if not summary.counts:
        _say('No new matching jobs. Try other designations or locations, or run with --retry.')
    else:
        _say('\nSummary: ' + ', '.join(f'{status} {count}' for status, count in sorted(summary.counts.items())))
    if summary.stopped:
        _say(summary.stopped)
    if summary.unanswered:
        _say('\nYour preferences have no answer for these questions, so the jobs that asked them were left unsent '
             '(nothing is asked or guessed during a run). Add each one under "answers" in the preferences file, or '
             'list skills you really have under "extra_skills" to answer every question about them, then run again '
             'with --retry:')
        for question in summary.unanswered:
            _say(f'  - {question}')
        if pending is not None and len(pending):
            _say(f'They are saved in {pending.path}. You will be asked for them now when running in a terminal, and '
                 'the jobs applied to again with your answers; or any time later with: '
                 'python -m linkedin_scraper.job_search answers --apply')
    if mode == SEARCH:
        _say('\nNothing was submitted. Add --dry-run to test the forms, or --apply to submit.')
    elif mode == DRY_RUN:
        ready = summary.counts.get(easy_apply.READY, 0)
        _say(f'\nDRY RUN: {ready} form(s) are complete but NOTHING WAS SUBMITTED. This mode never clicks Submit.')
        resume_option = f' --resume-mode {resume_mode}' if resume_mode else ''
        _say(f'To send them for real run: python -m linkedin_scraper.job_search search --apply{resume_option}')


def _llm_tailor(args) -> Optional[llm_tailor.LlmTailor]:
    """The AI tailor when an LLM key is set in .env and --no-llm-tailor was not given."""
    if getattr(args, 'no_llm_tailor', False):
        return None
    client = LLMClient.from_env()
    return llm_tailor.LlmTailor(client) if client else None


async def _open_tailor(stack: AsyncExitStack, preferences: JobPreferences, args,
                       mode: str) -> Optional[tailoring.ResumeTailor]:
    """A resume tailor, or None when this run does not apply, tailoring is off, or there is no master resume."""
    if mode == SEARCH or not preferences.tailor_resume:
        return None
    master_path = args.preferences.with_name(MASTER_RESUME)
    if not master_path.is_file():
        _say(f'Your resume will be sent as it is: {master_path} does not exist. See linkedin_scraper/tailor.py for '
             'how to make it.')
        return None
    master = tailoring.read_master(master_path)
    renderer = await stack.enter_async_context(tailoring.PdfRenderer())
    folder = master_path.with_name(TAILORED_RESUMES)
    llm = _llm_tailor(args)
    if llm:
        _say(f'Your resume will be tailored to each job by AI ({llm.client.model} via {llm.client.provider}) from '
             f'{master_path}: wording follows the job and related skills may be added; nothing is invented. If that '
             'fails it is only reordered.')
    else:
        _say(f'Your resume will be reordered for each job from {master_path} (nothing is added to it).')
    _say(f"Each copy keeps your resume's file name and is saved in {folder / '<company>' / '<job id>'}")
    return tailoring.ResumeTailor(master, renderer, folder, Path(preferences.resume).name, llm)


async def run(preferences: JobPreferences, args, tracker: ApplicationTracker, mode: str,
              profile: Optional[ResumeProfile] = None, cards: Optional[List[JobCard]] = None,
              follow_up: bool = False) -> None:
    """Search and apply, or with `cards` apply to just those jobs. With `follow_up`, once that is done the questions
    nothing could answer are asked, and every job they held is applied to again with your answers."""
    if preferences.posted_within_days:
        days = preferences.posted_within_days
        _say(f'Only jobs posted in the last {days} day{"" if days == 1 else "s"} are considered.')
    sizes = None
    if preferences.company_members_limited and mode != SEARCH:
        low, high = preferences.min_company_members, preferences.max_company_members
        limit = (f'{low:,} to {high:,}' if low is not None and high is not None
                 else f'at least {low:,}' if low is not None else f'at most {high:,}')
        _say(f'Only companies with {limit} associated members on LinkedIn; jobs whose company shows no count are kept.')
        sizes = company_size.CompanySizes(args.preferences.with_name(company_size.FILE_NAME))
    async with AsyncExitStack() as stack:
        tailor = await _open_tailor(stack, preferences, args, mode)
        browser = await stack.enter_async_context(BrowserManager(headless=args.headless, viewport=VIEWPORT))
        page = await _sign_in(browser, args)
        pending = PendingQuestions(args.preferences.with_name(PENDING_QUESTIONS))
        if cards is None:
            summary = await search_and_apply(page, preferences, tracker, mode, args.retry, profile=profile,
                                             tailor=tailor, sizes=sizes, pending=pending)
            _report(summary, mode, pending, args.resume_mode)
            if summary.counts.get(easy_apply.UNCERTAIN):
                return  # never send more until you have checked LinkedIn
        while cards is None or cards:
            if cards is None:
                if not (follow_up and len(pending)):
                    break
                if not answer_pending(args.preferences, pending, sending=True):
                    break
                cards = answered_jobs(tracker, pending)
                if not cards:
                    break
            # The answers were saved to the file; this run's own options (cap, days, resume mode) stay as they are.
            saved = json.loads(args.preferences.read_text(encoding='utf-8'))
            preferences.answers = dict(saved.get('answers') or {})
            _say(f'\nApplying again to {len(cards)} job(s) with your answers'
                 + (' (DRY RUN: nothing is submitted)' if mode == DRY_RUN else '') + ':')
            summary = await search_and_apply(page, preferences, tracker, mode, retry=True, profile=profile,
                                             tailor=tailor, sizes=sizes, pending=pending, cards=cards)
            _report(summary, mode, pending, args.resume_mode)
            if summary.counts.get(easy_apply.UNCERTAIN):
                return
            cards = None


async def look_up_company_sizes(session: Path, targets, sizes: company_size.CompanySizes, limit: int,
                                headless: bool = False, non_interactive: bool = False) -> int:
    """Read the size of the companies the cache lacks, from one of each one's job pages. Returns how many were read."""
    async with BrowserManager(headless=headless, viewport=VIEWPORT) as browser:
        page = await _sign_in(browser, argparse.Namespace(session=session, non_interactive=non_interactive))
        return await company_size.look_up(page, targets, sizes, limit, _say)


def _saved_resume_name(preferences_path: Path) -> str:
    """The file name of your resume as saved in the preferences, or '' when there are none yet."""
    try:
        saved = json.loads(preferences_path.read_text(encoding='utf-8')).get('resume')
    except (OSError, ValueError, AttributeError):
        return ''
    return Path(saved).name if isinstance(saved, str) else ''


async def preview_tailor(args) -> None:
    """Make the resume for one job without applying, so it can be read before a run sends it."""
    job = re.search(r'\d{6,}', args.job or '')
    master_path = args.preferences.with_name(MASTER_RESUME)
    if not job:
        raise ValueError('Give the job link or number, for example: python -m linkedin_scraper.job_search tailor 4484922562')
    if not master_path.is_file():
        raise ValueError(f'{master_path} does not exist. See linkedin_scraper/tailor.py for how to make it.')
    master = tailoring.read_master(master_path)
    async with tailoring.PdfRenderer() as renderer:
        markup = await _fetch(renderer.page, GUEST_DETAIL.format(job.group(0)))
        description = parse_description(markup)
        if not description:
            raise ValueError('That job page could not be read.')
        title, company = tailoring.parse_job_header(markup)
        made = await tailoring.ResumeTailor(master, renderer, master_path.with_name(TAILORED_RESUMES),
                                            _saved_resume_name(args.preferences), _llm_tailor(args)).for_job(
            job.group(0), company, description)
    _say(f'{title or "Job"} @ {company or "?"}')
    if made is None:
        _say('Nothing in your resume matches this job text, so your own resume would be sent as it is.')
    else:
        _say(made.note)
        for line in made.details:
            _say(line)
        _say(f'Open it to check what would be sent: {made.path}')


def _posted_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        days = 0
    if not 1 <= days <= MAX_POSTED_DAYS:
        raise argparse.ArgumentTypeError(f'{value!r} is not a whole number of days from 1 to {MAX_POSTED_DAYS}')
    return days


def _members(value: str) -> int:
    try:
        number = int(value.replace(',', ''))
    except ValueError:
        number = -1
    if number < 0:
        raise argparse.ArgumentTypeError(f'{value!r} is not a whole number of 0 or more')
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Search LinkedIn jobs and apply with Easy Apply.')
    parser.add_argument('command', choices=['setup', 'search', 'status', 'report', 'profile', 'facts', 'tailor',
                                            'answers'],
                        nargs='?', default='search')
    parser.add_argument('job', nargs='?', help='Job link or number, for the tailor command.')
    parser.add_argument('--preferences', type=Path, default=Path('job_data/preferences.json'))
    parser.add_argument('--tracker', type=Path, default=Path('job_data/applications.sqlite3'))
    parser.add_argument('--session', type=Path, default=Path('linkedin_session.json'))
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--apply', action='store_true', help='Submit Easy Apply applications.')
    action.add_argument('--dry-run', action='store_true', help='Complete forms but never click Submit.')
    parser.add_argument('--max', type=int, choices=range(1, MAX_APPLICATIONS + 1), metavar='1-5',
                        help='Applications for this run (default: from preferences, at most 5).')
    parser.add_argument('--days', type=_posted_days, metavar=f'1-{MAX_POSTED_DAYS}',
                        help='Only jobs posted in the last N days (default: from preferences, otherwise any date).')
    parser.add_argument('--min-company-members', type=_members, metavar='N',
                        help='Apply only where the company has at least N associated members on LinkedIn '
                             '(default: from preferences). Jobs whose company shows no count are kept.')
    parser.add_argument('--max-company-members', type=_members, metavar='N',
                        help='Apply only where the company has at most N associated members on LinkedIn '
                             '(default: from preferences). Jobs whose company shows no count are kept.')
    parser.add_argument('--retry', action='store_true', help='Revisit jobs that earlier needed review or were skipped.')
    resume_mode = parser.add_mutually_exclusive_group()
    resume_mode.add_argument('--resume-mode', choices=('original', 'tailored'),
                             help='Resume to use for apply or dry-run (default: saved tailor_resume preference).')
    resume_mode.add_argument('--no-tailor', dest='resume_mode', action='store_const', const='original',
                             help='Alias for --resume-mode original.')
    parser.add_argument('--no-llm-tailor', action='store_true',
                        help='Only reorder the resume for each job; do not let the AI reword it.')
    parser.add_argument('--non-interactive', action='store_true',
                        help='Fail instead of prompting for setup or a LinkedIn login (for scheduled runs).')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--company-sizes', action='store_true',
                        help="With report: also read each company's size (employees and members on LinkedIn) from one "
                             'of its job pages, using your saved login.')
    parser.add_argument('--max-companies', type=int, default=company_size.MAX_LOOKUPS, choices=range(1, 201),
                        metavar='1-200', help='Companies to read per run with --company-sizes.')
    args = parser.parse_args(argv)
    mode = APPLY if args.apply else DRY_RUN if args.dry_run else SEARCH
    tracker = None
    cards = None  # with `answers --apply` or `--dry-run`: the held jobs to apply to again instead of searching
    try:
        if args.command == 'status':
            tracker = ApplicationTracker(args.tracker)
            for title, status, url, detail in tracker.rows():
                _say(f'{status:<22} {title} | {url}' + (f' | {detail}' if detail else ''))
            _say('\n' + ', '.join(f'{status} {count}' for status, count in sorted(tracker.counts().items())))
            _say('The same list as an Excel sheet: python -m linkedin_scraper.job_search report')
            return 0
        if args.command == 'report':
            from . import job_report  # not at the top: job_report needs job_export, which imports this module
            tracker = ApplicationTracker(args.tracker)
            entries = tracker.entries()
            if not entries:
                _say('The tracker has no jobs yet. Run a search first.')
                return 0
            target = args.tracker.with_suffix('.xlsx')
            sizes = company_size.CompanySizes(args.preferences.with_name(company_size.FILE_NAME))
            if args.company_sizes:
                try:
                    found = asyncio.run(look_up_company_sizes(
                        args.session, job_report.lookup_targets(entries), sizes, args.max_companies,
                        args.headless, args.non_interactive))
                    _say(f'Read the size of {found} compan{"y" if found == 1 else "ies"}.')
                except (LinkedInScraperException, PlaywrightError, ValueError) as error:
                    _say(f'Company sizes were not read: {error}')
            saved = job_report.write_report(entries, target, sizes)
            _say(f'Saved {len(entries)} jobs to {saved}')
            _say(', '.join(f'{status} {count}' for status, count in sorted(tracker.counts().items())))
            if saved != target:
                _say(f'{target} is open in another program, so a copy was saved instead.')
            if not args.company_sizes and any(
                    company and sizes.get(company) is None for company, _url in job_report.lookup_targets(entries)):
                _say('Company Size and Associated Members are blank for companies not read yet. Add --company-sizes '
                     'to read them from LinkedIn (uses your saved login).')
            _say('Filter the Status column. The Questions sheet lists what left jobs unsent: add each answer under '
                 '"answers" in the preferences file, then run with --retry.')
            return 0
        if args.command == 'tailor':
            asyncio.run(preview_tailor(args))
            return 0
        if args.command == 'answers':
            if args.non_interactive:
                raise ValueError('Run the answers command in a terminal.')
            if not args.preferences.exists():
                raise ValueError('Run setup first to save your preferences.')
            pending = PendingQuestions(args.preferences.with_name(PENDING_QUESTIONS))
            answer_pending(args.preferences, pending, sending=mode != SEARCH)
            if mode == SEARCH:
                return 0
            tracker = ApplicationTracker(args.tracker)
            cards = answered_jobs(tracker, pending)
            if not cards:
                _say('No held job has all its questions answered yet, so nothing was applied to.')
                return 0
        if args.command == 'setup' or not args.preferences.exists():
            if args.non_interactive:
                raise ValueError('Run setup interactively first to save your preferences.')
            preferences = collect_preferences()
            save_preferences(preferences, args.preferences)
            _say(f'Preferences saved: {args.preferences}')
            if args.command == 'setup':
                return 0
        else:
            preferences = JobPreferences(**json.loads(args.preferences.read_text(encoding='utf-8')))
        added = remember_facts(preferences)
        if added:
            save_preferences(preferences, args.preferences)
            _say('Saved as facts from your earlier answers: ' + ', '.join(added))
        if args.max:  # options for this run only: applied after the save, so they are never written to the file
            preferences.max_applications = args.max
        if args.days:
            preferences.posted_within_days = args.days
        if args.min_company_members is not None or args.max_company_members is not None:
            preferences = replace(preferences, **{
                name: value for name, value in (('min_company_members', args.min_company_members),
                                                ('max_company_members', args.max_company_members))
                if value is not None})
        if args.command == 'facts':
            if args.non_interactive:
                raise ValueError('Run the facts command in a terminal.')
            collect_facts(preferences)
            save_preferences(preferences, args.preferences)
            _say(f'Saved to {args.preferences}')
            return 0
        if mode != SEARCH or args.command == 'profile':
            resume = Path(preferences.resume).expanduser().resolve()
            allowed = ('.pdf', '.docx', '.txt') if args.command == 'profile' else ('.pdf', '.docx')
            if not preferences.resume or not resume.is_file() or resume.suffix.lower() not in allowed:
                raise ValueError('Set "resume" in the preferences to an existing PDF or DOCX file.')
            preferences.resume = str(resume)
        profile = load_profile(preferences) if mode != SEARCH or args.command == 'profile' else None
        if args.command == 'profile':
            for line in profile.summary():
                _say(line)
            if preferences.facts:
                _say('Facts: ' + ', '.join(f'{key}={value}' for key, value in sorted(preferences.facts.items())))
            else:
                _say('Facts: none yet. Run the facts command once to save pay, notice period and city.')
            _say('\nForms are answered from this. To correct it, set "experience_years" or add skills you really have '
                 'to "extra_skills" in the preferences file.')
            return 0
        if mode != SEARCH and args.resume_mode is not None:
            preferences.tailor_resume = args.resume_mode == 'tailored'
        tracker = tracker or ApplicationTracker(args.tracker)
        # The run itself never waits for you; the questions it collected are asked only once it has finished.
        follow_up = mode != SEARCH and not args.non_interactive and sys.stdin.isatty()
        asyncio.run(run(preferences, args, tracker, mode, profile, cards=cards, follow_up=follow_up))
        return 0
    except KeyboardInterrupt:
        _say('Interrupted. Progress so far is saved in the tracker.')
        return 130
    except (ValueError, TypeError, OSError, LinkedInScraperException, PlaywrightError) as error:
        _say(f'Stopped: {error}')
        return 2
    finally:
        if tracker:
            tracker.close()


if __name__ == '__main__':
    raise SystemExit(main())
