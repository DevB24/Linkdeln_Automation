"""Write the application tracker to an Excel review sheet: what was sent, what needs your answer, what was skipped.

    python -m linkedin_scraper.job_search report     # job_data/applications.xlsx, beside the tracker
    python -m linkedin_scraper.job_search report --company-sizes   # also read each company's size (uses your login)

The sheet is rebuilt from the tracker each time, so its status columns are always current. Columns you add yourself
(and rows you add) are kept, matched by job link. The Questions sheet counts the questions that left jobs unsent.
Company Size and Associated Members come from job_data/companies.json (see company_size.py).
"""

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from . import easy_apply
from .company_size import CompanySizes
from .job_export import _put
from .job_search import FOUND

SHEET = 'Applications'
QUESTIONS = 'Questions'
COLUMNS = [
    'Status', 'Title', 'Company', 'Company Size', 'Associated Members', 'Job URL', 'Updated', 'Needs Your Answer',
    'Notes', 'Resume Used', 'Skills Emphasised', 'Skills Left Out', 'Answers From Resume And Facts',
]
QUESTION_COLUMNS = ['Question', 'Jobs Asking', 'Job URL']
# A submission to check on LinkedIn first, then what went out, then what waits for you.
ORDER = (easy_apply.UNCERTAIN, easy_apply.APPLIED, easy_apply.ALREADY_APPLIED, easy_apply.NEEDS_REVIEW,
         easy_apply.READY, easy_apply.SKIPPED, FOUND)

_FILLS = {
    easy_apply.APPLIED: 'C6EFCE', easy_apply.ALREADY_APPLIED: 'C6EFCE', easy_apply.NEEDS_REVIEW: 'FFEB9C',
    easy_apply.UNCERTAIN: 'FFC7CE', easy_apply.READY: 'DDEBF7', easy_apply.SKIPPED: 'EDEDED',
}
_WRAPPED = {'Title', 'Company', 'Needs Your Answer', 'Notes', 'Resume Used', 'Skills Emphasised', 'Skills Left Out',
            'Answers From Resume And Facts', 'Question'}
_WIDTHS = {'Status': 19, 'Title': 40, 'Company': 26, 'Company Size': 20, 'Associated Members': 12, 'Job URL': 46,
           'Updated': 17, 'Needs Your Answer': 60, 'Notes': 44, 'Resume Used': 50, 'Skills Emphasised': 36,
           'Skills Left Out': 36, 'Answers From Resume And Facts': 70, 'Question': 90, 'Jobs Asking': 12}

_ASK = 'Needs your answer: '
_CLAIMS = 'From your resume and saved facts: '
_RESUME_NOTES = ('Resume tailored to this job (', 'Your own resume was sent:')
_TAILORED = re.compile(r'Resume tailored to this job \((?P<path>.+?\.pdf)\)(?:; emphasised: (?P<emphasised>.*?))?'
                       r'(?:; asked for but not on your resume, so left out: (?P<left>.*))?', re.S)


def split_notes(detail: str) -> Dict[str, str]:
    """The notes the tracker joins with ' | ': why the job was left alone, the resume used, the answers given."""
    notes: Dict[str, List[str]] = {'reason': [], 'resume': [], 'claims': []}
    section = 'reason'
    for piece in detail.split(' | '):
        if piece.startswith(_RESUME_NOTES):
            section = 'resume'
        elif piece.startswith(_CLAIMS):
            section = 'claims'
        notes[section].append(piece)
    return {name: ' | '.join(pieces) for name, pieces in notes.items()}


