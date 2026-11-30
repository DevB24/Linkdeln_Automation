"""Answers for questions that never change from job to job, from values the user gave once."""

import re
from math import inf
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .resume import fold

# Which saved fact a topic needs.
FACT_FOR_TOPIC = {
    'current_ctc': 'current_ctc_lpa', 'expected_ctc': 'expected_ctc_lpa', 'notice': 'notice_period_days',
    'relocate': 'relocate', 'city': 'city',
}
FACT_KEYS = ('current_ctc_lpa', 'expected_ctc_lpa', 'notice_period_days', 'relocate', 'city', 'pay_unit')
PROMPTS = {
    'current_ctc_lpa': 'Your current CTC in lakhs per annum (LPA), for example 12',
    'expected_ctc_lpa': 'Your expected CTC in lakhs per annum (LPA), for example 16',
    'notice_period_days': 'Your notice period in days (0 if you can join immediately), for example 30',
    'relocate': 'Are you willing to relocate for a job? (yes or no)',
    'city': 'The city you live in now, as LinkedIn should show it, for example Vadodara',
}

_PAY = re.compile(r"\b(?:ctc|salary|salaries|compensation|package|remuneration|lpa)\b")
_EXPECT = re.compile(r"\b(?:expect\w*|desired|asking|ectc)\b")
_CURRENT = re.compile(r"\b(?:current|present|latest|existing|drawn)\b")
_NOTICE = re.compile(r"\bnotice\b|\bhow (?:soon|many days)\b.*\bjoin\w*\b|\bjoin\w*\b.*\bhow many days\b")
_IMMEDIATE = re.compile(r"\bimmediate(?:ly)?\b|\bwithin \d+ days?\b.*\bjoin|\bjoin\w*\b.*\bwithin \d+ days?\b")
_ONSITE = re.compile(
    r"\bonsite\b|\bon site\b|\bwfo\b|\bwork from office\b|\bfrom (?:the |our |this )?(?:[a-z]+ )?office\b|"
    r"\bin (?:the |our )?office\b|\bcommut\w*\b|\boffice based\b")
_HYBRID = re.compile(r"\bhybrid\b")
_REMOTE = re.compile(r"\bremote\w*\b|\bwork from home\b|\bwfh\b")
_RELOCATE = re.compile(r"\brelocat\w*\b")
_PLACE = re.compile(r"(?:what(?: is| s)? )?(?:your )?(?:current |present )?(?:location|city|town)(?: city)?|"
                    r"where are you (?:currently )?(?:based|located)|city of residence")
_NOT_A_PLACE_QUESTION = re.compile(r"\b(?:shift|night|weekend|travel)\b")
# Wordings that flip what "yes" means, so a willingness fact must not answer them.
_REVERSED = re.compile(
    r"\b(?:not|never|no|unwilling|unable|cannot|mind|object\w*|reluctan\w*|hesitat\w*|problem|issue|concern\w*|"
    r"opposed|averse)\b")
_LPA = re.compile(r"\blpa\b|\blakhs?\b|\blacs?\b")
_RUPEES = re.compile(r"\binr\b|₹|\brupees?\b|\brs\b")
_OTHER_PAY_UNIT = re.compile(r"monthly|per month|/\s*month|\busd\b|\$|\beur\b|\baed\b|\bgbp\b|£|€")


class Facts:
    """Values the user gave once. `data` is shared with the preferences file, so learning one saves it."""

    def __init__(self, data: Optional[Dict[str, Any]] = None, work_types: Sequence[str] = ()):
        self.data: Dict[str, Any] = data if data is not None else {}
        self.work_types = tuple(work_types)

    def get(self, key: str) -> Any:
        return self.data.get(key)


def topics_in(question: str) -> List[str]:
    """What a question is about, when it is about something that never changes between jobs."""
    text = fold(re.sub(r"^\s*\d+\s*[.)]\s*", '', question))
    if _PAY.search(text):
        if _EXPECT.search(text):
            return ['expected_ctc']
        return ['current_ctc'] if _CURRENT.search(text) else []
    if re.search(r"\bserving\b", text):  # asks about a status, not a number of days
        return []
    found: List[str] = []
    if _NOTICE.search(text):
        found.append('notice')
    if _IMMEDIATE.search(text):
        found.append('immediate')
    if not _NOT_A_PLACE_QUESTION.search(text):
        if _ONSITE.search(text):
            found.append('onsite')
        if _HYBRID.search(text):
            found.append('hybrid')
        if _REMOTE.search(text):
            found.append('remote')
    if _RELOCATE.search(text):
        found.append('relocate')
    if not found and _PLACE.fullmatch(text):
        found.append('city')
    return found


