"""LinkedIn Easy Apply automation. Fills only what it can verify and never invents answers."""

import asyncio
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError, Locator, Page, TimeoutError as PlaywrightTimeoutError

from .core.exceptions import AuthenticationError
from .facts import Facts, fact_answer, plausible
from .resume import ResumeProfile
from . import answers as resume_answers

APPLIED = 'Applied'
ALREADY_APPLIED = 'Already applied'
UNCERTAIN = 'Submission uncertain'
NEEDS_REVIEW = 'Needs review'
SKIPPED = 'Skipped'
READY = 'Ready to submit'
FINAL_STATUSES = (APPLIED, UNCERTAIN, ALREADY_APPLIED)

PACE = (0.6, 1.4)  # seconds paused between form steps
MAX_STEPS = 12
BUTTON_TIMEOUT_MS = 10000
SETTLE_MS = 1200  # LinkedIn redraws the resume list a moment after it reports a finished upload
UPLOAD_POLLS = 40  # checks, 0.4 s apart, for an upload to finish

EASY_APPLY = re.compile(r'^Easy Apply', re.I)
STEP_BUTTONS = re.compile(r'^(Next|Review|Submit application)$', re.I)
ADVANCE = re.compile(r'^(Next|Review)$', re.I)
SUBMIT = re.compile(r'^Submit application$', re.I)
UPLOAD = re.compile(r'^Upload resume', re.I)
UPLOAD_URL = '/ambry/'  # LinkedIn's media service: an uploaded resume is POSTed to it
UPLOADED = re.compile(r'uploaded successfully', re.I)  # the notice LinkedIn shows when it has the file
DISMISS = re.compile(r'^Dismiss$', re.I)
DISCARD = re.compile(r'^Discard', re.I)
CONTINUE = re.compile(r'^Continue applying$', re.I)
DONE = re.compile(r'^(Done|Dismiss)$', re.I)
SENT = re.compile(r'application (was )?sent|successfully (submitted|sent)|application submitted', re.I)
APPLIED_BANNER = re.compile(r'^(Applied (\d+\s*[a-z]+ ago|today|yesterday|just now)|You applied)\b', re.I)
CLOSED = re.compile(r'no longer accepting applications', re.I)
RESUME_FILE = re.compile(r'\.(pdf|docx?)\b', re.I)
PROGRESS = re.compile(r'\b\d+\s*/\s*\d+\s*pages\b', re.I)
FOLLOW = re.compile(r'follow\b', re.I)
PROFILE_EDITOR = re.compile(r'\bEdit (?:experience|education|skills?|certifications?|licenses?)', re.I)
IGNORED_TYPES = {'submit', 'button', 'reset', 'image', 'file', 'hidden'}

_YES = {'yes', 'y', 'true'}
_NO = {'no', 'n', 'false'}

Reserve = Callable[[], bool]


@dataclass
class Question:
    """A required form question nothing could answer, with the choices the form offered (none for typed boxes)."""
    label: str
    options: List[str] = field(default_factory=list)


@dataclass
class Applicant:
    phone: str = ''
    email: str = ''
    resume: str = ''
    answers: Dict[str, str] = field(default_factory=dict)
    profile: Optional[ResumeProfile] = None
    facts: Optional[Facts] = None
    claims: List[str] = field(default_factory=list)  # answers taken from the resume during the current job
    missing: List[Question] = field(default_factory=list)  # questions left for you during the current job


@dataclass
class ApplyResult:
    status: str
    detail: str = ''
    unanswered: List[str] = field(default_factory=list)
    claims: List[str] = field(default_factory=list)
    questions: List[Question] = field(default_factory=list)  # the unanswered questions you can answer later


def _normalize(text: str) -> str:
    return ' '.join(text.casefold().replace('*', ' ').split())


def _question_key(text: str) -> str:
    """A question without punctuation noise, so "Data Science.?" and "Data Science?" are the same question.

    "+" and "#" stay, because "3+ years" and "3 years" (or "C" and "C#") are different questions.
    """
    return ' '.join(re.sub(r'[^\w+#]+', ' ', text.casefold()).split())


