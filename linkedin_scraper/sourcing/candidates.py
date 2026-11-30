"""Read the candidate list the user provides (CSV or Excel) into Candidate objects."""

import csv
import io
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

from openpyxl import load_workbook

from ..models.candidate import Candidate
from ..scrapers.people_search import normalize_profile_url
from .scoring import detect_open_to_work
from .vocabulary import dedupe

COLUMN_ALIASES = {
    "name": ("name", "candidate", "candidate name", "full name"),
    "profile_url": ("profile url", "profile link", "url", "linkedin", "linkedin url"),
    "headline": ("designation", "headline", "title", "job title", "current title", "role", "current role"),
    "company": ("company", "current company", "employer", "organization"),
    "location": ("location", "city", "current location"),
    "years": ("experience", "exp", "exp (yrs)", "experience (years)", "years of experience",
              "total experience", "yoe"),
    "skills": ("skills", "key skills", "skill set", "tech stack"),
    "summary": ("summary", "about", "profile summary", "description"),
    "education": ("education", "degree", "qualification"),
    "open_to_work": ("open to work",),
    "source": ("source", "platform", "platform(s)"),
}
_FIELD_BY_HEADER = {alias: field for field, aliases in COLUMN_ALIASES.items() for alias in aliases}
_COMPANY_RE = re.compile(r"(?:\sat\s+|\s?@\s*)([^|•·,]+)", re.I)
_SKILL_SPLIT_RE = re.compile(r"[,;|\n•]+")
_LINE_SPLIT_RE = re.compile(r"[;\n]+")


def company_from_text(text: Optional[str]) -> Optional[str]:
    """Company from 'Title at Company' / 'Title @ Company' text."""
    match = _COMPANY_RE.search(text or "")
    company = match.group(1).strip(" .") if match else ""
    return company[:80] or None


def parse_years(value: Any) -> Optional[float]:
    """Years from 6, '6.5', '6+ years' or '5 yrs 6 mos'."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "")
    years = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", text, re.I)
    months = re.search(r"(\d+)\s*(?:months?|mos?)\b", text, re.I)
    if years or months:
        total = (float(years.group(1)) if years else 0.0) + (int(months.group(1)) / 12 if months else 0.0)
        return round(total, 1)
    number = re.search(r"\d+(?:\.\d+)?", text)
    return float(number.group(0)) if number else None


def _text(value: Any) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _items(value: Any, pattern: re.Pattern) -> List[str]:
    return dedupe(_text(part) for part in pattern.split(str(value or "")))


def _rows(path: Path) -> Iterator[Dict[Any, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            # Excel's plain "CSV (Comma delimited)" is saved in the Windows code page.
            text = path.read_text(encoding="cp1252")
        yield from csv.DictReader(io.StringIO(text))
    elif suffix in (".xlsx", ".xlsm"):
        workbook = load_workbook(path, data_only=True)
        sheet = workbook["Candidates"] if "Candidates" in workbook.sheetnames else workbook.active
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, None) or ()
        for row in rows:
            yield dict(zip(header, row))
    else:
        raise ValueError(f"Use a .csv or .xlsx file, not '{path.name}'")


def _fields(raw: Dict[Any, Any]) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    for header, value in raw.items():
        field = _FIELD_BY_HEADER.get(" ".join(re.sub(r"[_\-]+", " ", str(header or "")).lower().split()))
        if field and field not in fields and _text(value):
            fields[field] = value
    return fields


def load_candidates(path: Union[str, Path]) -> List[Candidate]:
    """Candidates from a CSV/Excel file, one row each. Only the Name column is required."""
    candidates: List[Candidate] = []
    seen = set()
    for raw in _rows(Path(path)):
        row = _fields(raw)
        name = _text(row.get("name"))
        if not name:
            continue
        url = _text(row.get("profile_url"))
        url = normalize_profile_url(url) or url
        key = (url or name).lower()
        if key in seen:
            continue
        seen.add(key)

        headline = _text(row.get("headline")) or None
        summary = _text(row.get("summary")) or None
        signal, evidence = detect_open_to_work(False, [headline, summary])
        flag = _text(row.get("open_to_work")).lower()
        if flag in ("yes", "y", "true", "1") or flag.startswith("confirmed"):
            signal, evidence = "Confirmed", "marked in the candidate list"
        candidates.append(
            Candidate(
                name=name,
                profile_url=url,
                headline=headline,
                company=_text(row.get("company")) or company_from_text(headline),
                location=_text(row.get("location")) or None,
                years_experience=parse_years(row.get("years")),
                skills=_items(row.get("skills"), _SKILL_SPLIT_RE),
                summary=summary,
                education_lines=_items(row.get("education"), _LINE_SPLIT_RE),
                source=_text(row.get("source")) or "Manual list",
                open_to_work=signal,
                open_to_work_evidence=evidence,
            )
        )
    return candidates
