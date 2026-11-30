"""Answer application questions from a resume.

A claim is made only when the resume, or a skill the user declared, shows it. Anything the resume cannot
settle (pay, notice period, relocation, legal status, an unlisted skill) is left for the user.
"""

import re
from datetime import date
from math import inf
from typing import Dict, List, Optional, Tuple

from .resume import LEVELS, ResumeProfile, fold, whole_years

# Year each recent technology became publicly available. Nobody has more years with it than this.
AVAILABLE_SINCE: Dict[str, float] = {
    'chatgpt': 2022.9, 'generative ai': 2022.5, 'genai': 2022.5, 'gen ai': 2022.5, 'llm': 2022.5, 'llms': 2022.5,
    'large language model': 2022.5, 'large language models': 2022.5, 'prompt engineering': 2022.5,
    'langchain': 2022.8, 'rag': 2023.0, 'retrieval augmented generation': 2023.0, 'gpt 4': 2023.2, 'llama': 2023.1,
    'agentic': 2023.2, 'ai agent': 2023.2, 'ai agents': 2023.2, 'autogen': 2023.7, 'crewai': 2023.9,
    'gemini': 2023.9, 'langgraph': 2024.0, 'mcp': 2024.9, 'model context protocol': 2024.9, 'adk': 2025.3,
}

# Topics a resume cannot answer (pay, availability, location, legal and personal details) and wordings
# that reverse a claim ("no", "less than"). These are never answered.
NEVER = re.compile(
    r"\b(?:ctc|salary|salaries|compensation|stipend|pay|notice|joining|joiner|join|immediately|relocat\w*|commut\w*|"
    r"comfortable|willing\w*|open to|authori[sz]\w*|sponsor\w*|visa|citizen\w*|gender|disabilit\w*|veteran|ethnic\w*|"
    r"race|religio\w*|criminal|convict\w*|background check|referr\w*|hear about|location|where do you live|"
    r"currently living|reside|residing|originally|nationality|marital|birth|age|hybrid|onsite|on-site|remote|"
    r"shift|weekend|travel|passport|licen[sc]e\w*|clearance|vaccin\w*|drug (?:test|screen\w*)|"
    r"medical (?:exam\w*|condition\w*)|no|not|never|none|without|except|unless|less than|fewer than|under|below|"
    r"at most|maximum|up to)\b", re.I)

_NUMBER_WORDS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8,
                 'nine': 9, 'ten': 10}
_NUMBERING = re.compile(r"^\s*\d+\s*[.)]\s*")
_EXAMPLES = re.compile(r"\b(?:such as|e\.g\.?|for example|for instance|including)\b", re.I)
_YEARS_QUESTION = re.compile(
    r"\b(?:how many years|number of years|years of|total (?:work |professional )?experience|"
    r"what(?:'s| is) your (?:total |overall )?(?:work |professional |relevant )?experience)\b", re.I)
# The months box that follows a "total years" box: "Please select your total additional months of experience".
_MONTHS_QUESTION = re.compile(r"\b(?:additional|extra|remaining|odd)\s+months?\b", re.I)
_EDUCATION = re.compile(
    r"\b(?:degree|bachelor\w*|master\w*|ph\.?d|doctorate|diploma|graduat\w*|education)\b", re.I)
_TITLE = re.compile(
    r"(?:what(?:'s| is) )?(?:your |the )?(?:current |present |latest )?(?:job )?(?:title|designation|position|role)",
    re.I)
_COMPANY = re.compile(
    r"(?:what(?:'s| is) )?(?:your |the )?(?:current |present |latest )(?:company|employer|organi[sz]ation)", re.I)
_MANAGE = re.compile(r"\b(?:manag\w*|lead\w*|leadership|supervis\w*|mentor\w*)\b", re.I)
_YEAR_PHRASE = re.compile(r"\d+(?:\.\d+)?\s*\+?\s*(?:or more\s+)?(?:years?|yrs?)\b", re.I)
_UNVERIFIABLE = re.compile(r"\b\d+\s*\+|\b\d{2,}\b|\b\d+\s*(?:%|k\b|m\b|million|billion|lakh|crore)|\bteam of \d", re.I)
_TOKEN = re.compile(r"[a-z0-9+#]+(?:\.[a-z0-9+#]+)*|[,;]")
_NUMERIC = re.compile(r"\d+(?:\.\d+)?\+?")