def match_answer(question: str, answers: Dict[str, str]) -> Optional[str]:
    """Saved answer whose key equals, or is contained as whole words in, the question (longest key wins)."""
    asked = _question_key(question)
    rules = sorted(
        ((_question_key(key), value) for key, value in answers.items() if _question_key(key)),
        key=lambda rule: len(rule[0]), reverse=True,
    )
    for key, value in rules:
        if key == asked:
            return value
    for key, value in rules:
        if f' {key} ' in f' {asked} ':
            return value
    return None


def choose_option(answer: str, options: List[str]) -> Optional[int]:
    """Index of the option the answer names, or None when none fits."""
    wanted = _normalize(answer)
    if not wanted:
        return None
    folded = [_normalize(option) for option in options]
    if wanted in folded:
        return folded.index(wanted)
    canonical = 'yes' if wanted in _YES else 'no' if wanted in _NO else ''
    if canonical:
        return folded.index(canonical) if canonical in folded else None
    for index, option in enumerate(folded):
        if len(option) >= 3 and (wanted in option or option in wanted):
            return index
    return None


def is_placeholder(text: str, value: str = 'x') -> bool:
    """True for the empty 'Select an option' entry of a drop-down."""
    return not value.strip() or not text.strip() or bool(re.match(r'\s*(please\s+)?(select|choose)\b', text, re.I))


def national_phone(phone: str, country_option: str = '') -> str:
    """Digits for the phone box; LinkedIn keeps the country code in its own drop-down."""
    digits = re.sub(r'\D', '', phone)
    code = re.search(r'\(\+(\d+)\)', country_option or '')
    if code and phone.strip().startswith(('+', '00')) and digits.lstrip('0').startswith(code.group(1)):
        digits = digits.lstrip('0')[len(code.group(1)):]
    return digits


async def check_access(page: Page) -> None:
    """Stop on a login or security page. Page text is not scanned: job posts mention 'rate limit'."""
    path = urlparse(page.url).path.lower()
    if path.startswith(('/checkpoint', '/authwall', '/uas/', '/login')):
        raise AuthenticationError('LinkedIn asked for a login or security check. Complete it manually, then run again.')
    if await page.locator('iframe[src*="captcha" i], iframe[title*="captcha" i], #captcha-internal').count():
        raise AuthenticationError('A CAPTCHA appeared. Complete it manually, then run again.')


