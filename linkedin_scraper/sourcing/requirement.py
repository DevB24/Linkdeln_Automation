"""Turn a job description into a HiringRequirement: AI model first, keyword rules as fallback."""

import logging
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from pydantic import ValidationError

from ..models.candidate import HiringRequirement
from .llm import LLMClient, LLMError
from .vocabulary import (
    DEGREE_PATTERNS,
    KNOWN_CITIES,
    SENIORITY_YEARS,
    STUDY_FIELDS,
    canonical_skills,
    dedupe,
    find_skills,
    nearby_cities,
    title_variants,
)

logger = logging.getLogger(__name__)

MAX_MUST_HAVE = 12
MAX_QUERIES = 8

_YEARS_RANGE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*\+?\s*(?:-|–|—|to)\s*(\d{1,2})(?!\d)\s*\+?\s*(?:years?|yrs?)", re.I
)
_YEARS_MIN_RE = re.compile(r"(?<!\d)(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I)
_CTC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?)", re.I)
_NOTICE_RE = re.compile(r"notice period[^.\n]{0,40}?(\d{1,3})\s*days", re.I)
_OPENINGS_RE = re.compile(r"\b(?:openings|positions|vacancies)\s*:?\s*(\d{1,3})\b", re.I)
_PREFERRED_RE = re.compile(
    r"preferred qualifications|preferred skills|nice[\s-]to[\s-]have|good[\s-]to[\s-]have|bonus points", re.I
)
# Upper-case headings anywhere (JDs pasted from PDFs lose line breaks), or headings on their own line.
_REQUIREMENTS_RE = re.compile(
    r"\b(?:REQUIREMENTS|QUALIFICATIONS|MUST[\s-]HAVES?)\b"
    r"|(?im:^\s*(?:requirements|qualifications|must[\s-]haves?|what you['’]ll need)\b)"
)
_SENIORITY_ALIASES = {
    "fresher": "Fresher", "junior": "Junior", "mid": "Mid", "senior": "Senior", "lead": "Lead",
}

_LLM_SYSTEM = """You extract structured hiring requirements from a job description for a recruiter.
Return only a JSON object with these keys:
job_title: string, the role title as written (no requisition ids)
company: string or null
department: string or null
openings: integer or null
must_have_skills: array of up to 12 short skill names, most important first
nice_to_have_skills: array of up to 12 short skill names
min_years: number or null
max_years: number or null
education: array of short strings (degrees and fields)
domain: string or null
work_location: city or null
work_mode: "Onsite", "Hybrid", "Remote" or null
ctc_range: string or null
max_notice_period: string or null
title_variants: array of 3-6 job titles that matching people use on LinkedIn, most common first
search_queries: array of 5-8 LinkedIn people-search keyword strings, narrowest first. Each has one job
title in double quotes, 1-2 must-have skills and one city: the target city (else the job's location)
in all but the last 1-2 queries, which may use the nearby cities. Example: "ML Engineer" PyTorch RAG Ahmedabad
Use null or [] for other keys when the job description does not say. Do not invent facts."""


def _field(text: str, labels: str) -> Optional[str]:
    match = re.search(
        rf"\b(?:{labels})\s*:\s*(.+?)(?=\s+[A-Z][A-Za-z]{{1,15}}\s*:|\n|$)", text, re.I
    )
    return match.group(1).strip(" .,-") if match else None


def _guess_title(text: str) -> str:
    labelled = _field(text, "job title|position|role")
    if labelled:
        return labelled[:80]
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    first = re.split(
        r"\s+(?:req|requisition|dept|department|loc|location|exp|experience|openings|type)\b\s*[:#]",
        first, maxsplit=1, flags=re.I,
    )[0]
    first = re.split(r"\s[|–—-]\s", first)[0]
    return " ".join(first.split()[:8]) or "Unknown role"


