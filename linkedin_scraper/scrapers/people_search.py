"""
People search scraper for LinkedIn.

Runs a LinkedIn people search and extracts name, headline (designation),
location and profile URL from each result card.
"""
import asyncio
import json
import logging
import random
import re
from pathlib import Path
from typing import Iterable, List, Optional
from urllib.parse import urlencode

from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError

from ..callbacks import ProgressCallback, SilentCallback
from ..core.exceptions import RateLimitError, RestrictedAccountError
from ..models.candidate import PersonSearchResult
from .base import BaseScraper

logger = logging.getLogger(__name__)

SEARCH_URL = "https://www.linkedin.com/search/results/people/"

_PROFILE_URL_RE = re.compile(r"(?:^|linkedin\.com)/in/([^/?#\s]+)", re.I)
_VIEW_PROFILE_RE = re.compile(r"View\s+(.+?)[’']s\s+profile", re.I)
_DEGREE_TEXT_RE = re.compile(r"\s*[•·]?\s*(1st|2nd|3rd\+?)\s+degree connection", re.I)
_DEGREE_BADGE_RE = re.compile(r"(?:^|\s*[•·])\s*(1st|2nd|3rd\+?)\s*$", re.I)
_SUMMARY_RE = re.compile(r"^(current|past|summary|skills)\s*:", re.I)
_OPEN_TO_WORK_RE = re.compile(r"#?open[\s_-]?to[\s_-]?work", re.I)
_NOISE_RE = re.compile(
    r"^(connect|follow|following|message|pending|send inmail|view profile|see more|show more|"
    r"premium|verified|hiring|provides services|"
    r"status is (online|offline|away|reachable)|\d[\d,.]*k?\s+followers?)$",
    re.I,
)
_LIMIT_PHRASES = ("commercial use limit", "monthly limit for profile searches")

# Accounts LinkedIn doesn't trust yet see every result as an anonymous "LinkedIn Member".
_ACCOUNT_STATE_JS = """
() => {
  const root = document.querySelector('main') || document.body;
  const lines = (root.innerText || '').split('\\n').map(l => l.trim());
  return {
    hidden: lines.filter(l => l === 'LinkedIn Member').length,
    unconfirmed: /confirm your email address/i.test(document.body.innerText || ''),
  };
}
"""

# Collect raw cards in the browser; parsing stays in Python so it can be unit tested.
_EXTRACT_CARDS_JS = """
() => {
  const root = document.querySelector('main') || document.body;
  const hasProfileLink = el => !!el.querySelector('a[href*="/in/"]');
  const selectors = [
    '[data-chameleon-result-urn*="urn:li:member"]',
    '[data-view-name="search-entity-result-universal-template"]',
    'li.reusable-search__result-container',
    '[role="listitem"]',
  ];
  let cards = [];
  for (const sel of selectors) {
    cards = Array.from(root.querySelectorAll(sel)).filter(hasProfileLink);
    if (cards.length) break;
  }
  if (!cards.length) {
    const tops = new Set();
    for (const a of root.querySelectorAll('a[href*="/in/"]')) {
      let li = a.closest('li'), top = null;
      while (li) { top = li; li = li.parentElement ? li.parentElement.closest('li') : null; }
      if (top) tops.add(top);
    }
    cards = Array.from(tops);
  }
  cards = cards.filter(c => !cards.some(o => o !== c && o.contains(c)));
  return cards.map(c => {
    const links = Array.from(c.querySelectorAll('a[href*="/in/"]'));
    const named = links.find(a => (a.innerText || '').trim()) || links[0];
    const hidden = named.querySelector('span[aria-hidden="true"]');
    return {
      href: named.href,
      link_text: ((hidden || named).innerText || '').trim(),
      text: c.innerText || '',
      image_texts: Array.from(c.querySelectorAll('img'))
        .map(i => `${i.alt || ''} ${i.title || ''}`.trim())
        .filter(Boolean),
    };
  });
}
"""


def normalize_profile_url(href: str) -> Optional[str]:
    """Return ``https://www.linkedin.com/in/<slug>/`` for a profile link, else None."""
    match = _PROFILE_URL_RE.search(href or "")
    if not match:
        return None
    return f"https://www.linkedin.com/in/{match.group(1)}/"


