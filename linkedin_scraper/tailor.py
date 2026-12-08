"""Tailor your resume to one job's description, using only what your resume already says.

Your resume lives in a master file (default job_data/resume_master.md): a clean copy you review once.

    # Your Name
    you@example.com | +91 99999 99999 | https://www.linkedin.com/in/you/

    ## Summary
    One paragraph.

    ## Experience
    ### Job Title – Company | Jan 2023 – Present | City
    - One achievement per bullet.

    ## Technical Skills
    Languages: Python, SQL

For each job the resume is reordered, never rewritten: the skills and bullets that match the job description come
first and a "Key skills for this role" line repeats skills you already list. Skills the job asks for that the master
does not show are reported and never added. A check proves nothing was added or dropped before the PDF is made.
The PDF keeps your own resume's file name and is saved as <resumes folder>/<company>/<job id>/<file name>.pdf.

When an LLM key is set in .env, llm_tailor.py is used instead: it may reword lines in the job's terms and add skills
closely related to ones a role or project already shows, with every change checked; this reordering is the fallback.
"""

import html
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, List, Optional, Pattern, Set, Tuple
from urllib.parse import urlsplit

from lxml import etree, html as lxml_html
from playwright.async_api import Error as PlaywrightError, async_playwright

from .resume import ALIASES, SHOWN_BY, fold

MAX_KEY_SKILLS = 12
MAX_PDF_BYTES = 1_500_000  # LinkedIn takes resumes under 2 MB

# Technologies a job may ask for. Used to name what the job wants and your resume does not show.
COMMON_TECH = (
    'Python', 'Java', 'JavaScript', 'TypeScript', 'C++', 'C#', 'Rust', 'Scala', 'Kotlin', 'SQL', 'NoSQL', 'Bash',
    'Machine Learning', 'Deep Learning', 'NLP', 'Computer Vision', 'LLM', 'Generative AI', 'RAG', 'LangChain',
    'LangGraph', 'LlamaIndex', 'OpenAI', 'Hugging Face', 'Transformers', 'PyTorch', 'TensorFlow', 'Keras',
    'scikit-learn', 'XGBoost', 'LightGBM', 'Pandas', 'NumPy', 'SciPy', 'OpenCV', 'YOLO', 'OCR', 'BERT', 'GPT',
    'Stable Diffusion', 'Reinforcement Learning', 'Time Series', 'Forecasting', 'Recommendation Systems',
    'Prompt Engineering', 'Fine-tuning', 'Vector Database', 'FAISS', 'Pinecone', 'ChromaDB', 'Weaviate',
    'Embeddings', 'MLOps', 'LLMOps', 'MLflow', 'Kubeflow', 'SageMaker', 'Vertex AI', 'Azure ML', 'Azure OpenAI',
    'ONNX', 'TensorRT', 'Triton', 'Statistics', 'A/B Testing', 'Feature Engineering', 'Data Science',
    'Data Engineering', 'ETL', 'Data Pipelines', 'AI Agents', 'Agentic AI', 'MCP', 'CrewAI', 'AutoGen',
    'AWS', 'Azure', 'GCP', 'Docker', 'Kubernetes', 'Terraform', 'Ansible', 'Jenkins', 'Git', 'GitHub Actions',
    'CI/CD', 'Linux', 'Microservices', 'REST API', 'GraphQL', 'gRPC', 'FastAPI', 'Flask', 'Django', 'Spring Boot',
    'Node.js', 'React', 'Streamlit', 'Gradio', 'PostgreSQL', 'MySQL', 'MongoDB', 'Redis', 'Elasticsearch', 'Kafka',
    'Spark', 'PySpark', 'Hadoop', 'Airflow', 'dbt', 'Snowflake', 'Databricks', 'BigQuery', 'Redshift', 'Neo4j',
    'Power BI', 'Tableau',
)
# Too common to say anything about a job, or too short to match safely.
_IGNORED = {'ai', 'ml', 'api', 'ui', 'ux', 'cpu', 'poc', 'ci', 'cd', 'qa', 'in', 'on', 'at', 'to', 'of'}
_SKILLS = re.compile(r'skill', re.I)
_PROJECTS = re.compile(r'project', re.I)
_SUMMARY = re.compile(r'summary|profile|objective', re.I)
_SHAPED = re.compile(r"[A-Za-z][A-Za-z0-9+#.]*")