def states_unit(question: str) -> bool:
    text = question.casefold()
    return bool(_LPA.search(text) or _RUPEES.search(text))


def typed_number(text: str) -> Optional[float]:
    match = re.fullmatch(r"(\d[\d,]*(?:\.\d+)?)\s*(?:lpa|l|lakhs?|lacs?)?", text.strip().casefold())
    return float(match.group(1).replace(',', '')) if match else None


def parse_fact(key: str, text: str) -> Any:
    """Turn what the user typed into the stored value. Raises ValueError when it does not fit."""
    text = str(text).strip()
    if key in ('current_ctc_lpa', 'expected_ctc_lpa'):
        amount = typed_number(text)
        if amount is None:
            raise ValueError('Type the amount in lakhs per annum, for example 12 or 8.5.')
        amount = amount / 100000 if amount >= 1000 else amount
        if not 0 < amount <= 500:
            raise ValueError('That amount does not look like lakhs per annum.')
        return round(amount, 2)
    if key == 'notice_period_days':
        if text.casefold() in ('immediate', 'immediately', 'no notice', 'nil', 'none'):
            return 0
        match = re.fullmatch(r"(\d+)\s*(?:days?)?", text.casefold())
        if not match or int(match.group(1)) > 365:
            raise ValueError('Type the number of days, for example 30.')
        return int(match.group(1))
    if key == 'relocate':
        if text.casefold() in ('y', 'yes', 'true'):
            return True
        if text.casefold() in ('n', 'no', 'false'):
            return False
        raise ValueError('Type yes or no.')
    if key == 'city':
        if not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,60}", text):
            raise ValueError('Type just the city name.')
        return text
    if key == 'pay_unit':
        if text.casefold() not in ('lpa', 'inr'):
            raise ValueError('pay_unit must be "lpa" or "inr".')
        return text.casefold()
    raise ValueError(f'Unknown fact: {key}')


def validate_facts(data: Any) -> None:
    if not isinstance(data, dict) or set(data) - set(FACT_KEYS):
        raise ValueError(f'facts may only contain: {", ".join(FACT_KEYS)}.')
    for key, value in data.items():
        try:
            parse_fact(key, 'yes' if value is True else 'no' if value is False else str(value))
        except ValueError as error:
            raise ValueError(f'facts.{key}: {error}') from None


def notice_in_days(question: str, reply: str) -> str:
    """A reply to a notice-period question as days, when the question counts months or weeks."""
    asked = question.casefold()
    text = reply.strip()
    if text.isdigit() and not re.search(r"\bdays?\b", asked):
        if re.search(r"\bmonths?\b", asked):
            return str(int(text) * 30)
        if re.search(r"\bweeks?\b", asked):
            return str(int(text) * 7)
    return text


def derive_facts(answers: Dict[str, str]) -> Dict[str, Any]:
    """Facts the user already gave as plain answers to pay and notice questions (rupees become lakhs)."""
    found: Dict[str, Any] = {}
    units = set()
    for question, reply in answers.items():
        topics = topics_in(question)
        if len(topics) != 1 or topics[0] not in ('current_ctc', 'expected_ctc', 'notice'):
            continue
        key = FACT_FOR_TOPIC[topics[0]]
        text = notice_in_days(question, reply) if key == 'notice_period_days' else reply.strip()
        try:
            found[key] = parse_fact(key, text)
        except ValueError:
            continue
        typed = typed_number(text)
        if key.endswith('_lpa') and typed is not None and not states_unit(question):
            units.add('lpa' if typed < 1000 else 'inr')
    if len(units) == 1:
        found['pay_unit'] = units.pop()
    return found


def plausible(question: str, answer: str) -> bool:
    """False for a saved answer in the wrong unit: rupees typed into a lakhs field, lakhs into a rupees field,
    or a number of days into a field counting months or weeks."""
    topics = topics_in(question)
    text = question.casefold()
    typed = typed_number(answer)
    if 'notice' in topics and typed is not None and not re.search(r"\bdays?\b", text):
        if re.search(r"\bmonths?\b", text):
            return typed <= 12
        if re.search(r"\bweeks?\b", text):
            return typed <= 26
    if not topics or topics[0] not in ('current_ctc', 'expected_ctc'):
        return True
    if _LPA.search(text):
        return typed is not None and typed < 1000
    if _RUPEES.search(text) and not _OTHER_PAY_UNIT.search(text):
        return typed is not None and typed >= 1000
    return True