_SNAPSHOT_JS = r'''(container, editorPattern) => {
  const clean = value => (value || '').replace(/\s+/g, ' ').trim();
  const textOf = el => clean(el && el.innerText);
  const root = container.getRootNode();
  const visible = el => el.getClientRects().length > 0;
  const all = Array.from(container.querySelectorAll('input, select, textarea'));

  // Profile editors ("Edit experience ... Save"): find the fields that belong to them, so they can be left alone.
  const heading = new RegExp(editorPattern, 'i');
  const editorFields = new Set();
  let editorPage = false;
  Array.from(container.querySelectorAll('*')).forEach(el => {
    if (!visible(el) || !heading.test(textOf(el))) return;
    if (Array.from(el.children).some(child => heading.test(textOf(child)))) return;
    editorPage = true;
    for (let node = el; node && node !== container; node = node.parentElement) {
      const inside = Array.from(node.querySelectorAll('input, select, textarea'));
      if (inside.length) { inside.forEach(field => editorFields.add(field)); break; }
    }
  });
  // Heading outside every field group: cannot tell which fields are the editor's, so leave all of them alone.
  const wholePage = editorPage && editorFields.size === 0;

  const groupOf = el => el.name || ('solo-' + all.indexOf(el));
  const radios = {};
  all.forEach(el => { if (el.type === 'radio') (radios[groupOf(el)] = radios[groupOf(el)] || []).push(el); });

  const labelOf = el => {
    const parts = [];
    if (el.labels && el.labels.length) parts.push(Array.from(el.labels).map(textOf).join(' '));
    const by = el.getAttribute('aria-labelledby');
    if (by && root.getElementById) parts.push(by.split(' ').map(id => textOf(root.getElementById(id))).join(' '));
    const aria = el.getAttribute('aria-label');
    if (aria) parts.push(aria);
    let label = clean(parts.join(' '));
    for (let node = el, depth = 0; !label && node && node !== container && depth < 4;
         node = node.parentElement, depth += 1) {
      for (let prev = node.previousElementSibling; prev && !label; prev = prev.previousElementSibling) {
        const text = textOf(prev);
        if (text && text.length <= 100) label = text;
        else if (text) break;
      }
    }
    return label;
  };

  const optionOf = el => {
    const own = clean(Array.from(el.labels || []).map(textOf).join(' '));
    if (own) return own;
    const group = radios[groupOf(el)] || [el];
    let best = '';
    for (let node = el.parentElement, depth = 0; node && node !== container && depth < 4;
         node = node.parentElement, depth += 1) {
      if (group.filter(r => node.contains(r)).length !== 1) break;
      const text = textOf(node);
      if (text && text.length <= 120) best = text;
    }
    if (best) return best;
    const fieldset = el.closest('fieldset');
    if (fieldset) {
      const lines = (fieldset.innerText || '').split('\n').map(clean).filter(Boolean);
      const words = clean(fieldset.innerText).split(' ');
      const index = group.indexOf(el);
      if (lines.length === group.length) return lines[index];
      if (words.length === group.length) return words[index];
    }
    return '';
  };

  const groupRequired = el => {
    const fieldset = el.closest('fieldset');
    if (!fieldset) return false;
    const count = node => node.querySelectorAll('input, select, textarea').length;
    let wrapper = fieldset;
    for (let node = fieldset.parentElement; node && node !== container; node = node.parentElement) {
      if (count(node) !== count(fieldset)) break;
      wrapper = node;
    }
    const text = textOf(wrapper);
    return text.length <= 400 && text.includes('*');
  };

  const controls = [];
  all.forEach(el => {
    if (el.type === 'hidden' || el.type === 'file' || !visible(el)) return;
    const raw = labelOf(el);
    const isSelect = el.tagName === 'SELECT';
    el.setAttribute('data-ea', String(controls.length));
    controls.push({
      i: controls.length, type: el.type, tag: el.tagName.toLowerCase(),
      label: raw.replace(/\s*\*\s*$/, ''),
      required: !!(el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(raw)
                   || (el.type === 'radio' && groupRequired(el))),
      option: el.type === 'radio' ? optionOf(el) : '',
      group: groupOf(el), value: el.value || '', checked: !!el.checked,
      disabled: !!el.disabled, readOnly: !!el.readOnly, autocomplete: el.getAttribute('aria-autocomplete') || '',
      editor: wholePage || editorFields.has(el),
      options: isSelect ? Array.from(el.options).map(o => clean(o.text)) : [],
      selected: isSelect ? el.selectedIndex : -1,
    });
  });
  const errors = Array.from(container.querySelectorAll('*'))
    .filter(el => !el.children.length && visible(el))
    .map(textOf)
    .filter(text => text.length <= 160 && /\b(required|invalid|must be|please (enter|select|choose|make)|enter a)\b/i.test(text));
  return {text: textOf(container), controls, editor: editorPage, errors: Array.from(new Set(errors)).slice(0, 6)};
}'''


def _progress(text: str) -> str:
    match = PROGRESS.search(text)
    return match.group(0) if match else ''


async def _snapshot(container: Locator) -> dict:
    snap = await container.evaluate(_SNAPSHOT_JS, PROFILE_EDITOR.pattern)
    snap['progress'] = _progress(snap['text'])
    return snap


async def _pause(page: Page, scale: float = 1.0) -> None:
    low, high = PACE
    if high:
        await page.wait_for_timeout(int(random.uniform(low, high) * 1000 * scale))


_STATE_JS = '''(container, args) => {
  const [type, position] = args;
  const items = Array.from(container.querySelectorAll('input[type=' + type + ']'))
    .filter(el => el.getClientRects().length > 0);
  return position < items.length ? items[position].checked : null;
}'''


async def _read_state(container: Locator, kind: str, position: int) -> Optional[bool]:
    try:
        return await container.evaluate(_STATE_JS, [kind, position])
    except PlaywrightError:
        return None


async def _set_checked(locator: Locator, wanted: bool, container: Locator, kind: str, position: int) -> bool:
    """LinkedIn's radios and boxes are zero-size, so a script click works and Playwright's check() does not.

    The page then replaces the control, so the tag we put on it is gone: verify by position, not by tag.
    """
    if await _read_state(container, kind, position) == wanted:
        return True
    for use_script in (True, False):
        try:
            if use_script:
                await locator.evaluate('element => element.click()', timeout=3000)
            else:
                await locator.set_checked(wanted, force=True, timeout=2500)
        except PlaywrightError:
            continue
        for _ in range(8):
            if await _read_state(container, kind, position) == wanted:
                return True
            await asyncio.sleep(0.25)
    return False