def _clean_line(line: str) -> str:
    line = _VIEW_PROFILE_RE.sub("", line)
    line = _DEGREE_TEXT_RE.sub("", line)
    line = _DEGREE_BADGE_RE.sub("", line)
    return re.sub(r"\s+", " ", line).strip(" •·\u200b")


def _is_noise(line: str) -> bool:
    return bool(_NOISE_RE.match(line)) or "mutual connection" in line.lower()


def parse_search_card(
    href: str,
    text: str,
    link_text: str = "",
    image_texts: Iterable[str] = (),
) -> Optional[PersonSearchResult]:
    """
    Parse one people-search result card.

    Args:
        href: Profile link of the card
        text: Visible text of the card (innerText)
        link_text: Visible text of the name link
        image_texts: alt/title texts of images in the card

    Returns:
        PersonSearchResult, or None for cards without a usable profile/name
    """
    url = normalize_profile_url(href)
    if not url:
        return None

    raw_lines = [line.strip() for line in (text or "").splitlines() if line.strip()]

    name = None
    for line in raw_lines:
        match = _VIEW_PROFILE_RE.search(line)
        if match:
            name = match.group(1).strip()
            break
    if not name and link_text:
        candidate = _clean_line(link_text.splitlines()[0])
        if candidate and not _is_noise(candidate) and len(candidate) <= 80:
            name = candidate

    lines = [cleaned for cleaned in (_clean_line(line) for line in raw_lines) if cleaned]
    if not name:
        name = next((line for line in lines if not _is_noise(line)), None)
    if not name or name.lower() == "linkedin member":
        return None

    open_to_work = any(_OPEN_TO_WORK_RE.search(t) for t in image_texts)
    summary = None
    content: List[str] = []
    for line in lines:
        if line == name:
            continue
        if _OPEN_TO_WORK_RE.fullmatch(line):
            open_to_work = True
            continue
        if _is_noise(line):
            continue
        if _SUMMARY_RE.match(line):
            summary = summary or line
            continue
        content.append(line)

    headline = content[0] if content else None
    location = content[1] if len(content) > 1 else None
    if headline and _OPEN_TO_WORK_RE.search(headline):
        open_to_work = True

    return PersonSearchResult(
        name=name,
        profile_url=url,
        headline=headline,
        location=location,
        summary=summary,
        open_to_work_hint=open_to_work,
    )