def _local(stamp: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(stamp).astimezone().replace(tzinfo=None, microsecond=0)
    except (TypeError, ValueError):
        return None


def build_row(url: str, label: str, status: str, detail: str, updated: str) -> Dict[str, Any]:
    """One tracker entry as a sheet row, with the notes the tracker joined into one text split into columns."""
    kind, _, why = status.partition(': ')
    title, company = label.rsplit(' @ ', 1) if ' @ ' in label else (label, '')
    notes = split_notes(detail or '')
    reason, questions = notes['reason'], ''
    if reason.startswith(_ASK):
        questions = '\n'.join(part for part in reason[len(_ASK):].split(' | ') if part)
        reason = ''
    tailored = _TAILORED.fullmatch(notes['resume'])
    if tailored:
        used, emphasised, left = tailored['path'], tailored['emphasised'] or '', tailored['left'] or ''
    else:
        used, emphasised, left = re.sub(r'^Your own resume was sent:', 'Your own resume:', notes['resume']), '', ''
    claims = notes['claims'][len(_CLAIMS):] if notes['claims'].startswith(_CLAIMS) else notes['claims']
    return {
        'Status': kind, 'Title': title, 'Company': company, 'Job URL': url, 'Updated': _local(updated),
        'Needs Your Answer': questions, 'Notes': ' | '.join(part for part in (why, reason) if part),
        'Resume Used': used, 'Skills Emphasised': emphasised, 'Skills Left Out': left,
        'Answers From Resume And Facts': '\n'.join(part for part in claims.split('; ') if part),
    }


def questions_asked(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each question that left a job unsent, with how many jobs asked it, the most asked first."""
    asked: Dict[str, List[str]] = {}
    for row in rows:
        if row.get('Status') != easy_apply.NEEDS_REVIEW:
            continue
        url = str(row.get('Job URL') or '')
        for question in str(row.get('Needs Your Answer') or '').split('\n'):
            question = question.strip()
            if question and url not in asked.setdefault(question, []):
                asked[question].append(url)
    ranked = sorted(asked.items(), key=lambda item: (-len(item[1]), item[0].casefold()))
    return [{'Question': question, 'Jobs Asking': len(urls), 'Job URL': urls[0]} for question, urls in ranked]


def _read_existing(path: Path) -> Tuple[List[str], Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """The header, the rows by job link and the rows without one of an earlier sheet; nothing when there is none."""
    if not path.exists():
        return [], {}, []
    try:
        workbook = load_workbook(path)
    except (BadZipFile, InvalidFileException, KeyError) as error:
        raise ValueError(f'{path} cannot be read as an Excel .xlsx file ({error}). Move or rename it.') from None
    sheet = workbook[SHEET] if SHEET in workbook.sheetnames else workbook.active
    values = list(sheet.iter_rows(values_only=True))
    workbook.close()
    header = [str(cell).strip() if cell is not None else '' for cell in values[0]] if values else []
    if 'Job URL' not in header:
        raise ValueError(f'{path} is not an applications sheet made by this command (it has no "Job URL" column). '
                         'Move or rename it.')
    by_link: Dict[str, Dict[str, Any]] = {}
    loose: List[Dict[str, Any]] = []
    for row in values[1:]:
        record = {name: cell for name, cell in zip(header, row) if name}
        if record.get('Job URL'):
            by_link[str(record['Job URL'])] = record
        elif any(cell not in (None, '') for cell in row):
            loose.append(record)
    return [name for name in header if name], by_link, loose


def _rank(row: Dict[str, Any]) -> Tuple[int, float]:
    status, updated = row.get('Status'), row.get('Updated')
    return (ORDER.index(status) if status in ORDER else len(ORDER),
            -updated.timestamp() if isinstance(updated, datetime) else 0.0)


def _fill(sheet, columns: List[str], rows: List[Dict[str, Any]]) -> None:
    sheet.append(columns)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row_number, row in enumerate(rows, start=2):
        for column_number, name in enumerate(columns, start=1):
            cell = sheet.cell(row=row_number, column=column_number)
            _put(cell, name, row.get(name))
            cell.alignment = Alignment(vertical='top', wrap_text=name in _WRAPPED)
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for column_number, name in enumerate(columns, start=1):
        sheet.column_dimensions[get_column_letter(column_number)].width = _WIDTHS.get(name, 16)


def lookup_targets(entries: Iterable[Tuple[str, str, str, str, str]]) -> List[Tuple[str, str]]:
    """(company, job link) for each tracked job, the ones that matter most first."""
    rows = sorted((build_row(*entry) for entry in entries), key=_rank)
    return [(row['Company'], row['Job URL']) for row in rows if row['Company']]


def write_report(entries: Iterable[Tuple[str, str, str, str, str]], path: Path,
                 sizes: Optional[CompanySizes] = None) -> Path:
    """Write the sheet for the tracker's (url, title, status, detail, updated) entries. Returns where it was saved.

    `sizes` fills in each company's size where it is known. If the file is open in Excel, a timestamped copy is saved
    next to it instead.
    """
    path = Path(path)
    header, by_link, loose = _read_existing(path)
    for entry in entries:
        row = build_row(*entry)
        by_link[row['Job URL']] = {**by_link.get(row['Job URL'], {}), **row}
    for row in by_link.values():
        known = sizes.get(row.get('Company')) if sizes else None
        if known:
            row['Company Size'], row['Associated Members'] = known.get('size') or None, known.get('members')
    rows = sorted(by_link.values(), key=_rank) + loose

    workbook = Workbook()
    jobs = workbook.active
    jobs.title = SHEET
    _fill(jobs, COLUMNS + [name for name in header if name not in COLUMNS], rows)
    for row_number in range(2, len(rows) + 2):
        colour = _FILLS.get(jobs.cell(row=row_number, column=1).value)
        if colour:
            jobs.cell(row=row_number, column=1).fill = PatternFill('solid', start_color=colour, end_color=colour)
    _fill(workbook.create_sheet(QUESTIONS), QUESTION_COLUMNS, questions_asked(rows))

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        workbook.save(path)
        return path
    except PermissionError:
        fallback = path.with_name(f'{path.stem}_{datetime.now():%Y%m%d_%H%M%S}{path.suffix}')
        workbook.save(fallback)
        return fallback