class TailorError(Exception):
    """The resume could not be tailored; the original resume should be sent instead."""


@dataclass
class Block:
    heading: str = ''
    lines: List[str] = field(default_factory=list)
    bullets: List[str] = field(default_factory=list)


@dataclass
class Section:
    title: str
    blocks: List[Block] = field(default_factory=list)


@dataclass
class Master:
    name: str
    contact: List[str]
    sections: List[Section]


@dataclass
class Tailored:
    master: Master  # the same content, reordered
    key_skills: List[str]
    emphasised: List[str]  # what the job asks for and the resume shows, most wanted first
    missing: List[str]  # what the job asks for and the resume does not show


@dataclass
class JobResume:
    path: Path
    note: str
    details: List[str] = field(default_factory=list)  # each change the AI made, for the tailor command to show


def parse_master(text: str) -> Master:
    name, contact = '', []
    sections: List[Section] = []
    section: Optional[Section] = None
    block: Optional[Block] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('## '):
            section, block = Section(line[3:].strip()), None
            sections.append(section)
        elif line.startswith('# ') and not name and not sections:
            name = line[2:].strip()
        elif section is None:
            contact.extend(part.strip() for part in line.split(' | ') if part.strip())
        elif line.startswith('### '):
            block = Block(heading=line[4:].strip())
            section.blocks.append(block)
        else:
            if block is None:
                block = Block()
                section.blocks.append(block)
            if line.startswith('- '):
                block.bullets.append(line[2:].strip())
            else:
                block.lines.append(line)
    if not name or not sections:
        raise ValueError('The master resume needs "# Your Name" first and at least one "## Section".')
    return Master(name, contact, sections)


def read_master(path) -> Master:
    return parse_master(Path(path).read_text(encoding='utf-8'))


def _skill_line(line: str) -> Tuple[str, List[str]]:
    label, colon, rest = line.partition(':')
    if not colon or len(label) > 30 or ',' in label:
        label, rest = '', line
    return label.strip(), [item.strip() for item in rest.split(',') if item.strip()]


def _skill_items(master: Master) -> List[str]:
    return [item for section in master.sections if _SKILLS.search(section.title)
            for block in section.blocks for line in block.lines for item in _skill_line(line)[1]]


def _text_of(master: Master) -> str:
    parts = [master.name, *master.contact]
    for section in master.sections:
        parts.append(section.title)
        for block in section.blocks:
            parts.extend([block.heading, *block.lines, *block.bullets])
    return '\n'.join(part for part in parts if part)


class _Term:
    """A skill or technology. A job names it one way (LLM, large language models); a resume can show it more ways
    (PostgreSQL shows SQL), exactly as the form answers decide what your resume shows."""

    def __init__(self, display: str):
        self.display = display
        key = fold(display)
        asked = {key} | ALIASES.get(key, set())
        self.names = sorted(asked)
        self._asked = self._compile(asked)
        self._shown = self._compile(asked | SHOWN_BY.get(key, set()))

    @staticmethod
    def _stem(name: str) -> str:
        """Without a plural 's', so 'Transformers' also finds 'transformer'."""
        return name[:-1] if name.endswith('s') and len(name) > 3 else name

    @classmethod
    def _compile(cls, names: Set[str]) -> Optional[Pattern[str]]:
        usable = sorted({cls._stem(name) for name in names if len(name) > 2 and name not in _IGNORED},
                        key=len, reverse=True)
        # One pattern, so a phrase that matches two spellings still counts once.
        return re.compile(rf'(?<![\w+#])(?:{"|".join(re.escape(name) for name in usable)})s?(?![\w+#])') if usable else None

    @property
    def usable(self) -> bool:
        return self._asked is not None

    def count(self, job_text: str) -> int:
        """How often the job asks for it (folded text)."""
        return len(self._asked.findall(job_text)) if self._asked else 0

    def appears_in(self, resume_text: str) -> bool:
        """Whether the text shows it (folded text)."""
        return bool(self._shown and self._shown.search(resume_text))


def _components(item: str) -> List[str]:
    """'PyTorch/Keras' and 'Vision Language Modeling (VLM)' name more than one thing."""
    parts = [item] if '/' in item and len(item) <= 4 else re.split(r'\s*/\s*|\s*\(|\)|\s+and\s+', item)
    return [part.strip() for part in [item, *parts] if part.strip()]