# Words that carry no claim of their own and end a list of skills. Verbs such as "hired", "led", "owned" or
# "certified" are deliberately absent, so a question that depends on them is answered only if the resume uses them.
_STOP = frozenset('''
a an the but of in on at for to from by with within into onto over about as is are was were be been being am do does
did done doing have has had having will would shall should can could may might must you your yours we our us i me my
it its they their this that these those there here which who whom what when where how why if then than so such also
just only very really any all each every some many much more most other another either both etc use used using
utilize utilized utilizing leverage leveraged apply applied applying work worked working works handle handled
handling perform performed performing deliver delivered delivering develop developed developing development build
built building implement implemented implementing implementation design designed designing create created creating
integrate integrated integrating deploy deployed deploying deployment train trained know knew knowledge understand
understanding aware experience experienced exposure expertise proficiency proficient familiar familiarity skill
skills hands handson strong solid good extensive practical relevant related similar equivalent real actual
personally professionally year years yr yrs month months total overall least area areas field fields domain level
levels role roles position positions project projects solution solutions system systems application applications
app apps service services tool tools framework frameworks library libraries platform platforms technology
technologies product products environment environments production live customer customers client clients business
use case cases team teams company companies first second following completed complete current currently previous
previously plus based powered driven oriented focused enabled end time full part software information it one two
three four five six seven eight nine ten programming coding scripting programmer
please select choose enter provide mention specify professional additional extra remaining
'''.split())


def _clean(question: str) -> str:
    return _NUMBERING.sub('', question).strip()


def _prepare(question: str) -> str:
    text = re.sub(r"\([^)]*\)", ' ', question).split('?')[0]
    text = re.sub(r"\b(?:exclud|includ)\w*\s+intern\w*", ' ', text, flags=re.I)
    text = re.sub(r"\be\.g\.?", 'such as', text, flags=re.I).casefold().replace('’', "'")
    text = re.sub(r"\b(?:ai|ml)\s*/\s*(?:ml|ai)\b", 'machine learning', text)
    text = text.replace('/', ' and ').replace('&', ' and ')
    return re.sub(r"[-–—]", ' ', text)


def _chains(text: str) -> List[Tuple[List[str], bool]]:
    """Skills named in `text`, as chains of items. A chain needs all its items, or one if it is an 'or' list."""
    chains: List[Tuple[List[str], bool]] = []
    items: List[str] = []
    words: List[str] = []
    joined = {'and': False, 'or': False}

    def finish_item() -> None:
        if words:
            items.append(' '.join(words))
            words.clear()

    def finish_chain() -> None:
        finish_item()
        if items:
            chains.append((list(items), joined['or'] and not joined['and']))
        items.clear()
        joined['and'] = joined['or'] = False

    for token in _TOKEN.findall(re.sub(r"'s\b", '', text)):
        if token in (',', ';'):
            finish_item()
        elif token in ('and', 'or'):
            finish_item()
            joined[token] = True
        elif token in _STOP or _NUMERIC.fullmatch(token):
            finish_chain()
        else:
            words.append(token)
    finish_chain()
    return chains


def _count_needed(text: str) -> Optional[int]:
    match = re.search(r"\bat least (one|two|three|four|five|\d+)\b(?!\s*\+?\s*(?:years?|yrs?)\b)", text, re.I)
    if not match:
        return None
    word = match.group(1).lower()
    return _NUMBER_WORDS.get(word) or int(word)


def _threshold(text: str) -> Optional[float]:
    match = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:or more\s+)?(?:years?|yrs?)\b", text, re.I)
    if match:
        return float(match.group(1))
    word = re.search(r"\b(?:at least|minimum of|minimum)\s+(one|two|three|four|five|six|seven|eight|nine|ten)"
                     r"\s+years?\b", text, re.I)
    return float(_NUMBER_WORDS[word.group(1).lower()]) if word else None


def _unverifiable(text: str) -> bool:
    return bool(_UNVERIFIABLE.search(_YEAR_PHRASE.sub(' ', text)))


def _verdict(profile: ResumeProfile, text: str) -> Optional[bool]:
    """True when every skill the question names is shown, False when one is not, None when it names none."""
    parts = _EXAMPLES.split(text, maxsplit=1)
    head, examples = parts[0], (parts[1] if len(parts) > 1 else '')
    chains = _chains(head)
    example_items = [item for items, _any in _chains(examples) for item in items]
    if not chains and not example_items:
        return None
    for items, any_one in chains:
        shown = [profile.mentions(item) for item in items]
        if not (any(shown) if any_one else all(shown)):
            return False
    if example_items:
        return sum(profile.mentions(item) for item in example_items) >= (_count_needed(head) or 1)
    return True


