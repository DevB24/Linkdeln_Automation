"""Turn a resume into facts for application forms: experience, education and skills."""

import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from lxml import etree

_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'

_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_MONTH_NUMBER = {name: number for number, name in enumerate(
    ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}
_DATE = rf"(?:{_MONTH}[\s,'’\-]*\d{{2,4}}|\d{{1,2}}\s*/\s*\d{{4}}|(?:19|20)\d{{2}})"
_NOW = r"(?:present|current(?:ly)?|now|today|till\s+date|to\s+date|ongoing)"
_RANGE = re.compile(
    rf"(?<![\w/])(?P<start>{_DATE})\s*(?:[–—‒\-]|to|until|till)\s*(?P<end>{_DATE}|{_NOW})(?![\w/])", re.I)

_HEADINGS = [
    ('experience', r"(?:(?:work|professional|employment|relevant|industry)\s+)?experience|employment(?:\s+history)?"
                   r"|work\s+history|career\s+history|internships?"),
    ('education', r"education(?:al)?(?:\s+(?:background|qualifications?|details))?|academics?"
                  r"|academic\s+(?:background|qualifications?)|qualifications?"),
    ('skills', r"(?:technical\s+|key\s+|core\s+)?skills?|technical\s+(?:expertise|proficiency)"
               r"|core\s+competencies|tech(?:nical)?\s+stack|technologies"),
    ('projects', r"(?:academic\s+|personal\s+|key\s+|selected\s+)?projects?"),
    ('certifications', r"(?:achievements?|certifications?|awards?|courses?|licen[sc]es?)"
                       r"(?:\s+(?:and|&)\s+(?:achievements?|certifications?|awards?|courses?))*"),
    ('summary', r"(?:professional\s+)?(?:summary|profile|objective)|about(?:\s+me)?"),
    ('languages', r"languages?"),
    ('other', r"interests?|hobbies|references?|publications?|declaration|personal\s+(?:details|information)"),
]
_SKILL_PREFIX = re.compile(
    r"^\s*(?:programming\s+)?(?:languages?|frameworks?|libraries|developer\s+tools|tools|technologies|databases?|"
    r"cloud|platforms?|skills?|technical\s+skills?|core\s+competencies|tech\s+stack)\s*[:–—-]\s*(?P<items>.*)$", re.I)
_TITLE_WORDS = re.compile(
    r"\b(?:engineer|developer|analyst|manager|scientist|intern|consultant|lead|architect|specialist|associate|"
    r"officer|director|designer|administrator|programmer|researcher|trainee|executive|head|founder|owner|"
    r"technician|tester|annotator|assistant|coordinator|supervisor|president)\b", re.I)
LEVELS = {
    'doctorate': re.compile(r"\b(?:ph\.?\s?d|doctorate|doctoral)\b", re.I),
    'master': re.compile(r"\bmasters?\b|\bm\.?\s?tech\b|\bm\.?\s?sc\b|\bmca\b|\bmba\b|\bm\.e\b|post[- ]?graduate", re.I),
    'bachelor': re.compile(
        r"\bbachelors?\b|\bb\.?\s?tech\b|\bb\.?\s?sc\b|\bbca\b|\bbba\b|\bb\.e\b|\bb\.?\s?com\b|\bundergraduate\b", re.I),
    'diploma': re.compile(r"\bdiploma\b", re.I),
}
ABOVE = {'bachelor': {'bachelor', 'master', 'doctorate'}, 'master': {'master', 'doctorate'},
          'doctorate': {'doctorate'}, 'diploma': {'diploma'}}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_LINE = re.compile(r"[+()\d\s-]{10,20}")
_STATED = re.compile(
    r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b(?:\s+of)?(?:\s+[\w/&-]+){0,4}?\s+experience", re.I)

# Short names that would match ordinary words ("go", "r") are never matched unless listed here.
_SHORT_OK = {'ai', 'ml', 'cv', 'dl', 'js', 'tf', 'ui', 'ux', 'qa', 'bi', 'ci', 'cd'}
_FILLER = {'and', 'or', 'of', 'the', 'a', 'an', 'in', 'for', 'to', 'with', 'based', 'using'}

_SAME = [
    {'machine learning', 'ml'}, {'artificial intelligence', 'ai'},
    {'generative ai', 'genai', 'gen ai', 'generative artificial intelligence'},
    {'large language model', 'large language models', 'llm', 'llms'},
    {'natural language processing', 'nlp'}, {'computer vision', 'cv'}, {'deep learning', 'dl'},
    {'retrieval augmented generation', 'rag'}, {'scikit learn', 'sklearn'}, {'pytorch', 'torch'},
    {'tensorflow', 'tf'}, {'postgresql', 'postgres'}, {'javascript', 'js'}, {'kubernetes', 'k8s'},
    {'amazon web services', 'aws'}, {'google cloud', 'google cloud platform', 'gcp'},
    {'microsoft azure', 'azure'}, {'ci cd', 'cicd'}, {'optical character recognition', 'ocr'},
    {'github', 'git hub'}, {'node js', 'nodejs'}, {'react js', 'reactjs'},
    {'ml engineering', 'machine learning engineering', 'ml engineer', 'machine learning engineer',
     'ai engineering', 'ai engineer', 'ai ml engineer'},
]
# term -> things on a resume that show it (one direction only: PostgreSQL shows SQL, not the reverse).
SHOWN_BY = {
    'sql': {'postgresql', 'postgres', 'mysql', 'sqlite', 'sql server', 'mariadb'},
    'database': {'sql', 'postgresql', 'postgres', 'mysql', 'mongodb', 'sqlite', 'bigquery', 'neo4j', 'redis', 'dynamodb'},
    'nosql': {'mongodb', 'dynamodb', 'cassandra', 'redis', 'neo4j', 'firebase', 'couchdb'},
    'rest api': {'api', 'fastapi', 'flask', 'django', 'express', 'spring boot', 'restful api'},
    'data analysis': {'data analyst', 'data analytics'},
    'agentic': {'agent', 'ai agent', 'langgraph', 'crewai', 'autogen', 'adk'},
    'agentic ai': {'agent', 'ai agent', 'langgraph', 'crewai', 'autogen', 'adk'},
    'cloud': {'aws', 'gcp', 'azure', 'google cloud'},
}
ALIASES: Dict[str, Set[str]] = {}
for _group in _SAME:
    for _name in _group:
        ALIASES.setdefault(_name, set()).update(_group)


def fold(text: str) -> str:
    """Lower-case with punctuation turned into spaces, so 'scikit-learn' and 'Scikit learn' compare equal."""
    text = text.casefold().replace('’', "'")
    return ' '.join(re.sub(r"[^\w+#\s]", ' ', text).split())


@lru_cache(maxsize=2048)
def _word(variant: str) -> 're.Pattern[str]':
    return re.compile(rf"(?<![\w+#]){re.escape(variant)}(?![\w+#])")


def whole_years(total: float) -> int:
    """Whole years for a form box. Never rounds up, except that half a year or more counts as one."""
    return int(total + 1e-9) if total >= 1 else (1 if total >= 0.5 else 0)


def read_resume_text(path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == '.pdf':
        from pypdf import PdfReader
        return '\n'.join(page.extract_text() or '' for page in PdfReader(str(path)).pages)
    if suffix == '.docx':
        with zipfile.ZipFile(path) as archive:
            xml = archive.read('word/document.xml')
        root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
        lines = []
        for paragraph in root.iter(f'{_W}p'):
            pieces = [node.text or '' if node.tag == f'{_W}t' else ' '
                      for node in paragraph.iter(f'{_W}t', f'{_W}tab', f'{_W}br')]
            lines.append(''.join(pieces))
        return '\n'.join(lines)
    if suffix in ('.txt', '.md'):
        return path.read_text(encoding='utf-8', errors='replace')
    raise ValueError(f'Cannot read a {suffix or "this kind of"} resume. Use PDF, DOCX or TXT.')


def _month_index(text: str, today: date, end: bool) -> Optional[int]:
    """Months since year 0 for a resume date, or None."""
    value = text.strip().casefold()
    now = today.year * 12 + today.month - 1
    if re.fullmatch(_NOW, value, re.I):
        return now
    named = re.fullmatch(rf"({_MONTH})[\s,'’\-]*(\d{{2,4}})", value)
    if named:
        year = int(named.group(2))
        year += 2000 if year < 100 else 0
        return year * 12 + _MONTH_NUMBER[named.group(1)[:3]] - 1
    numeric = re.fullmatch(r"(\d{1,2})\s*/\s*(\d{4})", value)
    if numeric and 1 <= int(numeric.group(1)) <= 12:
        return int(numeric.group(2)) * 12 + int(numeric.group(1)) - 1
    if re.fullmatch(r"(?:19|20)\d{2}", value):
        return min(int(value) * 12 + 11, now) if end else int(value) * 12
    return None


def _label(index: int) -> str:
    year, month = divmod(index, 12)
    return f"{['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][month]} {year}"


@dataclass
class Role:
    title: str
    company: str
    start: int
    end: int

    @property
    def dates(self) -> str:
        return f'{_label(self.start)} - {_label(self.end)}'


def _split_role(head: str) -> Tuple[str, str]:
    parts = [part.strip(" ,;:-–—|•·") for part in
             re.split(r"\s+[–—-]\s+|\s*\|\s*|\s+(?:at|@)\s+|,\s+", head)]
    parts = [part for part in parts if part]
    if not parts:
        return '', ''
    title = next((part for part in parts if _TITLE_WORDS.search(part)), parts[0])
    others = [part for part in parts if part != title]
    return title, others[0] if others else ''


def _heading(line: str) -> Optional[str]:
    text = line.strip().rstrip(':').strip()
    if not text or len(text) > 45:
        return None
    return next((name for name, pattern in _HEADINGS if re.fullmatch(pattern, text, re.I)), None)


def _sections(lines: List[str]) -> Dict[str, List[str]]:
    sections: Dict[str, List[str]] = {'header': []}
    current = 'header'
    for line in lines:
        name = _heading(line)
        if name:
            current = name
            sections.setdefault(current, [])
        else:
            sections[current].append(line)
    return sections


def _roles(lines: List[str], today: date, named_only: bool) -> List[Role]:
    roles = []
    previous = ''
    for line in lines:
        text = line.strip()
        if not text:
            continue
        if text[0] in '•·●▪*-–—':
            continue
        match = _RANGE.search(text)
        if match:
            start = _month_index(match.group('start'), today, end=False)
            end = _month_index(match.group('end'), today, end=True)
            named = bool(re.match(_MONTH, match.group('start'), re.I) or '/' in match.group('start'))
            if start is not None and end is not None and end >= start and (named or not named_only):
                head = (text[:match.start()] + ' ' + text[match.end():]).strip()
                if len(head.split()) > 14:
                    previous = text
                    continue  # a sentence, not a role heading
                title, company = _split_role(head or previous)
                roles.append(Role(title, company, start, end))
        previous = text
    return roles


def _levels(text: str) -> Set[str]:
    return {level for level, pattern in LEVELS.items() if pattern.search(text)}


def _skills(lines: List[str], skill_section: List[str]) -> List[str]:
    entries: List[str] = []
    block: Optional[str] = None
    for line in lines:
        text = line.strip()
        prefix = _SKILL_PREFIX.match(text)
        if prefix:
            if block is not None:
                entries.append(block)
            block = prefix.group('items')
        elif block is not None:
            if ',' in text and not _heading(text) and text[0] not in '•·●▪*-–—':
                block += ' ' + text  # a list wrapped onto the next line
            else:
                entries.append(block)
                block = None
    if block is not None:
        entries.append(block)
    entries.extend(line for line in skill_section if ',' in line or '•' in line)
    seen: Set[str] = set()
    skills = []
    for entry in entries:
        for item in re.split(r"[,;|•·●▪]", entry):
            item = ' '.join(item.split()).strip(' .:-–—')
            if 1 < len(item) <= 40 and item.casefold() not in seen:
                seen.add(item.casefold())
                skills.append(item)
    return skills


@dataclass
class ResumeProfile:
    name: str = ''
    email: str = ''
    phone: str = ''
    roles: List[Role] = field(default_factory=list)
    education: List[str] = field(default_factory=list)
    degrees: Set[str] = field(default_factory=set)
    skills: List[str] = field(default_factory=list)
    stated_years: Optional[float] = None
    override_years: Optional[float] = None
    declared: List[str] = field(default_factory=list)
    text: str = ''
    _folded: str = field(default='', init=False, repr=False)
    _declared_folded: str = field(default='', init=False, repr=False)
    _education_folded: str = field(default='', init=False, repr=False)

    def __post_init__(self):
        self._folded = fold(self.text)
        self._declared_folded = fold(' '.join(self.declared))
        self._education_folded = fold(' '.join(self.education))

    @property
    def computed_years(self) -> Optional[float]:
        spans = sorted((role.start, role.end) for role in self.roles)
        if not spans:
            return None
        months, (start, end) = 0, spans[0]
        for next_start, next_end in spans[1:]:
            if next_start <= end + 1:
                end = max(end, next_end)
            else:
                months += end - start + 1
                start, end = next_start, next_end
        return (months + end - start + 1) / 12

    @property
    def total_years(self) -> Optional[float]:
        if self.override_years is not None:
            return self.override_years
        return self.computed_years if self.computed_years is not None else self.stated_years

    @property
    def form_years(self) -> Optional[int]:
        total = self.total_years
        return None if total is None else whole_years(total)

    @property
    def current_role(self) -> Optional[Role]:
        return max(self.roles, key=lambda role: role.end, default=None)

    @property
    def current_title(self) -> str:
        return self.current_role.title if self.current_role else ''

    @property
    def current_company(self) -> str:
        return self.current_role.company if self.current_role else ''

    def has_degree(self, level: str) -> bool:
        return bool(self.degrees & ABOVE.get(level, set()))

    def education_mentions(self, term: str) -> bool:
        key = fold(term)
        return bool(key) and bool(_word(key).search(self._education_folded))

    def mentions(self, term: str) -> bool:
        """True when the resume, or a skill you declared in the preferences, shows this skill."""
        key = fold(term)
        if not key or (len(key) <= 2 and key not in _SHORT_OK):
            return False
        names = self._variants(key)
        if any(_word(name).search(self._folded) or _word(name).search(self._declared_folded) for name in names):
            return True
        words = [word for word in key.split() if word not in _FILLER]
        return len(words) > 1 and self._words_near(words)

    @staticmethod
    def _variants(key: str) -> Set[str]:
        names = {key} | ALIASES.get(key, set()) | SHOWN_BY.get(key, set())
        if key.endswith('s') and len(key) > 3:
            singular = key[:-1]
            names |= {singular} | ALIASES.get(singular, set()) | SHOWN_BY.get(singular, set())
        return names | {name + 's' for name in list(names) if len(name) > 3}

    def _words_near(self, words: List[str]) -> bool:
        """Every word of a multi-word skill appears within a short stretch of the resume."""
        tokens = self._folded.split()
        spots = [[i for i, token in enumerate(tokens) if token == word] for word in words]
        if not all(spots):
            return False
        return any(all(any(abs(i - first) <= len(words) + 2 for i in group) for group in spots[1:])
                   for first in spots[0])

    def summary(self) -> List[str]:
        lines = []
        if self.name:
            lines.append(f'Name: {self.name}')
        if self.email or self.phone:
            lines.append(f'Contact: {self.email} {self.phone}'.rstrip())
        computed, stated = self.computed_years, self.stated_years
        if self.override_years is not None:
            lines.append(f'Experience: {self.override_years:g} years (set in preferences); forms get {self.form_years}')
        elif computed is not None:
            note = f'; the resume says {stated:g}' if stated is not None else ''
            lines.append(f'Experience: {computed:.1f} years from dated roles{note}; forms get {self.form_years}')
        elif stated is not None:
            lines.append(f'Experience: {stated:g} years as stated in the resume; forms get {self.form_years}')
        else:
            lines.append('Experience: not found. Set "experience_years" in the preferences.')
        lines.extend(f'  {role.title} @ {role.company or "?"}  {role.dates}' for role in self.roles)
        lines.append('Education: ' + ('; '.join(self.education) if self.education else 'not found')
                     + (f'  [{", ".join(sorted(self.degrees))}]' if self.degrees else ''))
        lines.append(f'Skills ({len(self.skills)}): ' + (', '.join(self.skills) or 'none found'))
        return lines


def parse_resume(text: str, today: Optional[date] = None) -> ResumeProfile:
    today = today or date.today()
    lines = [line.strip() for line in text.replace('\r', '\n').split('\n')]
    sections = _sections(lines)

    experience = sections.get('experience')
    roles = _roles(experience, today, named_only=False) if experience else _roles(
        [line for name, group in sections.items() if name not in ('education', 'certifications', 'projects')
         for line in group], today, named_only=True)

    education = [line for line in sections.get('education', []) if line][:8]
    degrees = _levels(' '.join(education)) or _levels(text)

    first = next((line for line in lines if line), '')
    name = first if 0 < len(first) <= 40 and '@' not in first and not re.search(r'\d', first) else ''
    email = (_EMAIL.search(text) or [''])[0] if _EMAIL.search(text) else ''
    phone = ''
    for line in lines[:80]:
        digits = re.sub(r'\D', '', line)
        if _PHONE_LINE.fullmatch(line) and 10 <= len(digits) <= 13:
            phone = line
            break
    stated = _STATED.search(text[:2500])

    return ResumeProfile(
        name=name, email=email, phone=phone, roles=roles, education=education, degrees=degrees,
        skills=_skills(lines, sections.get('skills', [])),
        stated_years=float(stated.group(1)) if stated else None, text=text,
    )
