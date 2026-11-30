"""candidate_tracker.xlsx: scored candidates and their pipeline status."""

import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ..models.candidate import Candidate
from ..scrapers.people_search import normalize_profile_url

logger = logging.getLogger(__name__)

AUTO_COLUMNS = [
    "Date Found", "Candidate", "Headline", "Current Company", "Location", "Exp (yrs)",
    "Platform(s)", "Profile URL", "Open to Work", "Fit Score", "Status",
]
STATUS_COLUMNS = [
    "Date Contacted", "Response Date", "Outcome", "Interview Stage", "Decline Reason",
    "Notice Period", "Expected CTC", "Notes", "Follow-up Date", "Next Action",
]
COLUMNS = AUTO_COLUMNS + STATUS_COLUMNS + ["Fit Reason"]

STATUS_FLOW = [
    "Found", "Shortlisted", "Contacted", "Replied", "Interested", "Screening Call",
    "Interview Round 1", "Interview Round 2", "HR Round", "Offer", "Joined", "Declined", "No Response",
]
CONTACTED_STATUSES = set(STATUS_FLOW[2:])
REPLIED_STATUSES = set(STATUS_FLOW[3:12])
INTERESTED_STATUSES = set(STATUS_FLOW[4:11])
STAGE_STATUSES = {"Screening Call", "Interview Round 1", "Interview Round 2", "HR Round", "Offer"}

_SAFE_URL_RE = re.compile(r"^https://www\.linkedin\.com/in/[^\s\"'<>]+/$")
_WIDTHS = {"Candidate": 24, "Headline": 45, "Current Company": 24, "Location": 26, "Profile URL": 45,
           "Open to Work": 30, "Fit Reason": 70, "Notes": 40}


def _row_key(url: Any, name: Any) -> str:
    return str(url or "").strip() or f"name:{str(name or '').strip().lower()}"


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def canonical_status(status: str) -> str:
    """Match a status case-insensitively against the pipeline stages."""
    lowered = status.strip().lower()
    for known in STATUS_FLOW:
        if known.lower() == lowered:
            return known
    raise ValueError(f"Unknown status '{status}'. Use one of: {', '.join(STATUS_FLOW)}")