async def _fill_typeahead(container: Locator, locator: Locator, text: str) -> bool:
    await locator.click(timeout=5000)
    await locator.fill(text, timeout=5000)
    suggestions = container.locator('[role="option"]:visible')
    try:
        await suggestions.first.wait_for(state='visible', timeout=6000)
    except PlaywrightTimeoutError:
        return False
    wanted = _normalize(text)
    names = [_normalize(name) for name in await suggestions.all_inner_texts()]
    index = next((i for i, name in enumerate(names) if name.startswith(wanted)), None)
    if index is None:
        index = next((i for i, name in enumerate(names) if wanted in name), None)
    if index is None:
        return False
    await suggestions.nth(index).click(timeout=5000)
    return bool(await locator.input_value())


def _country_option(snap: dict) -> str:
    for control in snap['controls']:
        if control['tag'] == 'select' and 0 <= control['selected'] < len(control['options']):
            current = control['options'][control['selected']]
            if re.search(r'\(\+\d+\)', current):
                return current
    return ''


def _real_options(options: List[str]) -> List[str]:
    return [option for option in options if option and not is_placeholder(option)]


async def _resolve(label: str, required: bool, options: List[str], applicant: Applicant,
                   kind: str) -> Tuple[Optional[str], str]:
    """Saved answer, then facts and the resume (required questions only). None when the preferences hold no answer.

    A saved answer that cannot fit this form ("30" for a Yes/No question) is ignored, not trusted.
    """
    saved = match_answer(label, applicant.answers)
    if saved is not None and fits(saved, options) and plausible(label, saved):
        return saved, 'saved'
    if not required:
        return None, ''
    if applicant.facts is not None:
        known = fact_answer(applicant.facts, label, options)
        if known is not None and fits(known, options):
            return known, 'facts'
    if applicant.profile is not None:
        found = resume_answers.answer(applicant.profile, label, options, kind)
        if found is not None and fits(found, options):
            return found, 'resume'
    return None, ''


def fits(answer: str, options: List[str]) -> bool:
    """True when the answer can be given to a control that offers `options` (typed boxes take anything)."""
    real = _real_options(options)
    return not real or choose_option(answer, options) is not None


def _unanswered(label: str, applicant: Applicant, options: List[str]) -> str:
    """Name an unanswered question, saying so when a saved answer was passed over because it cannot be used."""
    _note_missing(applicant, label, options)
    saved = match_answer(label, applicant.answers)
    if saved is None:
        return label
    shown = ', '.join(option for option in options if option)
    return f"{label} (saved answer '{saved}' was not used" + (f"; the options are: {shown})" if shown else ')')


def _note_missing(applicant: Applicant, label: str, options: List[str]) -> None:
    label = label.strip()
    if label and all(question.label != label for question in applicant.missing):
        applicant.missing.append(Question(label, _real_options(options)))


def _claim(applicant: Applicant, source: str, label: str, answer: str) -> None:
    if source in ('resume', 'facts'):
        applicant.claims.append(f'{label} = {answer}')