def _shaped_terms(text: str) -> List[str]:
    """Names that look like technologies: OCR, TensorFlow, YOLOv5, S3. A hyphen separates names (GPT-2)."""
    found = []
    for token in _SHAPED.findall(text):
        for piece in token.strip('.').split('-'):
            letters = re.sub(r'[^A-Za-z]', '', piece)
            shaped = (re.search(r'[a-z][A-Z]', piece) or re.search(r'[A-Za-z]\d|\d[A-Za-z]', piece)
                      or (len(letters) >= 3 and letters.isupper()))
            if len(piece) > 2 and shaped:
                found.append(piece)
    return found


def _vocabulary(master: Master) -> List[_Term]:
    """Terms from the master first (they are on the resume by definition), then the common technologies."""
    candidates = [part for item in _skill_items(master) for part in _components(item)]
    candidates += _shaped_terms(_text_of(master)) + list(COMMON_TECH)
    terms: Dict[str, _Term] = {}
    for candidate in candidates:
        term = _Term(candidate)
        if term.usable:
            terms.setdefault(term.names[0], term)
    return list(terms.values())


def tailor(master: Master, job_text: str) -> Tailored:
    """Reorder the master so what the job asks for comes first. Nothing is added, changed or dropped."""
    wanted_text, resume_text = fold(job_text), fold(_text_of(master))
    weights: Dict[str, int] = {}
    matched: List[_Term] = []
    missing: List[str] = []
    for term in _vocabulary(master):
        count = term.count(wanted_text)
        if not count:
            continue
        if term.appears_in(resume_text):
            matched.append(term)
            weights[term.names[0]] = min(count, 3)
        elif term.display in COMMON_TECH:
            missing.append(term.display)

    def score(text: str) -> int:
        folded = fold(text)
        return sum(weights[term.names[0]] for term in matched if term.appears_in(folded))

    def by_score(items: List[str]) -> List[str]:
        return [item for _, _, item in sorted((-score(item), index, item) for index, item in enumerate(items))]

    sections: List[Section] = []
    for section in master.sections:
        skills, projects = bool(_SKILLS.search(section.title)), bool(_PROJECTS.search(section.title))
        blocks = []
        for block in section.blocks:
            lines = block.lines
            if skills:
                lines = []
                for line in block.lines:
                    label, items = _skill_line(line)
                    ordered = by_score(items)
                    lines.append(f'{label}: {", ".join(ordered)}' if label else ', '.join(ordered))
            blocks.append(replace(block, lines=list(lines), bullets=by_score(block.bullets)))
        if projects:
            blocks = [b for _, _, b in sorted(
                (-sum(score(text) for text in [b.heading, *b.bullets]), index, b) for index, b in enumerate(blocks))]
        sections.append(Section(section.title, blocks))

    key_skills = [item for item in by_score(list(dict.fromkeys(_skill_items(master)))) if score(item)][:MAX_KEY_SKILLS]
    wanted = [term.display for term in sorted(matched, key=lambda t: -weights[t.names[0]])]
    words = {name: set(fold(name).split()) for name in missing}
    # "OpenAI" is not listed beside "Azure OpenAI".
    missing = [name for name in missing if not any(words[name] < words[other] for other in missing)]
    return Tailored(Master(master.name, list(master.contact), sections), key_skills, wanted, missing)


def _units(master: Master) -> Counter:
    """Every piece of text in a resume, ignoring order. Skill lists count item by item."""
    units: Counter = Counter()
    units[master.name] += 1
    units.update(master.contact)
    for section in master.sections:
        units[f'section:{section.title}'] += 1
        skills = bool(_SKILLS.search(section.title))
        for block in section.blocks:
            if block.heading:
                units[f'heading:{block.heading}'] += 1
            for line in block.lines:
                if skills:
                    label, items = _skill_line(line)
                    units[f'label:{label}'] += 1
                    units.update(f'item:{item}' for item in items)
                else:
                    units[line] += 1
            units.update(f'bullet:{bullet}' for bullet in block.bullets)
    return units