def _education_claim(profile: ResumeProfile, question: str) -> bool:
    level = next((name for name, pattern in LEVELS.items() if pattern.search(question)), None)
    if level is None or not profile.has_degree(level):
        return False
    field = re.search(r"\b(?:in|of)\s+([a-z][a-z &/]+?)(?:\s+(?:or|and|from|at)\b|[?,.]|$)",
                      re.sub(r"\([^)]*\)", '', question), re.I)
    if field and not _EDUCATION.search(field.group(1)):
        words = [word for word in fold(field.group(1)).split() if word not in _STOP]
        return all(profile.education_mentions(word) for word in words)
    return True


def _effective_years(profile: ResumeProfile, text: str, today: date) -> Optional[float]:
    """Total years, capped by how long the technologies named in the question have existed."""
    total = profile.total_years
    if total is None:
        return None
    now = today.year + (today.timetuple().tm_yday - 1) / 365
    items = [item for chain, _any in _chains(_prepare(text)) for item in chain]
    limit = min((now - since for key, since in AVAILABLE_SINCE.items() for item in items
                 if re.search(rf"(?<![\w+#]){re.escape(key)}(?![\w+#])", item)), default=inf)
    return min(total, limit)


def _years_claim(profile: ResumeProfile, question: str, today: date) -> Optional[int]:
    years = _effective_years(profile, question, today)
    if years is None or _MANAGE.search(question) or _verdict(profile, _prepare(question)) is False:
        return None
    if re.search(r"exclud\w*\s+intern", question, re.I) and any('intern' in role.title.casefold() for role in profile.roles):
        return None
    claim = whole_years(years)
    return claim or None


def _extra_months(profile: ResumeProfile, question: str) -> Optional[int]:
    """Months beyond the whole years given to the matching "total years" box. Only for questions naming no skill."""
    total = profile.total_years
    if total is None or _MANAGE.search(question) or _verdict(profile, _prepare(question)) is not None:
        return None
    return max(0, round(total * 12) - 12 * whole_years(total))


def _years_option(options: List[str], years: int) -> Optional[str]:
    best, span = None, inf
    for option in options:
        text = option.casefold()
        numbers = [float(number) for number in re.findall(r"\d+(?:\.\d+)?", text)]
        if not numbers:
            continue
        if re.search(r"\+|or more|and above|at least", text):
            low, high = numbers[0], inf
        elif re.search(r"more than|over|above|greater than", text):
            low, high = numbers[0] + 0.01, inf
        elif re.search(r"less than|under|below|fewer than", text):
            low, high = 0.0, numbers[0] - 0.01
        elif len(numbers) > 1:
            low, high = numbers[0], numbers[1]
        else:
            low = high = numbers[0]
        if low <= years <= high and (best is None or high - low < span):
            best, span = option, high - low
    return best


def _highest_degree_option(profile: ResumeProfile, options: List[str]) -> Optional[str]:
    for level in ('doctorate', 'master', 'bachelor', 'diploma'):
        if level in profile.degrees:
            return next((option for option in options if LEVELS[level].search(option)), None)
    return None


def answer(profile: ResumeProfile, question: str, options: List[str], kind: str,
           today: Optional[date] = None) -> Optional[str]:
    """Text to type or option to pick for `question`, or None when the resume does not settle it.

    `kind` is 'text' for typed answers and 'choice' for radio buttons and drop-downs.
    """
    today = today or date.today()
    text = _clean(question)
    if not text or NEVER.search(text) or _unverifiable(text):
        return None
    if _MONTHS_QUESTION.search(text):
        months = _extra_months(profile, text)
        if months is None:
            return None
        return str(months) if kind == 'text' else _years_option(options, months)
    if kind == 'text':
        stripped = text.rstrip('?. ').strip()
        if _TITLE.fullmatch(stripped):
            return profile.current_title or None
        if _COMPANY.fullmatch(stripped):
            return profile.current_company or None
        if _YEARS_QUESTION.search(text):
            years = _years_claim(profile, text, today)
            return None if years is None else str(years)
        return None

    names = {fold(option) for option in options}
    if {'yes', 'no'} <= names:
        if _EDUCATION.search(text):
            return 'Yes' if _education_claim(profile, text) else None
        threshold = _threshold(text)
        if threshold is not None:
            effective = _effective_years(profile, text, today)
            if _MANAGE.search(text) or effective is None or effective + 1e-9 < threshold:
                return None
        verdict = _verdict(profile, _prepare(text))
        return 'Yes' if verdict or (verdict is None and threshold is not None) else None
    if _EDUCATION.search(text):
        return _highest_degree_option(profile, options)
    if _YEARS_QUESTION.search(text):
        years = _years_claim(profile, text, today)
        return None if years is None else _years_option(options, years)
    return None
