"""Settings for the candidate sourcing agent."""

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple


@dataclass
class SourcingConfig:
    """Search limits and file locations. Defaults keep LinkedIn traffic low."""

    data_dir: str = "sourcing_data"
    session_file: str = "linkedin_session.json"
    headless: bool = False
    max_candidates: int = 25
    max_search_pages: int = 10
    pages_per_query: int = 2
    enrich_limit: int = 20
    search_delay: Tuple[float, float] = (3.0, 6.0)
    profile_delay: Tuple[float, float] = (5.0, 10.0)
    debug_html: bool = False

    @property
    def requirement_path(self) -> Path:
        return Path(self.data_dir) / "requirement.json"

    @property
    def tracker_path(self) -> Path:
        return Path(self.data_dir) / "candidate_tracker.xlsx"

    @property
    def debug_dir(self) -> Optional[str]:
        return str(Path(self.data_dir) / "debug") if self.debug_html else None