def _find_city(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    hits = [(m.start(), city) for city in KNOWN_CITIES
            for m in [re.search(rf"\b{re.escape(city)}\b", text, re.I)] if m]
    return min(hits)[1] if hits else None


def _work_mode(text: str) -> Optional[str]:
    lowered = text.lower()
    if "hybrid" in lowered:
        return "Hybrid"
    if re.search(r"\bremote\b|work from home|\bwfh\b", lowered):
        return "Remote"
    if re.search(r"on-?site|in[- ]office|work from office", lowered):
        return "Onsite"
    return None


def _seniority_from_years(min_years: Optional[float]) -> Optional[str]:
    if min_years is None:
        return None
    if min_years >= 8:
        return "Lead"
    if min_years >= 5:
        return "Senior"
    if min_years >= 2:
        return "Mid"
    return "Junior" if min_years >= 1 else "Fresher"


def parse_requirement_rules(jd_text: str) -> Dict[str, Any]:
    """Keyword-based extraction. Less precise than the AI model but needs no API."""
    text = jd_text or ""
    split = _PREFERRED_RE.search(text)
    core = text[: split.start()] if split else text
    heading = _REQUIREMENTS_RE.search(core)

    # Skills in the requirements section come first, in the order the JD lists them.
    ranked = find_skills(text)
    core_skills = {s for s, _, _ in find_skills(core)}
    listed = [s for s, _, _ in sorted(find_skills(core[heading.start():]), key=lambda s: s[2])] if heading else []
    must = listed + [s for s, _, _ in ranked if s in core_skills and s not in listed]
    nice = [s for s, _, _ in ranked if s not in core_skills] + must[MAX_MUST_HAVE:]

    min_years = max_years = None
    years = _YEARS_RANGE_RE.search(text)
    if years:
        min_years, max_years = float(years.group(1)), float(years.group(2))
    else:
        single = _YEARS_MIN_RE.search(text)
        if single:
            min_years = float(single.group(1))

    education = [name for name, pattern in DEGREE_PATTERNS.items() if re.search(pattern, text, re.I)]
    education += [f for f in STUDY_FIELDS if re.search(rf"\b{f}\b", text, re.I)]

    ctc = _CTC_RE.search(text)
    notice = _NOTICE_RE.search(text)
    openings = _OPENINGS_RE.search(text)
    location_field = _field(text, "location|loc|work location")
    title = _guess_title(text)

    return {
        "job_title": title,
        "company": _field(text, "company|organi[sz]ation|employer"),
        "department": _field(text, "dept|department|team"),
        "openings": int(openings.group(1)) if openings else None,
        "must_have_skills": must[:MAX_MUST_HAVE],
        "nice_to_have_skills": nice[:MAX_MUST_HAVE],
        "min_years": min_years,
        "max_years": max_years,
        "education": education,
        "domain": _field(text, "domain|industry") or _field(text, "dept|department"),
        "work_location": _find_city(location_field) or _find_city(text),
        "work_mode": _work_mode(location_field or "") or _work_mode(text),
        "ctc_range": f"{ctc.group(1)}-{ctc.group(2)} LPA" if ctc else None,
        "max_notice_period": f"{notice.group(1)} days" if notice else None,
        "title_variants": title_variants(title),
        "search_queries": [],
    }


def parse_requirement_llm(
    jd_text: str, llm: LLMClient, cities: Iterable[str] = (), nearby: Iterable[str] = ()
) -> Dict[str, Any]:
    """Ask the AI model for the structured requirement and search queries. Raises LLMError on failure."""
    context = "".join(
        f"{label}: {', '.join(names)}\n" for label, names in (("Target cities", cities), ("Nearby cities", nearby)) if names
    )
    data = llm.chat_json(_LLM_SYSTEM, f"{context}\nJob description:\n<<<\n{jd_text[:15000]}\n>>>")
    for key in ("must_have_skills", "nice_to_have_skills"):
        if isinstance(data.get(key), list):
            data[key] = canonical_skills(str(s) for s in data[key])[:MAX_MUST_HAVE]
    queries = data.get("search_queries")
    data["search_queries"] = (
        dedupe(" ".join(str(q).split())[:120] for q in queries)[:MAX_QUERIES] if isinstance(queries, list) else []
    )
    return data


def default_search_queries(requirement: HiringRequirement) -> List[str]:
    """LinkedIn people-search keywords from the requirement, narrowest first (used without the AI model)."""
    cities = [c for c in requirement.candidate_locations if not c.lower().startswith("remote")]
    city = cities[0] if cities else ""
    titles = dedupe([requirement.job_title, *requirement.title_variants])[:3]
    skills = requirement.must_have_skills[:2]
    queries = []
    if len(skills) == 2:
        queries.append(f'"{titles[0]}" {skills[0]} {skills[1]} {city}')
    if skills:
        queries += [f'"{title}" {skills[0]} {city}' for title in titles]
    queries += [f'"{title}" {city}' for title in titles[:2]]
    queries += [f'"{titles[0]}" {nearby}' for nearby in requirement.nearby_locations]
    return dedupe(" ".join(q.split()) for q in queries)[:MAX_QUERIES]


def parse_requirement(
    jd_text: str,
    llm: Optional[LLMClient] = None,
    candidate_locations: Iterable[str] = (),
    seniority: Optional[str] = None,
    background: str = "Any",
    availability: str = "Any matching profile",
    exclude_companies: Iterable[str] = (),
    deal_breakers: Iterable[str] = (),
    job_title: Optional[str] = None,
) -> HiringRequirement:
    """
    Build the hiring requirement from a JD plus sourcing preferences.

    The AI model is used when available (one call returns the requirement and LinkedIn search
    queries); its empty fields fall back to keyword rules.
    """
    data = parse_requirement_rules(jd_text)
    wanted = dedupe(candidate_locations)
    if llm:
        try:
            llm_data = parse_requirement_llm(jd_text, llm, wanted, nearby_cities(wanted))
            data.update({k: v for k, v in llm_data.items() if k in data and v not in (None, "", [])})
        except LLMError as e:
            logger.warning(f"AI model could not read the JD, using keyword rules instead: {e}")

    if job_title:
        data["job_title"] = job_title
    variants = data.get("title_variants") or []
    data["title_variants"] = dedupe([data["job_title"], *variants, *title_variants(data["job_title"])])[:6]

    level = _SENIORITY_ALIASES.get((seniority or "").strip().lower())
    if level and data.get("min_years") is None and data.get("max_years") is None:
        data["min_years"], data["max_years"] = SENIORITY_YEARS[level.lower()]
    data["seniority"] = level or _seniority_from_years(data.get("min_years"))

    locations = wanted or ([data["work_location"]] if data.get("work_location") else [])
    remote_only = all(loc.lower().startswith("remote") for loc in locations) if locations else True
    data.update(
        candidate_locations=locations,
        nearby_locations=[] if remote_only else nearby_cities(locations),
        background=background,
        availability=availability,
        exclude_companies=dedupe(exclude_companies),
        deal_breakers=dedupe(deal_breakers),
        jd_text=jd_text,
    )
    try:
        requirement = HiringRequirement(**data)
    except ValidationError as e:
        logger.warning(f"AI model returned unexpected values, using keyword rules instead: {e}")
        rules = parse_requirement_rules(jd_text)
        requirement = HiringRequirement(**{**data, **rules, "title_variants": data["title_variants"]})
    if not requirement.search_queries:
        requirement.search_queries = default_search_queries(requirement)
    return requirement


def save_requirement(requirement: HiringRequirement, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(requirement.model_dump_json(indent=2), encoding="utf-8")


def load_requirement(path: Path) -> HiringRequirement:
    return HiringRequirement.model_validate_json(Path(path).read_text(encoding="utf-8"))