class PeopleSearchScraper(BaseScraper):
    """
    Scraper for LinkedIn people search results.

    Example:
        async with BrowserManager(headless=False) as browser:
            await browser.load_session("linkedin_session.json")
            scraper = PeopleSearchScraper(browser.page)
            people = await scraper.search('"ML Engineer" LangChain Ahmedabad', max_pages=2)
            for p in people:
                print(p.name, p.headline, p.profile_url)
    """

    def __init__(
        self,
        page: Page,
        callback: Optional[ProgressCallback] = None,
        min_delay: float = 3.0,
        max_delay: float = 6.0,
        debug_dir: Optional[str] = None,
    ):
        """
        Initialize people search scraper.

        Args:
            page: Playwright page object
            callback: Optional progress callback
            min_delay: Minimum pause between result pages (seconds)
            max_delay: Maximum pause between result pages (seconds)
            debug_dir: If set, saves page HTML here when no cards could be parsed
        """
        super().__init__(page, callback or SilentCallback())
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.debug_dir = debug_dir

    @staticmethod
    def build_search_url(
        keywords: str, page_number: int = 1, geo_urn: Optional[str] = None
    ) -> str:
        """Build a people search URL. ``geo_urn`` is a LinkedIn geo id, e.g. from a filtered search URL."""
        params = {"keywords": keywords, "origin": "GLOBAL_SEARCH_HEADER"}
        geo_id = re.search(r"(\d+)\D*$", str(geo_urn)) if geo_urn else None
        if geo_id:
            params["geoUrn"] = json.dumps([geo_id.group(1)])
            params["origin"] = "FACETED_SEARCH"
        if page_number > 1:
            params["page"] = str(page_number)
        return f"{SEARCH_URL}?{urlencode(params)}"

    async def search(
        self,
        keywords: str,
        geo_urn: Optional[str] = None,
        max_pages: int = 1,
        limit: Optional[int] = None,
    ) -> List[PersonSearchResult]:
        """
        Search people on LinkedIn across one or more result pages.

        Args:
            keywords: Search keywords (LinkedIn supports quotes, AND, OR, NOT)
            geo_urn: Optional LinkedIn geo id to filter by location
            max_pages: Maximum number of result pages to load
            limit: Maximum number of results to return

        Returns:
            Unique search results in page order
        """
        await self.callback.on_start("PeopleSearch", keywords)
        results: List[PersonSearchResult] = []
        seen = set()

        for page_number in range(1, max_pages + 1):
            if page_number > 1:
                await asyncio.sleep(random.uniform(self.min_delay, self.max_delay))
            page_results = await self.search_page(keywords, page_number, geo_urn)
            new = [r for r in page_results if r.profile_url not in seen]
            for result in new:
                seen.add(result.profile_url)
                results.append(result)
            await self.callback.on_progress(
                f"Page {page_number}: {len(new)} new profiles", int(100 * page_number / max_pages)
            )
            if not new or (limit and len(results) >= limit):
                break

        results = results[:limit] if limit else results
        await self.callback.on_complete("PeopleSearch", results)
        return results

    async def search_page(
        self, keywords: str, page_number: int = 1, geo_urn: Optional[str] = None
    ) -> List[PersonSearchResult]:
        """
        Load a single people search result page and parse its cards.

        Raises:
            AuthenticationError: If the session is not logged in
            RateLimitError: On checkpoints, CAPTCHAs or LinkedIn's search limit
            RestrictedAccountError: If LinkedIn hides every result from this account
        """
        url = self.build_search_url(keywords, page_number, geo_urn)
        await self.navigate_and_wait(url)
        await self.ensure_logged_in()
        await self._check_search_limit()

        try:
            await self.page.wait_for_selector('main a[href*="/in/"]', timeout=15000)
        except PlaywrightTimeoutError:
            await self._check_hidden_results()
            logger.info(f"No people results for '{keywords}' (page {page_number})")
            await self._dump_debug_html(keywords, page_number)
            return []

        await self.wait_and_focus(1)
        await self.scroll_page_to_bottom(pause_time=1, max_scrolls=3)

        cards = await self.page.evaluate(_EXTRACT_CARDS_JS)
        results: List[PersonSearchResult] = []
        seen = set()
        for card in cards:
            result = parse_search_card(
                card.get("href", ""),
                card.get("text", ""),
                card.get("link_text", ""),
                card.get("image_texts", []),
            )
            if result and result.profile_url not in seen:
                seen.add(result.profile_url)
                results.append(result)

        if not results:
            await self._dump_debug_html(keywords, page_number)
        logger.info(f"'{keywords}' page {page_number}: {len(results)} profiles")
        return results

    async def _check_hidden_results(self) -> None:
        try:
            state = await self.page.evaluate(_ACCOUNT_STATE_JS)
        except Exception:
            return
        if not state.get("hidden"):
            return
        reason = " LinkedIn also says the account's email address isn't confirmed." if state.get("unconfirmed") else ""
        raise RestrictedAccountError(
            f"LinkedIn showed {state['hidden']} results but hid every name and profile link ('LinkedIn Member').{reason} "
            "This happens when the signed-in account is new, unverified or has no connections. Confirm the "
            "account's email, complete its profile and add connections, or log in with an established account "
            "and save a new session (python samples/create_session.py)."
        )

    async def _check_search_limit(self) -> None:
        try:
            body = (await self.page.locator("body").inner_text(timeout=2000)).lower()
        except Exception:
            return
        if any(phrase in body for phrase in _LIMIT_PHRASES):
            raise RateLimitError(
                "LinkedIn people-search limit reached for this account. "
                "Searches resume when LinkedIn resets the limit.",
                suggested_wait_time=24 * 3600,
            )

    async def _dump_debug_html(self, keywords: str, page_number: int) -> None:
        if not self.debug_dir:
            return
        try:
            folder = Path(self.debug_dir)
            folder.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "_", keywords.lower()).strip("_")[:60]
            path = folder / f"people_search_{slug}_p{page_number}.html"
            path.write_text(await self.page.content(), encoding="utf-8")
            logger.warning(f"No result cards parsed; saved page HTML to {path}")
        except Exception as e:
            logger.debug(f"Could not save debug HTML: {e}")