async def _fill_control(container: Locator, applicant: Applicant, snap: dict,
                        control: dict, done_groups: set) -> Tuple[int, List[str]]:
    """Fill one empty control. Returns (changes made, questions that still need an answer)."""
    kind, label, required = control['type'], control['label'], control['required']
    if control['disabled'] or control['readOnly'] or control['editor'] or kind in IGNORED_TYPES:
        return 0, []
    locator = container.locator(f'[data-ea="{control["i"]}"]')

    if kind == 'radio':
        if control['group'] in done_groups:
            return 0, []
        done_groups.add(control['group'])
        members = [c for c in snap['controls'] if c['type'] == 'radio' and c['group'] == control['group']]
        options = [c['option'] for c in members]
        if any(c['checked'] for c in members):
            return 0, []
        if any(RESUME_FILE.search(f"{c['option']} {c['label']}") for c in members):
            return 0, []
        answer, source = await _resolve(label, required, options, applicant, 'choice')
        if answer is None:
            return 0, ([_unanswered(label, applicant, options)] if required else [])
        index = choose_option(answer, options)
        if index is None:
            shown = ', '.join(option for option in options if option) or 'the options could not be read'
            return 0, [f"{label} (answer '{answer}' is not one of: {shown})"]
        chosen = container.locator(f'[data-ea="{members[index]["i"]}"]')
        position = [c['i'] for c in snap['controls'] if c['type'] == 'radio'].index(members[index]['i'])
        if await _set_checked(chosen, True, container, 'radio', position):
            _claim(applicant, source, label, options[index])
            return 1, []
        return 0, [f"{label} (could not select '{answer}')"]

    if kind == 'checkbox':
        position = [c['i'] for c in snap['controls'] if c['type'] == 'checkbox'].index(control['i'])
        if FOLLOW.match(label):
            unticked = control['checked'] and await _set_checked(locator, False, container, 'checkbox', position)
            return (1 if unticked else 0), []
        unmet = required and not control['checked']
        answer = match_answer(label, applicant.answers)
        if answer is None:
            if unmet:
                _note_missing(applicant, label, ['Yes', 'No'])
            return 0, ([label] if unmet else [])
        wanted = answer.strip().casefold() in _YES
        if wanted == control['checked']:
            return 0, []
        if await _set_checked(locator, wanted, container, 'checkbox', position):
            return 1, []
        return 0, [f"{label} (could not change)"]

    if control['tag'] == 'select':
        options, selected = control['options'], control['selected']
        current = options[selected] if 0 <= selected < len(options) else ''
        if not is_placeholder(current, control['value']):
            return 0, []
        real = _real_options(options)
        answer, source = await _resolve(label, required, real, applicant, 'choice')
        if answer is None:
            return 0, ([_unanswered(label, applicant, real)] if required else [])
        index = choose_option(answer, options)
        if index is None or is_placeholder(options[index]):
            return 0, [f"{label} (answer '{answer}' is not one of: {', '.join(real)})"]
        await locator.select_option(index=index, timeout=5000)
        _claim(applicant, source, label, options[index])
        return 1, []

    if control['value'].strip():
        return 0, []
    saved = match_answer(label, applicant.answers)
    answer, source = (saved, 'saved') if saved is not None and plausible(label, saved) else (None, '')
    if answer is None and kind == 'tel' and applicant.phone:
        answer, source = national_phone(applicant.phone, _country_option(snap)), 'contact'
    elif answer is None and kind == 'email' and applicant.email:
        answer, source = applicant.email, 'contact'
    elif answer is None:
        answer, source = await _resolve(label, required, [], applicant, 'text')
    if answer is None:
        return 0, ([_unanswered(label, applicant, []) or 'Unlabelled required field'] if required else [])
    if control['autocomplete'] == 'list':
        if not await _fill_typeahead(container, locator, answer):
            return 0, [f"{label} (no suggestion matched '{answer}')"]
    else:
        await locator.fill(answer, timeout=5000)
    _claim(applicant, source, label, answer)
    return 1, []


async def _fill_pass(container: Locator, applicant: Applicant, snap: dict) -> Tuple[int, List[str]]:
    changed = 0
    pending: List[str] = []
    done_groups: set = set()
    for control in snap['controls']:
        try:
            made, missing = await _fill_control(container, applicant, snap, control, done_groups)
        except PlaywrightError:
            made, missing = 0, [f"{control['label'] or control['type']} (could not be filled)"]
        changed += made
        pending.extend(missing)
    return changed, pending


def _resume_cards(snap: dict) -> List[dict]:
    return [c for c in snap['controls'] if c['type'] == 'radio' and RESUME_FILE.search(f"{c['option']} {c['label']}")]


def _selected_resume(snap: dict, filename: str) -> bool:
    """True when the ticked resume is the named file (any ticked resume when no file is configured)."""
    return any(card['checked'] and filename.casefold() in f"{card['option']} {card['label']}".casefold()
               for card in _resume_cards(snap))


