import pytest
from playwright.async_api import async_playwright

from linkedin_scraper import easy_apply
from linkedin_scraper.easy_apply import Applicant, apply, choose_option, is_placeholder, match_answer, national_phone

FORM = '''<!doctype html><html><body>
<button aria-label="Easy Apply to this job" onclick="openForm()">Easy Apply</button>
<div role="dialog" id="dlg" style="display:none">
  <button onclick="closeForm()">Dismiss</button>
  <div id="progress"></div><div id="step"></div><div id="errors"></div>
  <button id="next" onclick="go()">Next</button>
</div>
<div id="done" style="display:none">Your application was sent to Acme <button>Done</button></div>
<script>
let step = 0; const LAST = 3; window.submitted = null; window.seen = {};
const steps = [
 () => `<h3>Contact info</h3>
   <label for="first">First name*</label><input id="first" value="Asha" required>
   <label for="cc">Phone country code*</label><select id="cc"><option value="">Select an option</option><option value="in" selected>India (+91)</option><option value="us">United States (+1)</option></select>
   <label for="tel">Mobile phone number*</label><input id="tel" type="tel" required>
   <label for="em">Email address*</label><select id="em"><option value="">Select an option</option><option value="a" selected>asha@example.com</option></select>`,
 () => `<h3>Resume*</h3><button onclick="document.getElementById('file').click()">Upload resume</button>
   <input id="file" type="file" hidden onchange="addResume(this)"><div id="cards">${window.resume || ''}</div>`,
 () => `<h3>Additional Questions</h3>
   <fieldset><span>Do you have 3+ years of experience in Python?*</span>
     <div><input type="radio" name="g1" aria-label="Do you have 3+ years of experience in Python?"><span>Yes</span></div>
     <div><input type="radio" name="g1" aria-label="Do you have 3+ years of experience in Python?"><span>No</span></div></fieldset>
   <fieldset><span>Willing to relocate?</span>
     <div><input type="radio" name="g2" aria-label="Willing to relocate?"><span>Yes</span></div>
     <div><input type="radio" name="g2" aria-label="Willing to relocate?"><span>No</span></div></fieldset>
   <label for="notice">Notice period*</label><select id="notice" required><option value="">Select an option</option><option>Immediate</option><option>1 month</option></select>
   <label for="ctc">Current CTC in LPA*</label><input id="ctc" type="text" required>
   <span>Location (city)*</span><input id="city" aria-autocomplete="list" role="combobox" oninput="suggest(this)" required>
   <ul role="listbox" id="opts"></ul>`,
 () => `<h3>Review your application</h3>
   <label><input type="checkbox" id="follow" checked aria-label="Follow Acme to stay up to date with their page"> Follow Acme</label>`,
];
function render() {
  document.getElementById('progress').textContent = (step + 1) + '/4 pages';
  document.getElementById('step').innerHTML = steps[step]();
  const next = document.getElementById('next');
  next.textContent = step === LAST ? 'Submit application' : (step === LAST - 1 ? 'Review' : 'Next');
  document.getElementById('errors').textContent = '';
}
function openForm() { document.getElementById('dlg').style.display = 'block'; step = 0; render(); }
function closeForm() { document.getElementById('dlg').style.display = 'none'; }
function addResume(input) {
  window.resume = '<label><input type="radio" name="resume" checked aria-label="Select resume"><span>' + input.files[0].name + '</span></label>'
    + '<div role="status">Resume uploaded successfully</div>';
  document.getElementById('cards').innerHTML = window.resume;
}
function suggest(input) {
  const list = document.getElementById('opts');
  list.innerHTML = input.value ? '<li role="option" onclick="pick(this)">' + input.value + ', Gujarat, India</li>' : '';
}
function pick(item) { const box = document.getElementById('city'); box.value = item.textContent; document.getElementById('opts').innerHTML = ''; }
function fail(text) { document.getElementById('errors').textContent = text; }
function go() {
  if (step === LAST) {
    window.submitted = {follow: document.getElementById('follow').checked, tel: window.seen.tel, answers: window.seen};
    document.getElementById('dlg').style.display = 'none'; document.getElementById('done').style.display = 'block'; return;
  }
  const box = document.getElementById('step');
  if (step === 0) {
    const tel = document.getElementById('tel').value;
    if (!/^\\d{10}$/.test(tel)) return fail('Enter a valid phone number');
    window.seen.tel = tel;
  }
  if (step === 1 && !box.querySelector('input[type=radio]:checked')) return fail('A resume is required');
  if (step === 2) {
    for (const group of ['g1']) if (!box.querySelector('input[name=' + group + ']:checked')) return fail('Please make a selection');
    if (!document.getElementById('notice').value || !document.getElementById('ctc').value || !document.getElementById('city').value) return fail('This field is required');
    const checked = name => { const input = box.querySelector('input[name=' + name + ']:checked'); return input ? input.parentElement.textContent.trim() : null; };
    window.seen.python = checked('g1'); window.seen.relocate = checked('g2');
    window.seen.notice = document.getElementById('notice').value; window.seen.ctc = document.getElementById('ctc').value;
    window.seen.city = document.getElementById('city').value;
  }
  step += 1; render();
}
</script></body></html>'''

ANSWERS = {
    '3+ years of experience': 'Yes', 'notice period': 'immediate', 'current ctc': '12', 'location (city)': 'Vadodara',
}


@pytest.fixture(autouse=True)
def no_pacing(monkeypatch):
    monkeypatch.setattr(easy_apply, 'PACE', (0, 0))
    monkeypatch.setattr(easy_apply, 'BUTTON_TIMEOUT_MS', 1500)
    monkeypatch.setattr(easy_apply, 'SETTLE_MS', 150)


