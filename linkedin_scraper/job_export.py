"""Search LinkedIn for jobs from your saved preferences and save them, with their links, to an Excel file.

    python -m linkedin_scraper.job_export                        # adds new jobs to job_data/jobs.xlsx
    python -m linkedin_scraper.job_export --days 7 --max-jobs 200 --output my_jobs.xlsx
    python -m linkedin_scraper.job_export --check-work-type      # also read each job's work type (uses your login)
    python -m linkedin_scraper.job_export --company-sizes        # also read each company's size (uses your login)

This only searches; it never applies. It reads LinkedIn's public job pages, so no login is needed, and running it
again adds only the jobs that are not in the file yet. Save your designations and locations once with
`python -m linkedin_scraper.job_search setup`.

Automating LinkedIn breaks its terms of service and can get the account restricted.
"""

import argparse
import asyncio
import json
import re
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Set
from zipfile import BadZipFile

from lxml import etree, html as lxml_html
from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from playwright.async_api import Error as PlaywrightError, Page

from . import easy_apply, job_search
from .company_size import FILE_NAME as COMPANY_SIZES, MAX_LOOKUPS, CompanySizes
from .core.browser import BrowserManager
from .core.exceptions import LinkedInScraperException
from .job_search import JobCard, JobPreferences

DEFAULT_OUTPUT = Path('job_data/jobs.xlsx')
SHEET = 'Jobs'
DAYS = 30
PAGES = 3
MAX_JOBS = 150
CELL_LIMIT = 32000  # a cell holds at most 32,767 characters

COLUMNS = [
    'Date Found', 'Title', 'Company', 'Company Size', 'Associated Members', 'Location', 'Posted', 'Work Type',
    'Easy Apply', 'Employment Type', 'Seniority Level', 'Industries', 'Applicants', 'Matching Skills', 'Job URL',
    'Company URL', 'Found By', 'Description',
]
CRITERIA = {'seniority level': 'Seniority Level', 'employment type': 'Employment Type', 'industries': 'Industries'}
WORK_LABELS = {'onsite': 'On-site', 'remote': 'Remote', 'hybrid': 'Hybrid'}

_LINK_COLUMNS = ('Job URL', 'Company URL')
_SAFE_URL = re.compile(r'https://www\.linkedin\.com/(?:jobs/view|company)/[^\s"\'<>]+')
_FORMATS = {'Date Found': 'yyyy-mm-dd hh:mm', 'Posted': 'yyyy-mm-dd'}
_WIDTHS = {'Date Found': 17, 'Title': 40, 'Company': 28, 'Company Size': 20, 'Associated Members': 12, 'Location': 30,
           'Posted': 12, 'Work Type': 11, 'Easy Apply': 10, 'Employment Type': 15, 'Seniority Level': 18,
           'Industries': 30, 'Applicants': 22, 'Matching Skills': 30, 'Job URL': 48, 'Company URL': 42,
           'Found By': 36, 'Description': 80}


def _readable(root) -> str:
    """The job description with its paragraphs and list items kept on separate lines."""
    nodes = root.xpath('//div[contains(@class, "show-more-less-html__markup")]')
    if not nodes:
        return ''
    node = nodes[0]
    for tag in node.xpath('.//br'):
        tag.tail = '\n' + (tag.tail or '')
    for tag in node.xpath('.//p | .//li | .//ul | .//ol | .//div | .//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6'):
        tag.text = '\n' + (tag.text or '')
        tag.tail = '\n' + (tag.tail or '')
    lines = (' '.join(line.split()) for line in node.text_content().splitlines())
    return '\n'.join(line for line in lines if line)