def check_lossless(master: Master, tailored: Tailored) -> None:
    """Raise unless the tailored resume holds exactly the master's content and its skills line only repeats the master's."""
    if _units(master) != _units(tailored.master):
        raise TailorError('The tailored resume does not match your master resume, so it was not used.')
    known = {fold(item) for item in _skill_items(master)}
    if any(fold(skill) not in known for skill in tailored.key_skills):
        raise TailorError('The key skills line holds a skill that is not in your master resume.')
    same_order = ([s.title for s in master.sections] == [s.title for s in tailored.master.sections]
                  and all([b.heading for b in a.blocks] == [b.heading for b in b2.blocks]
                          for a, b2 in zip(master.sections, tailored.master.sections) if not _PROJECTS.search(a.title)))
    if not same_order:
        raise TailorError('The tailored resume changed the order of your sections or roles.')


def _link(item: str) -> str:
    parts = urlsplit(item)
    if parts.scheme == 'https' and parts.netloc and ' ' not in item:
        shown = (parts.netloc.removeprefix('www.') + parts.path).rstrip('/')
        return f'<a href="{html.escape(item, quote=True)}">{html.escape(shown)}</a>'
    return html.escape(item)


def _row(text: str, css: str) -> str:
    left, _, right = text.partition(' | ')
    right_html = f'<span class="right">{html.escape(right)}</span>' if right else ''
    return f'<div class="{css}"><span>{html.escape(left)}</span>{right_html}</div>'


def to_html(tailored: Tailored) -> str:
    master = tailored.master
    out = [f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(master.name)} - Resume</title>',
           f'<style>{_CSS}</style></head><body>', f'<h1>{html.escape(master.name)}</h1>']
    if master.contact:
        out.append('<p class="contact">' + ' &middot; '.join(_link(item) for item in master.contact) + '</p>')
    key_line = ''
    if tailored.key_skills:
        key_line = ('<p class="key"><b>Key skills for this role:</b> '
                    + html.escape(', '.join(tailored.key_skills)) + '</p>')
    placed = False
    for section in master.sections:
        out.append(f'<section><h2>{html.escape(section.title)}</h2>')
        skills = bool(_SKILLS.search(section.title))
        for block in section.blocks:
            out.append('<div class="block">')
            if block.heading:
                out.append(_row(block.heading, 'head'))
            for line in block.lines:
                label, items = _skill_line(line) if skills else ('', [])
                if skills:
                    prefix = f'<b>{html.escape(label)}:</b> ' if label else ''
                    out.append(f'<p>{prefix}{html.escape(", ".join(items))}</p>')
                elif ' | ' in line:
                    out.append(_row(line, 'line'))
                else:
                    out.append(f'<p>{html.escape(line)}</p>')
            if block.bullets:
                out.append('<ul>' + ''.join(f'<li>{html.escape(bullet)}</li>' for bullet in block.bullets) + '</ul>')
            out.append('</div>')
        if key_line and not placed and _SUMMARY.search(section.title):
            out.append(key_line)
            placed = True
        out.append('</section>')
    if key_line and not placed:
        out.insert(4 if master.contact else 3, key_line)
    out.append('</body></html>')
    return ''.join(out)


_CSS = '''
@page { size: A4; margin: 14mm 15mm; }
body { font-family: Arial, Helvetica, sans-serif; font-size: 10pt; line-height: 1.32; color: #111; margin: 0; }
h1 { font-size: 21pt; margin: 0 0 3pt; }
.contact { margin: 0 0 6pt; color: #333; font-size: 9.5pt; }
.contact a { color: #1a4f8b; text-decoration: none; }
h2 { font-size: 10.5pt; text-transform: uppercase; letter-spacing: .6pt; border-bottom: 1px solid #555;
     margin: 11pt 0 4pt; padding-bottom: 1pt; }
p { margin: 2pt 0; }
.key { margin: 5pt 0 0; }
.block { break-inside: avoid; margin-top: 5pt; }
.head, .line { display: flex; justify-content: space-between; gap: 12pt; }
.head { font-weight: bold; }
.right { white-space: nowrap; font-weight: normal; }
ul { margin: 2pt 0 0; padding-left: 14pt; }
li { margin: 1.5pt 0; }
'''


_RESERVED_NAMES = re.compile(r'(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?', re.I)  # cannot be a Windows file name


