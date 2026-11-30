"""Pydantic models for JD-driven candidate sourcing."""

from typing import List, Optional

from pydantic import BaseModel, Field


class PersonSearchResult(BaseModel):
    """One profile card from LinkedIn people search results."""

    name: str
    profile_url: str
    headline: Optional[str] = None
    location: Optional[str] = None
    summary: Optional[str] = None
    open_to_work_hint: bool = False
    source: str = "LinkedIn"


class HiringRequirement(BaseModel):
    """Hiring requirement extracted from a job description, plus sourcing preferences."""

    job_title: str
    company: Optional[str] = None
    department: Optional[str] = None
    openings: Optional[int] = None
    must_have_skills: List[str] = Field(default_factory=list)
    nice_to_have_skills: List[str] = Field(default_factory=list)
    min_years: Optional[float] = None
    max_years: Optional[float] = None
    education: List[str] = Field(default_factory=list)
    domain: Optional[str] = None
    work_location: Optional[str] = None
    work_mode: Optional[str] = None
    ctc_range: Optional[str] = None
    max_notice_period: Optional[str] = None
    title_variants: List[str] = Field(default_factory=list)
    search_queries: List[str] = Field(default_factory=list)

    candidate_locations: List[str] = Field(default_factory=list)
    nearby_locations: List[str] = Field(default_factory=list)
    seniority: Optional[str] = None
    background: str = "Any"
    availability: str = "Any matching profile"
    exclude_companies: List[str] = Field(default_factory=list)
    deal_breakers: List[str] = Field(default_factory=list)
    jd_text: str = ""

    def experience_range(self) -> str:
        if self.min_years is not None and self.max_years is not None:
            return f"{self.min_years:g}-{self.max_years:g} yrs"
        if self.min_years is not None:
            return f"{self.min_years:g}+ yrs"
        if self.max_years is not None:
            return f"up to {self.max_years:g} yrs"
        return "N/A"

    def summary(self) -> str:
        """Human-readable summary used to confirm the requirement."""

        def join(items: List[str]) -> str:
            return ", ".join(items) if items else "N/A"

        role = self.job_title + (f" ({self.department})" if self.department else "")
        if self.openings:
            role += f", {self.openings} opening{'s' if self.openings > 1 else ''}"
        locations = join(self.candidate_locations)
        if self.nearby_locations:
            locations += f" (widen to: {join(self.nearby_locations)})"
        lines = [
            f"Role:          {role}",
            f"Company:       {self.company or 'N/A'}",
            f"Must-have:     {join(self.must_have_skills)}",
            f"Nice-to-have:  {join(self.nice_to_have_skills)}",
            f"Experience:    {self.experience_range()}"
            + (f" ({self.seniority})" if self.seniority else ""),
            f"Education:     {join(self.education)}",
            f"Domain:        {self.domain or 'N/A'}",
            f"Work:          {join([x for x in (self.work_mode, self.work_location) if x])}",
            f"Budget:        {self.ctc_range or 'N/A'} | Max notice: {self.max_notice_period or 'N/A'}",
            f"Similar roles: {join(self.title_variants)}",
            f"Locations:     {locations}",
            f"Background:    {self.background} | Availability: {self.availability}",
            f"Exclude cos:   {join(self.exclude_companies)}",
            f"Deal-breakers: {join(self.deal_breakers)}",
        ]
        if self.search_queries:
            lines.append("LinkedIn search queries:")
            lines += [f"  {number}. {query}" for number, query in enumerate(self.search_queries, 1)]
        return "\n".join(lines)


class FitScore(BaseModel):
    """Weighted fit of a candidate against a requirement. Components are 0..1."""

    skills: float = 0.0
    experience: float = 0.0
    domain: float = 0.0
    seniority: float = 0.0
    project: float = 0.0
    education: float = 0.0
    percent: int = 0
    reason: str = ""
    source: str = "rules"

    @property
    def label(self) -> str:
        if self.percent >= 80:
            return "Strong fit"
        if self.percent >= 60:
            return "Moderate fit"
        return "Stretch"


class Candidate(BaseModel):
    """A candidate found on LinkedIn or given in the user's list, with fit score."""

    name: str
    profile_url: str = ""
    headline: Optional[str] = None
    company: Optional[str] = None
    location: Optional[str] = None
    source: str = "Manual list"
    summary: Optional[str] = None
    about: Optional[str] = None
    skills: List[str] = Field(default_factory=list)
    experience_lines: List[str] = Field(default_factory=list)
    education_lines: List[str] = Field(default_factory=list)
    years_experience: Optional[float] = None
    open_to_work: str = "None found"
    open_to_work_evidence: Optional[str] = None
    fit: Optional[FitScore] = None

    @property
    def designation(self) -> str:
        return self.headline or (self.experience_lines[0] if self.experience_lines else "")

    def profile_text(self) -> str:
        """All candidate text used for keyword scoring."""
        parts = [
            self.headline, ", ".join(self.skills), self.summary, self.about,
            *self.experience_lines, *self.education_lines,
        ]
        return "\n".join(p for p in parts if p)