@pytest.fixture
async def page():
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(headless=True)
        except Exception as error:  # Chromium not installed
            pytest.skip(f'Chromium is not available: {error}')
        page = await browser.new_page()
        page.set_default_timeout(8000)
        await page.set_content(FORM)
        yield page
        await browser.close()


@pytest.fixture
def resume(tmp_path):
    path = tmp_path / 'Asha_Resume.pdf'
    path.write_bytes(b'%PDF-1.4 test')
    return str(path)


@pytest.mark.unit
def test_answer_matching_prefers_exact_then_longest_key():
    answers = {'experience': 'No', 'years of experience in python': '5', 'Notice Period': '30'}
    assert match_answer('How many years of experience in Python do you have?*', answers) == '5'
    assert match_answer('notice   period', answers) == '30'
    assert match_answer('Any experience?', answers) == 'No'
    assert match_answer('Expected salary', answers) is None
    assert match_answer('Anything', {'': 'x'}) is None


@pytest.mark.unit
def test_answer_matching_ignores_punctuation_but_not_plus_signs():
    saved = {'How many years of work experience do you have with Data Science.?': '5'}
    assert match_answer('How many years of work experience do you have with Data Science?', saved) == '5'
    assert match_answer('How many years of work experience do you have with Data Science', saved) == '5'
    assert match_answer('Do you have 3+ years of experience?', {'3 years of experience': 'No'}) is None
    assert match_answer('Do you know C#?', {'do you know c': 'Yes'}) is None
    assert match_answer('Do you know C?', {'do you know c#': 'Yes'}) is None


@pytest.mark.unit
def test_choose_option_maps_yes_no_and_text():
    assert choose_option('Yes', ['Yes', 'No']) == 0
    assert choose_option('n', ['Yes', 'No']) == 1
    assert choose_option('immediate', ['Select an option', 'Immediate', '1 month']) == 1
    assert choose_option('maybe', ['Yes', 'No']) is None
    assert choose_option('yes', ['', '']) is None
    assert choose_option('', ['Yes']) is None


@pytest.mark.unit
def test_placeholder_and_phone_helpers():
    assert is_placeholder('Select an option') and is_placeholder('Please select') and is_placeholder('', 'x')
    assert is_placeholder('India (+91)', '') and not is_placeholder('India (+91)', 'in')
    assert national_phone('+919876543210', 'India (+91)') == '9876543210'
    assert national_phone('+91 98765-43210', 'India (+91)') == '9876543210'
    assert national_phone('9876543210', 'India (+91)') == '9876543210'
    assert national_phone('+14155550123', 'United States (+1)') == '4155550123'
    assert national_phone('+919876543210') == '919876543210'


@pytest.mark.unit
async def test_dry_run_completes_every_step_but_never_submits(page, resume):
    applicant = Applicant(phone='+919876543210', resume=resume, answers=dict(ANSWERS))
    result = await apply(page, applicant, lambda: pytest.fail('reserve must not run in a dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.submitted') is None
    assert await page.evaluate('window.seen.tel') == '9876543210'


@pytest.mark.unit
async def test_apply_submits_with_saved_answers_and_unticks_follow(page, resume):
    reserved = []
    applicant = Applicant(phone='+919876543210', resume=resume, answers=dict(ANSWERS))
    result = await apply(page, applicant, lambda: reserved.append(1) or True)
    assert result.status == easy_apply.APPLIED, result.detail
    assert reserved == [1]
    sent = await page.evaluate('window.submitted')
    assert sent['follow'] is False
    assert sent['answers'] == {
        'tel': '9876543210', 'python': 'Yes', 'relocate': None, 'notice': 'Immediate', 'ctc': '12',
        'city': 'Vadodara, Gujarat, India',
    }


@pytest.mark.unit
async def test_missing_answers_stop_before_submit_and_are_listed(page, resume):
    applicant = Applicant(phone='+919876543210', resume=resume, answers={})
    result = await apply(page, applicant, lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert result.unanswered == [
        'Do you have 3+ years of experience in Python?', 'Notice period', 'Current CTC in LPA', 'Location (city)',
    ]
    assert [question.label for question in result.questions] == result.unanswered
    assert result.questions[1].options == ['Immediate', '1 month'] and result.questions[2].options == []
    assert await page.evaluate('window.submitted') is None
    assert await page.locator('#dlg').is_hidden()


@pytest.mark.unit
async def test_answer_that_matches_no_option_is_reported_not_guessed(page, resume):
    answers = {**ANSWERS, 'notice period': '3 months'}
    result = await apply(page, Applicant(phone='9876543210', resume=resume, answers=answers), lambda: pytest.fail('no'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert result.unanswered == ["Notice period (saved answer '3 months' was not used; the options are: Immediate, 1 month)"]


@pytest.mark.unit
async def test_resume_is_required_when_none_is_configured(page):
    result = await apply(page, Applicant(phone='9876543210'), lambda: pytest.fail('no'))
    assert result.status == easy_apply.NEEDS_REVIEW and 'resume' in result.detail.lower()


@pytest.mark.unit
async def test_already_confirmed_job_is_not_resubmitted(page, resume):
    applicant = Applicant(phone='9876543210', resume=resume, answers=dict(ANSWERS))
    result = await apply(page, applicant, lambda: False)  # tracker says it was already submitted
    assert result.status == easy_apply.ALREADY_APPLIED
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_job_without_easy_apply_is_skipped(page, resume):
    await page.set_content('<h1>Apply on company site</h1><a href="#">Apply</a>')
    result = await apply(page, Applicant(resume=resume), lambda: pytest.fail('no'))
    assert result.status == easy_apply.SKIPPED