def parse_details(markup: str) -> Dict[str, Any]:
    """What a job's public page adds to its search card: the text, its criteria, the applicant count and how to apply."""
    if not markup.strip():
        return {}
    try:
        root = lxml_html.fromstring(markup)
    except etree.ParserError:
        return {}
    details: Dict[str, Any] = {}
    description = _readable(root)
    if description:
        details['Description'] = description
    for item in root.xpath('//li[contains(@class, "description__job-criteria-item")]'):
        name = ' '.join(''.join(item.xpath('.//h3//text()')).split()).casefold()
        value = ' '.join(''.join(item.xpath('.//span//text()')).split())
        if name in CRITERIA and value:
            details[CRITERIA[name]] = value
    applicants = ' '.join(''.join(root.xpath('//*[contains(@class, "num-applicants__caption")]//text()')).split())
    if applicants:
        details['Applicants'] = applicants
    if re.search(r'apply-link-(?:simple_)?onsite', markup):  # LinkedIn's own application form
        details['Easy Apply'] = 'Yes'
    elif 'apply-link-offsite' in markup:  # the company's site
        details['Easy Apply'] = 'No'
    return details


def build_row(card: JobCard, extra: Dict[str, Any], skills: List[str], found_on: datetime) -> Dict[str, Any]:
    text = f'{card.title} {extra.get("Description", "")}'
    return {
        'Date Found': found_on, 'Title': card.title, 'Company': card.company, 'Location': card.location,
        'Posted': date.fromisoformat(card.posted) if card.posted else None,
        'Matching Skills': ', '.join(job_search.skill_hits(text, skills)),
        'Job URL': card.url, 'Company URL': card.company_url, 'Found By': card.found_by, **extra,
    }


def _put(cell, column: str, value: Any) -> None:
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub('', value)[:CELL_LIMIT]
        cell.value = value
        cell.data_type = 's'  # text from the web must never become a formula
        if column in _LINK_COLUMNS and _SAFE_URL.fullmatch(value):
            cell.hyperlink = value
            cell.style = 'Hyperlink'
        return
    cell.value = value
    if isinstance(value, date):
        cell.number_format = _FORMATS.get(column) or ('yyyy-mm-dd hh:mm' if isinstance(value, datetime) else 'yyyy-mm-dd')


def _arranged(header: List[str]) -> List[str]:
    """The sheet's own columns, with each column of ours it lacks put after the one before it in COLUMNS."""
    columns = [name for name in header if name]
    for index, name in enumerate(COLUMNS):
        if name not in columns:
            before = COLUMNS[index - 1] if index else None
            columns.insert(columns.index(before) + 1 if before in columns else len(columns), name)
    return columns