def company_folder(company: str) -> str:
    """The company's name as a folder name that is safe on Windows, macOS and Linux."""
    text = ''.join(' ' if char in '<>:"/\\|?*' or unicodedata.category(char)[0] == 'C' else char for char in company)
    text = ' '.join(text.split())[:60].strip(' .')
    if not text:
        return 'Unknown company'
    return text + '_' if _RESERVED_NAMES.fullmatch(text) else text


def resume_path(folder: Path, company: str, job_id: str, filename: str) -> Path:
    """Where the resume for one job is kept: <folder>/<company>/<job id>/<file name>.

    The file keeps your own resume's name, since that is what the employer sees. The company folder tells the resumes
    apart, and a folder per job keeps two jobs at one company from overwriting each other.
    """
    return Path(folder) / company_folder(company) / (re.sub(r'\D', '', job_id) or 'job') / filename


def default_filename(name: str) -> str:
    """A tidy file name from the person's name, for when the original resume's name is not known."""
    folded = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode()
    return (re.sub(r'[^A-Za-z0-9]+', '_', folded).strip('_')[:40].strip('_') + '_Resume.pdf').lstrip('_')


def parse_job_header(markup: str) -> Tuple[str, str]:
    """The job title and company from a public job page."""
    if not markup.strip():
        return '', ''
    try:
        root = lxml_html.fromstring(markup)
    except etree.ParserError:
        return '', ''

    def first(*paths: str) -> str:
        for path in paths:
            found = ' '.join(''.join(root.xpath(path)).split())
            if found:
                return found
        return ''

    return (first('//h2[contains(@class, "top-card-layout__title")]//text()', '//h1//text()'),
            first('//a[contains(@class, "topcard__org-name-link")]//text()',
                  '(//*[contains(@class, "topcard__flavor")])[1]//text()'))


class PdfRenderer:
    """A headless Chromium of its own: only headless Chromium can print a PDF, and the main browser may be visible."""

    async def __aenter__(self) -> 'PdfRenderer':
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True)
        self.page = await self._browser.new_page()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self._browser.close()
        await self._playwright.stop()

    async def render(self, markup: str, path: Path) -> None:
        await self.page.set_content(markup)
        await self.page.pdf(path=str(path), prefer_css_page_size=True, print_background=True)


class ResumeTailor:
    def __init__(self, master: Master, renderer: PdfRenderer, folder: Path, filename: str = '', llm=None):
        """`filename` is your own resume's file name, which the tailored copies keep (as a PDF).

        `llm` (an llm_tailor.LlmTailor) rewords the resume for each job; without it, or when it fails, the resume is
        only reordered.
        """
        self.master, self.renderer, self.folder, self.llm = master, renderer, Path(folder), llm
        stem = Path(filename).stem if filename else ''
        self.filename = f'{stem}.pdf' if stem else default_filename(master.name)

    async def for_job(self, job_id: str, company: str, job_text: str) -> Optional[JobResume]:
        """The resume for one job, or None when nothing in it matches the job text."""
        made, fallback = None, ''
        if self.llm is not None:
            try:
                made = await self.llm.tailor(self.master, job_text)
            except TailorError as error:
                fallback = f'{error} Reordered instead. '
        if made is not None:
            tailored = made.tailored
        else:
            tailored = tailor(self.master, job_text)
            if not tailored.emphasised:
                return None
            check_lossless(self.master, tailored)
        path = resume_path(self.folder, company, job_id, self.filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            await self.renderer.render(to_html(tailored), path)
        except PlaywrightError as error:
            raise TailorError(f'The PDF could not be made: {" ".join(str(error).split())[:120]}') from None
        if not 0 < path.stat().st_size <= MAX_PDF_BYTES:
            raise TailorError('The PDF came out empty or too large for LinkedIn.')
        shown = f'{self.folder.name}/{path.relative_to(self.folder).as_posix()}'
        if made is not None:
            return JobResume(path, f'Resume tailored by AI to this job ({shown}); {made.note()}', made.details())
        note = f'{fallback}Resume tailored to this job ({shown}); emphasised: {", ".join(tailored.emphasised[:8])}'
        if tailored.missing:
            note += f'; asked for but not on your resume, so left out: {", ".join(tailored.missing[:8])}'
        return JobResume(path, note)
