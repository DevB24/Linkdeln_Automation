"""A company's size as LinkedIn shows it on a job page: "11-50 employees" and "24 on LinkedIn" (its associated members).

LinkedIn blocks automated visits to company pages, but the job page of a logged-in member has an "About the company"
block with both numbers. They are kept by company name in job_data/companies.json, so a sheet can show them without
another visit.
"""

import asyncio
import json
import random
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from playwright.async_api import Error as PlaywrightError, Page

from . import easy_apply

FILE_NAME = 'companies.json'  # beside the preferences file
MAX_LOOKUPS = 30  # companies read per run
MAX_FAILURES_IN_A_ROW = 3
SCROLL_STEPS = 8  # the block loads as the page is scrolled down to it

_SIZE = re.compile(r'\d[\d,]*(?:\s*[-\u2013]\s*\d[\d,]*|\+)? employees', re.I)
_MEMBERS = re.compile(r'([\d,]+) on LinkedIn', re.I)
_LINES_JS = r'''() => ((document.querySelector('main') || document.body).innerText || '')
  .split('\n').map(line => line.replace(/\s+/g, ' ').trim()).filter(Boolean)'''


def parse_block(lines: List[str]) -> Tuple[str, Optional[int]]:
    """The size range and the member count in the "About the company" block of a job page's text lines."""
    for number, line in enumerate(lines):
        if line.casefold() != 'about the company':
            continue
        size, members = '', None
        for text in lines[number + 1:number + 16]:
            if not size and _SIZE.fullmatch(text):
                size = text
            found = _MEMBERS.fullmatch(text)
            if members is None and found:
                members = int(found.group(1).replace(',', ''))
        return size, members
    return '', None


async def read_company_size(page: Page) -> Tuple[str, Optional[int]]:
    """The size range and member count on the open job page, scrolling down for them; ('', None) when not shown."""
    try:
        for step in range(SCROLL_STEPS + 1):
            size, members = parse_block(await page.evaluate(_LINES_JS))
            if size or members is not None:
                return size, members
            if step < SCROLL_STEPS:
                await page.mouse.wheel(0, 700)
                await page.wait_for_timeout(600)
    except PlaywrightError:
        pass
    return '', None


class CompanySizes:
    """The sizes read so far, by company name."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: Dict[str, Dict[str, Any]] = {}
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if isinstance(saved, dict):
            self.data = {key: value for key, value in saved.items() if isinstance(value, dict)}

    @staticmethod
    def key(company: Any) -> str:
        return ' '.join(str(company or '').casefold().split())

    def get(self, company: Any) -> Optional[Dict[str, Any]]:
        return self.data.get(self.key(company))

    def remember(self, company: str, size: str, members: Optional[int]) -> None:
        self.data[self.key(company)] = {
            'company': company, 'size': size, 'members': members, 'read': date.today().isoformat()}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding='utf-8')


async def look_up(page: Page, targets: Iterable[Tuple[Any, Any]], sizes: CompanySizes, limit: int,
                  say: Callable[[str], None]) -> int:
    """Read the size of up to `limit` companies the cache lacks, each from one of its job pages (needs a login).

    `targets` are (company name, job link) pairs, the ones that matter most first. Returns how many were read.
    """
    tried = set()
    found = failures = 0
    for company, url in targets:
        key = sizes.key(company)
        if not key or not url or key in tried or sizes.get(company) is not None:
            continue
        if len(tried) >= limit:
            break
        tried.add(key)
        try:
            await page.goto(str(url), wait_until='domcontentloaded', timeout=45000)
            await easy_apply.check_access(page)
            size, members = await read_company_size(page)
        except (PlaywrightError, asyncio.TimeoutError) as error:
            failures += 1
            say(f'{company}: not read ({" ".join(str(error).split())[:100]})')
            if failures >= MAX_FAILURES_IN_A_ROW:
                say(f'Stopped after {MAX_FAILURES_IN_A_ROW} failures in a row.')
                break
            continue
        failures = 0
        if size or members is not None:
            sizes.remember(str(company), size, members)
            sizes.save()
            found += 1
            say(f'{company}: {size or "size not shown"}, '
                f'{f"{members:,}" if members is not None else "?"} on LinkedIn')
        else:
            say(f'{company}: LinkedIn shows no size on this job page')
        await asyncio.sleep(random.uniform(2.0, 4.0))
    return found