class JobSheet:
    """The jobs workbook, one row per job keyed by its URL. Columns added by hand are kept."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.columns: List[str] = list(COLUMNS)
        self.rows: List[Dict[str, Any]] = []
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            workbook = load_workbook(self.path)
        except (BadZipFile, InvalidFileException, KeyError) as error:
            raise ValueError(f'{self.path} cannot be read as an Excel .xlsx file ({error}). Choose another --output.') from None
        sheet = workbook[SHEET] if SHEET in workbook.sheetnames else workbook.active
        values = list(sheet.iter_rows(values_only=True))
        workbook.close()
        header = [str(cell).strip() if cell is not None else '' for cell in values[0]] if values else []
        if 'Job URL' not in header:
            raise ValueError(f'{self.path} is not a job list made by this script (it has no "Job URL" column). '
                             'Choose another --output.')
        self.columns = _arranged(header)
        for row in values[1:]:
            if any(cell not in (None, '') for cell in row):
                self.rows.append({name: cell for name, cell in zip(header, row) if name})

    def known_urls(self) -> Set[str]:
        return {str(row['Job URL']) for row in self.rows if row.get('Job URL')}

    def add(self, rows: List[Dict[str, Any]]) -> int:
        """Add the jobs that are not listed yet. Returns how many were new."""
        known = self.known_urls()
        fresh = [row for row in rows if row['Job URL'] not in known]
        self.rows.extend(fresh)
        return len(fresh)

    def fill_company_sizes(self, sizes: CompanySizes) -> int:
        """Fill in the size of each company that is known. Returns how many rows changed."""
        changed = 0
        for row in self.rows:
            known = sizes.get(row.get('Company'))
            size, members = (known.get('size') or None, known.get('members')) if known else (None, None)
            if known and (row.get('Company Size'), row.get('Associated Members')) != (size, members):
                row['Company Size'], row['Associated Members'] = size, members
                changed += 1
        return changed

    def save(self) -> Path:
        """Write the workbook. If it is open in Excel, writes a timestamped copy next to it instead."""
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = SHEET
        sheet.append(self.columns)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row_number, row in enumerate(self.rows, start=2):
            for column_number, name in enumerate(self.columns, start=1):
                _put(sheet.cell(row=row_number, column=column_number), name, row.get(name))
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for column_number, name in enumerate(self.columns, start=1):
            sheet.column_dimensions[get_column_letter(column_number)].width = _WIDTHS.get(name, 16)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            workbook.save(self.path)
            return self.path
        except PermissionError:
            fallback = self.path.with_name(f'{self.path.stem}_{datetime.now():%Y%m%d_%H%M%S}{self.path.suffix}')
            workbook.save(fallback)
            return fallback


async def collect(page: Page, preferences: JobPreferences, rows: List[Dict[str, Any]], known: Set[str], *,
                  days: Optional[int] = DAYS, pages: int = PAGES, max_jobs: int = MAX_JOBS, details: bool = True,
                  easy_apply_only: bool = False, say: Callable[[str], None] = job_search._say) -> None:
    """Add a row to `rows` for each job that is not in `known`. A failure leaves the rows found so far in place."""
    async for card in job_search.find_jobs(page, preferences, easy_apply=easy_apply_only, pages=pages, days=days):
        if card.url in known:
            continue
        extra: Dict[str, Any] = {'Easy Apply': 'Yes'} if easy_apply_only else {}
        if details:
            extra.update(parse_details(await job_search._fetch(page, job_search.GUEST_DETAIL.format(card.job_id))))
            await job_search._polite(2.0, 4.0)  # LinkedIn limits requests after a few hundred in a few minutes
        rows.append(build_row(card, extra, preferences.roles, datetime.now()))
        say(f'Found  {card.label} | {card.location} | {card.url}')
        if len(rows) >= max_jobs:
            break


async def read_work_types(page: Page, rows: List[Dict[str, Any]], wanted: List[str],
                          say: Callable[[str], None] = job_search._say) -> None:
    """Fill in each job's work type from its own LinkedIn page and drop the jobs of a type you did not choose."""
    for row in list(rows):
        await page.goto(row['Job URL'], wait_until='domcontentloaded', timeout=45000)
        await easy_apply.check_access(page)
        kind = await job_search.job_work_type(page)
        row['Work Type'] = WORK_LABELS.get(kind, '')
        if kind and kind not in wanted:
            rows.remove(row)
            say(f'Left out {row["Title"]} @ {row["Company"]}: it is {WORK_LABELS[kind]}')
        await job_search._polite(2.0, 4.0)