def _fmt(value: float) -> str:
    return f'{value:g}'


def _verdict(facts: Facts, topic: str, question: str) -> Optional[bool]:
    work = set(facts.work_types)
    if topic == 'onsite':
        return True if 'onsite' in work else None
    if topic == 'hybrid':
        return True if work & {'hybrid', 'onsite'} else None
    if topic == 'remote':
        return True if 'remote' in work else None
    if topic == 'relocate':
        return facts.get('relocate')
    if topic == 'immediate':
        days = facts.get('notice_period_days')
        if days is None:
            return None
        limits = [int(number) for number in re.findall(r"\bwithin (\d+) days?\b", question.casefold())]
        return True if days <= (max(limits) if limits else 0) else None
    return None


def _pay_text(lpa: float, question: str, unit: Optional[str]) -> Optional[str]:
    text = question.casefold()
    if _OTHER_PAY_UNIT.search(text):
        return None
    if _LPA.search(text):
        unit = 'lpa'
    elif _RUPEES.search(text):
        unit = 'inr'
    if unit == 'lpa':
        return _fmt(lpa)
    if unit == 'inr':
        return str(int(round(lpa * 100000)))
    return None


def _notice_text(days: int, question: str) -> Optional[str]:
    text = question.casefold()
    names_days = re.search(r"\bdays?\b", text)
    if re.search(r"\bmonths?\b", text) and not names_days:
        return _fmt(days / 30) if days % 30 == 0 else None
    if re.search(r"\bweeks?\b", text) and not names_days:
        return _fmt(days / 7) if days % 7 == 0 else None
    return str(days)


def _span(option: str, in_days: bool) -> Optional[Tuple[float, float]]:
    text = option.casefold()
    if in_days and re.search(r"\bimmediate(?:ly)?\b|\bno notice\b|\bnow\b", text):
        return 0.0, 0.0
    if re.search(r"\d[\d,]{4,}", text):  # amounts written out in rupees: not comparable with lakhs
        return None
    numbers = [float(number) for number in re.findall(r"\d+(?:\.\d+)?", text)]
    if not numbers:
        return None
    scale = (30 if re.search(r"\bmonths?\b", text) else 7 if re.search(r"\bweeks?\b", text) else 1) if in_days else 1
    low = numbers[0] * scale
    high = numbers[1] * scale if len(numbers) > 1 else low
    if re.search(r"more than|over|above|greater than|beyond", text):
        return low + 0.01, inf
    if re.search(r"\+|or more|and above|at least", text):
        return low, inf
    if re.search(r"less than|under|below|fewer than", text):
        return 0.0, low - 0.01
    if re.search(r"up to|upto|within|maximum|max\b", text):
        return 0.0, low
    return low, high


def _choice(options: List[str], value: float, in_days: bool) -> Optional[str]:
    best: Optional[str] = None
    narrowest = inf
    for option in options:
        span = _span(option, in_days)
        if span and span[0] <= value <= span[1] and (best is None or span[1] - span[0] < narrowest):
            best, narrowest = option, span[1] - span[0]
    return best


def fact_answer(facts: Facts, question: str, options: List[str]) -> Optional[str]:
    """Answer from the user's saved facts, or None when the question is about something else."""
    topics = topics_in(question)
    if not topics:
        return None
    if {'yes', 'no'} <= {fold(option) for option in options}:
        if _REVERSED.search(fold(question)):
            return None
        verdicts = [_verdict(facts, topic, question) for topic in topics]
        if all(verdict is True for verdict in verdicts):
            return 'Yes'
        return 'No' if topics == ['relocate'] and verdicts == [False] else None
    if len(topics) != 1:
        return None
    topic = topics[0]
    if topic in ('current_ctc', 'expected_ctc'):
        lpa = facts.get(FACT_FOR_TOPIC[topic])
        if lpa is None:
            return None
        return _choice(options, lpa, False) if options else _pay_text(lpa, question, facts.get('pay_unit'))
    if topic == 'notice':
        days = facts.get('notice_period_days')
        if days is None:
            return None
        return _choice(options, days, True) if options else _notice_text(days, question)
    if topic == 'city' and not options:
        return facts.get('city') or None
    return None