async def _upload_resume(page: Page, container: Locator, upload: Locator, path: str) -> str:
    """Send the file through the Upload button and wait until LinkedIn has taken it. Returns a problem, or ''.

    Cards cannot show whether this upload worked: a tailored copy keeps your resume's file name, LinkedIn lists saved
    resumes by name and date, and a second upload on one day replaces the first card instead of adding another. So
    success is LinkedIn accepting the upload (or saying so), then the file's card being the ticked one.
    """
    filename = Path(path).name
    statuses: List[int] = []

    def watch(response) -> None:
        if response.request.method in ('POST', 'PUT') and UPLOAD_URL in response.url:
            statuses.append(response.status)

    said_before = bool(UPLOADED.search((await _snapshot(container))['text']))
    page.on('response', watch)
    try:
        try:
            async with page.expect_file_chooser(timeout=8000) as chooser:
                await upload.click(timeout=5000)
            await (await chooser.value).set_files(path)
        except PlaywrightError:
            return 'The resume upload could not be started.'
        for _ in range(UPLOAD_POLLS):
            await page.wait_for_timeout(400)
            accepted = any(200 <= status < 300 for status in statuses)
            if statuses and not accepted:
                return f'LinkedIn refused the resume upload (HTTP {statuses[0]}). It accepts PDF or DOCX under 2 MB.'
            snap = await _snapshot(container)
            taken = accepted or (not said_before and bool(UPLOADED.search(snap['text'])))
            if taken and await upload.is_visible() and _selected_resume(snap, filename):
                await page.wait_for_timeout(SETTLE_MS)
                if _selected_resume(await _snapshot(container), filename):
                    return ''
    finally:
        page.remove_listener('response', watch)
    return 'The resume upload did not finish (LinkedIn accepts PDF or DOCX under 2 MB).'


async def _ensure_resume(page: Page, container: Locator, applicant: Applicant) -> str:
    """Make the configured resume the selected one. Returns a problem, or ''.

    The file is uploaded for every application, never skipped because a resume of that name is already ticked:
    LinkedIn ticks the one used last, and the tailored copies and your own resume share a file name.
    """
    upload = container.get_by_role('button', name=UPLOAD)
    if not await upload.count() or not await upload.first.is_visible():
        return ''
    if not applicant.resume:
        if _selected_resume(await _snapshot(container), ''):
            return ''
        return 'A resume is required. Set "resume" in your preferences.'
    return await _upload_resume(page, container, upload.first, applicant.resume)


async def _wait_for_step(page: Page, container: Locator, before: dict) -> Tuple[str, List[str]]:
    new_errors: List[str] = []
    for tick in range(30):
        await page.wait_for_timeout(300)
        try:
            if not await container.is_visible():
                await page.wait_for_timeout(500)
                if not await container.is_visible():
                    return 'closed', []
            snap = await _snapshot(container)
            has_submit = await container.get_by_role('button', name=SUBMIT).count()
        except PlaywrightError:
            return 'closed', []
        new_errors = [error for error in snap['errors'] if error not in before['errors']]
        if snap['progress'] != before['progress'] or has_submit:
            return 'advanced', []
        if not before['progress'] and not new_errors and snap['text'] != before['text']:
            return 'advanced', []
        if new_errors and tick >= 3:
            return 'stuck', new_errors
    return 'stuck', new_errors


async def _submit(page: Page, submit: Locator, reserve: Reserve, dry_run: bool) -> ApplyResult:
    if not await submit.is_enabled():
        return ApplyResult(NEEDS_REVIEW, 'Submit application is disabled.')
    if dry_run:
        return ApplyResult(READY, 'Form complete; not submitted (dry run).')
    if not reserve():
        return ApplyResult(ALREADY_APPLIED)
    await _pause(page)
    try:
        await submit.click(timeout=10000)
        await page.get_by_text(SENT).first.wait_for(state='visible', timeout=15000)
    except PlaywrightError:
        if await page.get_by_text(APPLIED_BANNER).count():
            return ApplyResult(APPLIED)
        return ApplyResult(UNCERTAIN, 'No confirmation appeared. Check LinkedIn before retrying.')
    return ApplyResult(APPLIED)