class CandidateTracker:
    """Reads and writes the tracker workbook. Rows are keyed by profile URL, or by name without one."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.columns: List[str] = list(COLUMNS)
        self.rows: List[Dict[str, Any]] = []
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        workbook = load_workbook(self.path)
        sheet = workbook["Candidates"] if "Candidates" in workbook.sheetnames else workbook.active
        values = list(sheet.iter_rows(values_only=True))
        if values:
            header = [str(h).strip() if h is not None else "" for h in values[0]]
            # Keep any columns the user added by hand.
            self.columns = [h for h in header if h] + [c for c in COLUMNS if c not in header]
            for row in values[1:]:
                if any(v not in (None, "") for v in row):
                    self.rows.append({h: v for h, v in zip(header, row) if h})

    def known_urls(self) -> set:
        return {r["Profile URL"] for r in self.rows if r.get("Profile URL")}

    def upsert(self, candidates: Iterable[Candidate], found_on: Optional[date] = None) -> int:
        """Add new candidates and refresh existing ones. Returns how many were new."""
        found_on = found_on or date.today()
        index = {_row_key(r.get("Profile URL"), r.get("Candidate")): r for r in self.rows}
        added = 0
        for candidate in candidates:
            evidence = f" — {candidate.open_to_work_evidence}" if candidate.open_to_work_evidence else ""
            fields = {
                "Candidate": candidate.name,
                "Headline": candidate.designation,
                "Current Company": candidate.company,
                "Location": candidate.location,
                "Exp (yrs)": candidate.years_experience,
                "Platform(s)": candidate.source,
                "Profile URL": candidate.profile_url,
                "Open to Work": f"{candidate.open_to_work}{evidence}",
                "Fit Score": candidate.fit.percent if candidate.fit else None,
                "Fit Reason": candidate.fit.reason if candidate.fit else None,
            }
            key = _row_key(candidate.profile_url, candidate.name)
            row = index.get(key)
            if row is None:
                row = {"Date Found": found_on, "Status": "Found", **fields}
                self.rows.append(row)
                index[key] = row
                added += 1
            else:
                row.update({k: v for k, v in fields.items() if v not in (None, "")})
        return added

    def find(self, key: str) -> List[Dict[str, Any]]:
        """Rows matching a profile URL, an exact name, or a name prefix."""
        url = normalize_profile_url(key) if "/in/" in key else None
        if url:
            return [r for r in self.rows if r.get("Profile URL") == url]
        lowered = key.strip().lower()
        exact = [r for r in self.rows if str(r.get("Candidate") or "").lower() == lowered]
        return exact or [r for r in self.rows if str(r.get("Candidate") or "").lower().startswith(lowered)]

    def update_status(
        self, key: str, status: str, note: Optional[str] = None, today: Optional[date] = None
    ) -> Dict[str, Any]:
        """Move one candidate to a pipeline status, filling in the related dates."""
        status = canonical_status(status)
        matches = self.find(key)
        if len(matches) != 1:
            names = ", ".join(str(r.get("Candidate")) for r in matches[:5])
            raise LookupError(f"{len(matches)} candidates match '{key}'" + (f": {names}" if names else ""))
        row = matches[0]
        today = today or date.today()
        row["Status"] = status
        if status in CONTACTED_STATUSES and not row.get("Date Contacted"):
            row["Date Contacted"] = today
        if status in REPLIED_STATUSES and not row.get("Response Date"):
            row["Response Date"] = today
        if status in REPLIED_STATUSES or status == "No Response":
            row["Outcome"] = status
        if status in STAGE_STATUSES:
            row["Interview Stage"] = status
        if note:
            row["Notes"] = f"{row['Notes']}; {note}" if row.get("Notes") else note
        return row

    def stats(self) -> Dict[str, int]:
        contacted = [r for r in self.rows if r.get("Date Contacted") or r.get("Status") in CONTACTED_STATUSES]
        replied = [r for r in contacted if r.get("Status") in REPLIED_STATUSES or r.get("Response Date")]
        return {
            "sourced": len(self.rows),
            "contacted": len(contacted),
            "replied": len(replied),
            "interested": sum(1 for r in self.rows if r.get("Status") in INTERESTED_STATUSES),
            "declined": sum(1 for r in self.rows if r.get("Status") == "Declined"),
            "no_response": len(contacted) - len(replied),
        }

    def follow_ups(self, today: Optional[date] = None) -> List[Tuple[Dict[str, Any], int, str]]:
        """Contacted candidates without a reply: follow up at 7 days, close at 14."""
        today = today or date.today()
        due = []
        for row in self.rows:
            contacted = _as_date(row.get("Date Contacted"))
            if not contacted or row.get("Status") in REPLIED_STATUSES or row.get("Status") == "No Response":
                continue
            days = (today - contacted).days
            if days >= 14:
                due.append((row, days, "consider closing as No Response"))
            elif days >= 7:
                due.append((row, days, "send one follow-up"))
        return sorted(due, key=lambda item: -item[1])

    def save(self) -> Path:
        """Write the workbook. If it is open in Excel, writes a timestamped copy instead."""
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Candidates"
        self._write_sheet(sheet, self.columns, self.rows)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            workbook.save(self.path)
            return self.path
        except PermissionError:
            fallback = self.path.with_name(f"{self.path.stem}_{datetime.now():%Y%m%d_%H%M%S}{self.path.suffix}")
            workbook.save(fallback)
            logger.warning(f"{self.path} is locked (open in Excel?); saved to {fallback} instead")
            return fallback

    @staticmethod
    def _write_sheet(sheet, columns: List[str], rows: List[Dict[str, Any]]) -> None:
        sheet.append(columns)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row_number, row in enumerate(rows, start=2):
            for column_number, column in enumerate(columns, start=1):
                value = row.get(column)
                cell = sheet.cell(row=row_number, column=column_number)
                cell.value = value
                if isinstance(value, str):
                    # Candidate text must never become a live formula.
                    cell.data_type = "s"
                    if column == "Profile URL" and _SAFE_URL_RE.match(value):
                        cell.hyperlink = value
                        cell.style = "Hyperlink"
                elif isinstance(value, (date, datetime)):
                    cell.number_format = "yyyy-mm-dd"
        sheet.freeze_panes = "A2"
        for column_number, column in enumerate(columns, start=1):
            sheet.column_dimensions[get_column_letter(column_number)].width = _WIDTHS.get(column, 14)