async def run(preferences: JobPreferences, args, rows: List[Dict[str, Any]], known: Set[str],
              say: Callable[[str], None] = job_search._say) -> List[str]:
    """Search, then optionally read work types. Returns notes about anything that cut it short."""
    notes: List[str] = []
    async with BrowserManager(headless=True, viewport=job_search.VIEWPORT) as browser:
        try:
            await collect(browser.page, preferences, rows, known, days=args.days, pages=args.pages,
                          max_jobs=args.max_jobs, details=not args.no_details, easy_apply_only=args.easy_apply_only,
                          say=say)
        except (LinkedInScraperException, PlaywrightError, asyncio.TimeoutError) as error:
            notes.append(f'The search stopped early: {error}')
        if args.check_work_type and rows:
            try:
                page = await job_search._sign_in(browser, SimpleNamespace(session=args.session, non_interactive=True))
                await read_work_types(page, rows, preferences.work_types, say)
            except (LinkedInScraperException, PlaywrightError, asyncio.TimeoutError, ValueError) as error:
                notes.append(f'Work types were not read for every job: {error}')
    return notes


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Search LinkedIn jobs from your saved preferences and save them to Excel.')
    parser.add_argument('--preferences', type=Path, default=Path('job_data/preferences.json'))
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT, help='Excel file to create or add to.')
    parser.add_argument('--days', type=int, default=DAYS, help='Only jobs posted in the last N days; 0 for any date.')
    parser.add_argument('--pages', type=int, default=PAGES, choices=range(1, 11), metavar='1-10',
                        help='Result pages read per designation and location, 10 jobs each.')
    parser.add_argument('--max-jobs', type=int, default=MAX_JOBS, help='Stop after this many new jobs.')
    parser.add_argument('--no-details', action='store_true',
                        help='Skip each job\'s own page: faster, but no description, criteria or Easy Apply column.')
    parser.add_argument('--easy-apply-only', action='store_true', help='Only jobs you can apply to with Easy Apply.')
    parser.add_argument('--check-work-type', action='store_true',
                        help='Read each job\'s work type from its LinkedIn page (needs a saved login) and leave out '
                             'the types that are not in your preferences.')
    parser.add_argument('--session', type=Path, default=Path('linkedin_session.json'),
                        help='Saved LinkedIn login, used only with --check-work-type and --company-sizes.')
    parser.add_argument('--company-sizes', action='store_true',
                        help='Read the size of each company (employees and members on LinkedIn) from one of its job '
                             'pages (needs a saved login). Sizes already read are kept in companies.json.')
    parser.add_argument('--max-companies', type=int, default=MAX_LOOKUPS, choices=range(1, 201), metavar='1-200',
                        help='Companies to read per run with --company-sizes.')
    args = parser.parse_args(argv)
    if args.max_jobs < 1 or not 0 <= args.days <= 365 or args.output.suffix.lower() != '.xlsx':
        parser.error('--max-jobs must be at least 1, --days between 0 and 365, and --output an .xlsx file.')

    say = job_search._say
    try:
        if not args.preferences.exists():
            raise ValueError(f'No preferences at {args.preferences}. Run: python -m linkedin_scraper.job_search setup')
        preferences = JobPreferences(**json.loads(args.preferences.read_text(encoding='utf-8')))
        sheet = JobSheet(args.output)
        say(f'Searching for {", ".join(preferences.designations)} in {", ".join(preferences.locations)} '
            f'({f"posted in the last {args.days} days" if args.days else "any date"}).')
        rows: List[Dict[str, Any]] = []
        notes: List[str] = []
        try:
            notes = asyncio.run(run(preferences, args, rows, sheet.known_urls(), say))
        except KeyboardInterrupt:
            notes.append('Interrupted, so only the jobs found so far are saved.')
        except (LinkedInScraperException, PlaywrightError, asyncio.TimeoutError) as error:
            notes.append(f'Stopped early: {error}')
        added = sheet.add(rows)
        for note in notes:
            say(note)
        sizes = CompanySizes(args.preferences.with_name(COMPANY_SIZES))
        if args.company_sizes:
            targets = [(row.get('Company'), row.get('Job URL')) for row in sheet.rows]
            try:
                found = asyncio.run(job_search.look_up_company_sizes(
                    args.session, targets, sizes, args.max_companies, headless=True, non_interactive=True))
                say(f'Read the size of {found} compan{"y" if found == 1 else "ies"}.')
            except (LinkedInScraperException, PlaywrightError, asyncio.TimeoutError, ValueError) as error:
                say(f'Company sizes were not read: {error}')
        filled = sheet.fill_company_sizes(sizes)
        if not added and not filled:
            say('No new jobs to add. Try more --days, more --pages, or other designations and locations.')
            return 0
        saved = sheet.save()
        say(f'\nAdded {added} new job(s) to {saved}; it now lists {len(sheet.rows)}.' if added
            else f'\nSaved {saved}; it lists {len(sheet.rows)} jobs.')
        if filled:
            say(f'Filled in the company size of {filled} job(s).')
        if saved != sheet.path:
            say(f'{sheet.path} is open in another program, so a copy was saved instead.')
        if not args.company_sizes and any(row.get('Company') and sizes.get(row['Company']) is None for row in sheet.rows):
            say('Company Size and Associated Members are blank for companies not read yet. Add --company-sizes to '
                'read them from LinkedIn (uses your saved login).')
        if not args.check_work_type:
            say('Work Type is blank because LinkedIn shows it only on a job\'s own page when you are logged in. '
                'Add --check-work-type to fill it in.')
        return 0
    except (ValueError, TypeError, OSError, LinkedInScraperException) as error:
        say(f'Stopped: {error}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