async def _complete(page: Page, container: Locator, applicant: Applicant,
                    reserve: Reserve, dry_run: bool) -> ApplyResult:
    for _ in range(MAX_STEPS):
        await check_access(page)
        problem = await _ensure_resume(page, container, applicant)
        if problem:
            return ApplyResult(NEEDS_REVIEW, problem)
        # Work experience and education steps edit your LinkedIn profile: their own fields stay blank, which LinkedIn
        # accepts, while every other question on the page is still answered.
        editor = (await _snapshot(container))['editor']
        pending: List[str] = []
        for _pass in range(3):
            changed, pending = await _fill_pass(container, applicant, await _snapshot(container))
            if not changed:
                break
            await _pause(page, 0.4)
        if pending:
            return ApplyResult(NEEDS_REVIEW, 'Needs your answer: ' + ' | '.join(pending), pending)
        submit = container.get_by_role('button', name=SUBMIT)
        if await submit.count():
            return await _submit(page, submit.first, reserve, dry_run)
        advance = container.get_by_role('button', name=ADVANCE)
        if not await advance.count():
            return ApplyResult(NEEDS_REVIEW, 'This step has no Next or Submit button.')
        before = await _snapshot(container)
        await _pause(page)
        await advance.first.click(timeout=10000)
        outcome, errors = await _wait_for_step(page, container, before)
        if outcome == 'closed':
            return ApplyResult(NEEDS_REVIEW, 'The form closed unexpectedly.')
        if outcome == 'stuck':
            if editor:
                return ApplyResult(NEEDS_REVIEW, 'This job needs work experience or education on your LinkedIn '
                                                 'profile. Add it on LinkedIn first. Nothing was saved.')
            return ApplyResult(NEEDS_REVIEW, 'LinkedIn rejected a step: ' + ('; '.join(errors) or 'no reason shown.'))
    return ApplyResult(NEEDS_REVIEW, f'The form needed more than {MAX_STEPS} steps.')


async def _open_form(page: Page, button: Locator) -> Optional[Locator]:
    form = page.get_by_role('dialog').filter(has=page.get_by_role('button', name=STEP_BUTTONS))
    safety = page.get_by_role('button', name=CONTINUE)
    await _pause(page, 2.0)  # let the page finish loading, or the click does nothing
    for _attempt in range(2):
        await button.click(timeout=10000)
        try:
            await form.or_(safety).first.wait_for(state='visible', timeout=12000)
        except PlaywrightTimeoutError:
            continue
        if not await form.count() and await safety.count():
            await safety.first.click(timeout=5000)
        try:
            await form.first.wait_for(state='visible', timeout=12000)
        except PlaywrightTimeoutError:
            continue
        return form.first
    return None


async def _abandon(page: Page, container: Locator) -> None:
    """Close the form and discard the draft."""
    try:
        dismiss = container.get_by_role('button', name=DISMISS)
        if await dismiss.count():
            await dismiss.first.click(timeout=3000)
        else:
            await page.keyboard.press('Escape')
        await page.get_by_role('button', name=DISCARD).first.click(timeout=1500)
    except PlaywrightError:
        pass


async def _dismiss_confirmation(page: Page) -> None:
    try:
        await page.get_by_role('button', name=DONE).first.click(timeout=1500)
    except PlaywrightError:
        pass


async def apply(page: Page, applicant: Applicant, reserve: Reserve, dry_run: bool = False) -> ApplyResult:
    """Run Easy Apply on the open job page. `reserve` is called just before the final submit click.

    With `dry_run` the form is completed up to the Submit button, which is never clicked.
    """
    button = page.get_by_role('button', name=EASY_APPLY).first
    try:
        await button.wait_for(state='visible', timeout=BUTTON_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        if await page.get_by_text(APPLIED_BANNER).count():
            return ApplyResult(ALREADY_APPLIED)
        if await page.get_by_text(CLOSED).count():
            return ApplyResult(SKIPPED, 'No longer accepting applications.')
        return ApplyResult(SKIPPED, 'No Easy Apply button; this job applies on the company site.')
    container = await _open_form(page, button)
    if container is None:
        return ApplyResult(NEEDS_REVIEW, 'The Easy Apply form did not open.')
    applicant.claims.clear()
    applicant.missing.clear()
    try:
        result = await _complete(page, container, applicant, reserve, dry_run)
    except Exception:
        await _abandon(page, container)
        raise
    result.claims = list(applicant.claims)
    result.questions = list(applicant.missing) if result.unanswered else []
    if result.status == APPLIED:
        await _dismiss_confirmation(page)
    elif result.status in (NEEDS_REVIEW, ALREADY_APPLIED, READY):
        await _abandon(page, container)
    return result
