from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import async_playwright

from linkedin_scraper import easy_apply
from linkedin_scraper.easy_apply import Applicant, apply
from linkedin_scraper.facts import Facts
from linkedin_scraper.resume import parse_resume

RESUME = '''Asha Verma
EXPERIENCE
Senior ML Engineer \u2013 Acme Corp Apr 2024 \u2013 Present | Pune
Machine Learning Engineer \u2013 Beta Labs Jan 2023 \u2013 Mar 2024 | Remote
Data Analyst \u2013 Gamma Ltd Jun 2022 \u2013 Dec 2022 | Pune
EDUCATION
National Institute of Technology \u2013 Surat 2022
Bachelor of Technology in Computer Science
SKILLS
Languages: Python, SQL
Skills: Machine Learning, NLP, PyTorch, scikit-learn, LLMs, AWS
'''

SCIKIT = 'Do you have hands-on experience with scikit-learn, PyTorch, or TensorFlow?'
AZURE = 'Do you have hands-on experience working with Azure and Databricks for data engineering?'
BACHELOR = "Have you completed the following level of education: Bachelor's Degree?"
# LinkedIn lists the resumes used before and ticks the one used last, before the person chooses anything.
SAVED_RESUME = "window.cards = [{{name: '{}', date: '11/3/2026', ticked: true}}]"

QUESTIONS = {
    'python': '<label for="python">How many years of work experience do you have with Python (Programming Language)?*</label>'
              '<input id="python" type="text" required>',
    'docker': '<label for="docker">How many years of work experience do you have with Docker Products?*</label>'
              '<input id="docker" type="text" required>',
    'title': '<label for="title">Your title*</label><input id="title" type="text" required>',
    'ml': '<label for="ml">Years of experience with Machine Learning*</label><select id="ml" required>'
          '<option value="">Select an option</option><option>Less than 1 year</option><option>1-3 years</option>'
          '<option>3-5 years</option><option>5+ years</option></select>',
    'scikit': 'RADIO:g1:' + SCIKIT,
    'azure': 'RADIO:g2:' + AZURE,
    'bachelor': 'RADIO:g3:' + BACHELOR,
    'editor': '<div class="editor"><h3>Work experience</h3><span>Edit experience</span><button>Save</button>'
              '<label for="etitle">Your title*</label><input id="etitle" type="text"></div>',
    'ctc': '<label for="ctc">What is your Current CTC (in LPA)?*</label><input id="ctc" type="text" required>',
    'notice': '<label for="notice">Please mention your Notice Period in Days.*</label>'
              '<textarea id="notice" required></textarea>',
    'wfo': 'RADIO:g4:Willing to work for 5.5 days WFO in Ahmedabad?',
    'serving': 'RADIO:g5:Are you currently serving your notice period?',
}


def radio(name, question):
    option = ('<div><div><input type="radio" id="{n}{v}" name="{n}" aria-label="{q}"><label for="{n}{v}"></label></div>'
              '<div><p>{v}</p></div></div>')
    return (f'<fieldset><span>{question}*</span>' + option.format(n=name, v='Yes', q=question)
            + option.format(n=name, v='No', q=question) + '</fieldset>')


def render(*names):
    return ''.join(radio(*QUESTIONS[n].split(':', 2)[1:]) if QUESTIONS[n].startswith('RADIO:') else QUESTIONS[n]
                   for n in names)


FORM = '''<!doctype html><html><body>
<style>input[type=radio]{position:absolute;width:0;height:0;opacity:0;pointer-events:none}</style>
<button aria-label="Easy Apply to this job" onclick="openForm()">Easy Apply</button>
<div role="dialog" id="dlg" style="display:none">
  <button onclick="closeForm()">Dismiss</button>
  <div id="progress"></div><div id="step"></div><div id="errors"></div>
  <button id="next" onclick="go()">Next</button>
</div>
<div id="done" style="display:none">Your application was sent to Acme</div>
<script>
let step = 0; window.submitted = null; window.seen = {};
const steps = [
 () => `<h3>Contact info</h3><label for="tel">Mobile phone number*</label><input id="tel" type="tel" required>`,
 () => `<h3>Resume*</h3><button id="upload" onclick="document.getElementById('file').click()">Upload resume</button>
   <input id="file" type="file" hidden onchange="addResume(this)"><div id="resume-cards"></div><div id="resume-notice"></div>`,
 () => `<h3>Additional Questions</h3>__QUESTIONS__`,
 () => `<h3>Review your application</h3>
   <label><input type="checkbox" id="follow" checked aria-label="Follow Acme to stay up to date with their page"> Follow Acme</label>`,
];
function render() {
  document.getElementById('progress').textContent = (step + 1) + '/4 pages';
  document.getElementById('step').innerHTML = steps[step]();
  document.getElementById('next').textContent = step === 3 ? 'Submit application' : 'Next';
  document.getElementById('errors').textContent = '';
  drawCards();
}
function drawCards() {
  const cards = document.getElementById('resume-cards');
  if (!cards) return;
  cards.innerHTML = (window.cards || []).map((card, i) =>
    `<label><input type="radio" name="resume" ${card.ticked ? 'checked' : ''} aria-label="Select resume"
      onchange="tick(${i})"><span>${card.name} ${card.date}</span></label>`).join('');
  document.getElementById('resume-notice').textContent = window.notice || '';
}
function tick(index) { window.cards.forEach((card, i) => { card.ticked = i === index; }); }
function openForm() { document.getElementById('dlg').style.display = 'block'; step = 0; render(); }
function closeForm() { document.getElementById('dlg').style.display = 'none'; }
// Like LinkedIn: the file is POSTed; when it is taken, its card goes to the top, ticked. A second upload the same
// day replaces the first one's card, so the list can look the same before and after. A refused file changes nothing.
async function addResume(input) {
  const file = input.files[0], button = document.getElementById('upload');
  window.uploads = (window.uploads || 0) + 1;
  window.uploadedBytes = file.size;
  button.textContent = 'Uploading';
  await new Promise(done => setTimeout(done, 120));
  if (window.uploadMode !== 'silent') {
    const url = (window.uploadUrl || 'https://replica.test/ambry/') + '?status=' + (window.uploadStatus || 201);
    const answer = await fetch(url, {method: 'POST', body: file});
    if (answer.ok) {
      window.cards = (window.cards || []).filter(card => !card.fresh);
      window.cards.forEach(card => { card.ticked = false; });
      window.cards.unshift({name: file.name, date: '11/4/2026', ticked: true, fresh: true});
      if (window.uploadMode !== 'quiet') window.notice = 'Resume uploaded successfully';
    }
  }
  button.textContent = 'Upload resume';
  drawCards();
}
function fail(text) { document.getElementById('errors').textContent = text; }
function go() {
  if (step === 3) {
    window.submitted = {follow: document.getElementById('follow').checked, seen: window.seen};
    document.getElementById('dlg').style.display = 'none'; document.getElementById('done').style.display = 'block'; return;
  }
  const box = document.getElementById('step');
  if (step === 0 && !/^\\d{10}$/.test(document.getElementById('tel').value)) return fail('Enter a valid phone number');
  if (step === 1 && !box.querySelector('input[type=radio]:checked')) return fail('A resume is required');
  if (step === 2) {
    const seen = {};
    for (const el of box.querySelectorAll('input[type=text], textarea, select')) {
      if (el.closest('.editor')) {
        window.editorValue = el.value;
        if (window.requireEditor && !el.value) return fail('This field is required');
        continue;
      }
      if (!el.value) return fail('This field is required');
      seen[el.id] = el.value;
    }
    const groups = new Set(Array.from(box.querySelectorAll('input[type=radio]')).map(r => r.name));
    for (const name of groups) {
      const picked = box.querySelector('input[name=' + name + ']:checked');
      if (!picked) return fail('Please make a selection');
      seen[name] = picked.parentElement.parentElement.innerText.trim();
    }
    window.seen = seen;
  }
  step += 1; render();
}
</script></body></html>'''


@pytest.fixture(autouse=True)
def no_pacing(monkeypatch):
    monkeypatch.setattr(easy_apply, 'PACE', (0, 0))
    monkeypatch.setattr(easy_apply, 'BUTTON_TIMEOUT_MS', 1500)
    monkeypatch.setattr(easy_apply, 'SETTLE_MS', 150)
    monkeypatch.setattr(easy_apply, 'UPLOAD_POLLS', 6)


CORS = {'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*'}


@pytest.fixture
async def open_form():
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(headless=True)
        except Exception as error:  # Chromium not installed
            pytest.skip(f'Chromium is not available: {error}')
        page = await browser.new_page()
        page.set_default_timeout(8000)

        async def endpoint(route):  # stands in for LinkedIn's upload service; ?status= picks the answer
            if route.request.method == 'OPTIONS':
                await route.fulfill(status=204, headers=CORS)
            else:
                status = int(parse_qs(urlsplit(route.request.url).query).get('status', ['201'])[0])
                await route.fulfill(status=status, headers=CORS, body='')

        await page.route('https://replica.test/**', endpoint)

        async def load(*names):
            await page.set_content(FORM.replace('__QUESTIONS__', render(*names)))
            return page

        yield load
        await browser.close()


@pytest.fixture
def resume(tmp_path):
    path = tmp_path / 'Asha_Resume.pdf'
    path.write_bytes(b'%PDF-1.4 test')
    return str(path)


def applicant(resume, answers=None, facts=None):
    return Applicant(phone='9876543210', resume=resume, answers=dict(answers or {}),
                     profile=parse_resume(RESUME, date(2026, 11, 3)), facts=facts)


@pytest.mark.unit
async def test_resume_fills_years_skills_education_and_title_and_logs_each_claim(open_form, resume):
    page = await open_form('python', 'title', 'ml', 'scikit', 'bachelor')
    who = applicant(resume)
    result = await apply(page, who, lambda: pytest.fail('dry run must not reserve'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.submitted') is None
    assert await page.evaluate('window.seen') == {
        'python': '4', 'title': 'Senior ML Engineer', 'ml': '3-5 years', 'g1': 'Yes', 'g3': 'Yes',
    }
    assert result.claims == [
        'How many years of work experience do you have with Python (Programming Language)? = 4',
        'Your title = Senior ML Engineer',
        'Years of experience with Machine Learning = 3-5 years',
        f'{SCIKIT} = Yes',
        f'{BACHELOR} = Yes',
    ]


@pytest.mark.unit
async def test_submit_sends_the_resume_answers(open_form, resume):
    page = await open_form('python', 'scikit')
    result = await apply(page, applicant(resume), lambda: True)
    assert result.status == easy_apply.APPLIED, result.detail
    sent = await page.evaluate('window.submitted')
    assert sent['seen'] == {'python': '4', 'g1': 'Yes'} and sent['follow'] is False


@pytest.mark.unit
async def test_blank_profile_editor_steps_are_passed_without_typing_into_them(open_form, resume):
    page = await open_form('editor', 'python')
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.editorValue') == ''
    assert result.claims == ['How many years of work experience do you have with Python (Programming Language)? = 4']


@pytest.mark.unit
async def test_a_job_that_insists_on_profile_history_stops_with_a_clear_message(open_form, resume):
    page = await open_form('editor', 'python')
    await page.evaluate('window.requireEditor = true')
    result = await apply(page, applicant(resume), lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert 'work experience or education on your LinkedIn profile' in result.detail
    assert await page.evaluate("document.getElementById('etitle').value") == ''
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_only_the_profile_editors_own_fields_are_marked_to_be_left_alone(open_form):
    page = await open_form()
    await page.set_content('<div id="box"><div class="editor"><span>Edit experience</span>'
                           '<label for="a">Title</label><input id="a"></div>'
                           '<label for="b">Years with Python</label><input id="b"></div>')
    snap = await easy_apply._snapshot(page.locator('#box'))
    assert snap['editor'] is True
    assert {c['label']: c['editor'] for c in snap['controls']} == {'Title': True, 'Years with Python': False}

    await page.set_content('<div id="box"><label for="b">Years with Python</label><input id="b"></div>')
    snap = await easy_apply._snapshot(page.locator('#box'))
    assert snap['editor'] is False
    assert [c['editor'] for c in snap['controls']] == [False]

    await page.set_content('<div id="box"><header><span>Edit education</span></header>'
                           '<label for="s">School</label><input id="s"></div>')
    snap = await easy_apply._snapshot(page.locator('#box'))
    assert snap['editor'] is True
    assert [c['editor'] for c in snap['controls']] == [True]


@pytest.mark.unit
async def test_a_different_resume_that_linkedin_ticked_is_replaced_by_the_configured_one(open_form, resume):
    page = await open_form('python')
    await page.evaluate(SAVED_RESUME.format('Old_Resume.pdf'))
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads') == 1
    assert await page.evaluate('window.cards.map(c => [c.name, c.ticked])') == [
        ['Asha_Resume.pdf', True], ['Old_Resume.pdf', False]]


@pytest.mark.unit
async def test_the_file_is_uploaded_even_when_a_resume_of_the_same_name_is_already_ticked(open_form, resume):
    """Tailored copies keep your resume's name, so a ticked card of that name may be another job's copy."""
    page = await open_form('python')
    await page.evaluate(SAVED_RESUME.format('Asha_Resume.pdf'))
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads') == 1
    assert await page.evaluate('window.uploadedBytes') == len(b'%PDF-1.4 test')
    assert await page.evaluate('window.cards.map(c => [c.name, c.ticked, !!c.fresh])') == [
        ['Asha_Resume.pdf', True, True], ['Asha_Resume.pdf', False, False]]


@pytest.mark.unit
async def test_an_upload_that_replaces_a_card_of_the_same_name_and_day_is_still_confirmed(open_form, resume):
    page = await open_form('python')
    await page.evaluate("window.cards = [{name: 'Asha_Resume.pdf', date: '11/4/2026', ticked: true, fresh: true}]")
    shown = 'window.cards.map(c => [c.name, c.date, c.ticked])'
    before = await page.evaluate(shown)
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads') == 1
    assert await page.evaluate(shown) == before == [['Asha_Resume.pdf', '11/4/2026', True]]  # nothing visible changed


@pytest.mark.unit
async def test_an_upload_the_server_takes_is_confirmed_even_when_linkedin_shows_no_notice(open_form, resume):
    page = await open_form('python')
    await page.evaluate("window.uploadMode = 'quiet'")  # the request succeeds, no notice appears
    await page.evaluate(SAVED_RESUME.format('Asha_Resume.pdf'))
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads') == 1


@pytest.mark.unit
async def test_the_notice_alone_confirms_an_upload_whose_request_is_not_recognised(open_form, resume):
    page = await open_form('python')
    await page.evaluate("window.uploadUrl = 'https://replica.test/elsewhere/'")  # not LinkedIn's usual upload address
    await page.evaluate(SAVED_RESUME.format('Asha_Resume.pdf'))
    result = await apply(page, applicant(resume), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads') == 1


@pytest.mark.unit
async def test_an_upload_that_is_refused_is_not_mistaken_for_the_same_named_resume_that_is_ticked(open_form, resume):
    page = await open_form('python')
    await page.evaluate(SAVED_RESUME.format('Asha_Resume.pdf'))
    await page.evaluate('window.uploadStatus = 413')
    result = await apply(page, applicant(resume), lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert 'refused the resume upload (HTTP 413)' in result.detail
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_an_upload_that_never_finishes_is_reported_not_assumed_from_the_ticked_card(open_form, resume):
    page = await open_form('python')
    await page.evaluate(SAVED_RESUME.format('Asha_Resume.pdf'))
    await page.evaluate("window.uploadMode = 'silent'")
    result = await apply(page, applicant(resume), lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert 'upload did not finish' in result.detail
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_without_a_configured_resume_the_one_linkedin_ticked_is_kept(open_form):
    page = await open_form('python')
    await page.evaluate(SAVED_RESUME.format('Old_Resume.pdf'))
    who = Applicant(phone='9876543210', profile=parse_resume(RESUME, date(2026, 11, 3)))
    result = await apply(page, who, lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.uploads || 0') == 0


@pytest.mark.unit
async def test_without_a_configured_resume_and_nothing_ticked_a_resume_is_required(open_form):
    page = await open_form('python')
    who = Applicant(phone='9876543210', profile=parse_resume(RESUME, date(2026, 11, 3)))
    result = await apply(page, who, lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert 'A resume is required' in result.detail
    assert await page.evaluate('window.uploads || 0') == 0


@pytest.mark.unit
async def test_the_work_type_label_is_read_from_the_top_of_the_job_page_only(open_form):
    from linkedin_scraper import job_search

    def job_page(chip):
        shown = f'<div><span>{chip}</span></div>' if chip else ''
        return ('<main><div>Gabeo.ai</div><h1>Machine Learning Engineer</h1>'
                '<div>Delhi, India \u00b7 1 week ago \u00b7 Over 100 applicants</div>' + shown +
                '<div>Full-time</div><div>Easy Apply</div><div>Save</div><h2>About the job</h2>'
                '<p>Great team.</p><div>Hybrid</div><p>Remote</p></main>')

    page = await open_form()
    for chip, expected in (('Remote', 'remote'), ('On-site', 'onsite'), ('Hybrid', 'hybrid'),
                           ('', '')):  # "Hybrid" and "Remote" in the description are not the label
        await page.set_content(job_page(chip))
        assert await job_search.job_work_type(page) == expected, chip


@pytest.mark.unit
async def test_pay_notice_and_onsite_questions_come_from_facts_once_given(open_form, resume):
    page = await open_form('ctc', 'notice', 'wfo')
    facts = Facts({'current_ctc_lpa': 12.0, 'notice_period_days': 30}, ('onsite', 'remote'))
    result = await apply(page, applicant(resume, facts=facts), lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.seen') == {'ctc': '12', 'notice': '30', 'g4': 'Yes'}
    assert len(result.claims) == 3


@pytest.mark.unit
async def test_pay_is_asked_not_guessed_when_no_fact_is_saved(open_form, resume):
    page = await open_form('ctc')
    result = await apply(page, applicant(resume, facts=Facts({}, ('onsite',))), lambda: pytest.fail('no'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert result.unanswered == ['What is your Current CTC (in LPA)?']


@pytest.mark.unit
async def test_a_question_the_preferences_cannot_answer_leaves_the_job_unsent_and_lists_it(open_form, resume):
    page = await open_form('docker', 'azure', 'serving')
    result = await apply(page, applicant(resume), lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert result.unanswered == [
        'How many years of work experience do you have with Docker Products?', AZURE,
        'Are you currently serving your notice period?',
    ]
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_a_saved_answer_that_cannot_fit_the_question_is_ignored(open_form, resume):
    page = await open_form('scikit', 'serving')
    who = applicant(resume, {SCIKIT: '30', 'Are you currently serving your notice period?': '30'})
    result = await apply(page, who, lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.NEEDS_REVIEW  # the resume answered one; "30" cannot answer a Yes/No question
    assert result.unanswered == ["Are you currently serving your notice period? "
                                 "(saved answer '30' was not used; the options are: Yes, No)"]


@pytest.mark.unit
async def test_your_saved_answers_beat_the_resume(open_form, resume):
    page = await open_form('python', 'scikit')
    who = applicant(resume, {'work experience do you have with python': '3', SCIKIT: 'No'})
    result = await apply(page, who, lambda: pytest.fail('dry run'), dry_run=True)
    assert result.status == easy_apply.READY, result.detail
    assert await page.evaluate('window.seen') == {'python': '3', 'g1': 'No'}
    assert result.claims == []  # nothing came from the resume


@pytest.mark.unit
async def test_skills_the_resume_does_not_show_are_left_for_you_and_nothing_is_submitted(open_form, resume):
    page = await open_form('python', 'docker', 'azure', 'scikit')
    result = await apply(page, applicant(resume), lambda: pytest.fail('must not submit'))
    assert result.status == easy_apply.NEEDS_REVIEW
    assert result.unanswered == [
        'How many years of work experience do you have with Docker Products?', AZURE,
    ]
    assert await page.evaluate('window.submitted') is None


@pytest.mark.unit
async def test_declared_extra_skills_count_but_only_when_you_declare_them(open_form, resume):
    page = await open_form('docker')
    who = applicant(resume)
    first = await apply(page, who, lambda: pytest.fail('no'), dry_run=True)
    assert first.status == easy_apply.NEEDS_REVIEW
    page = await open_form('docker')
    who.profile.declared = ['Docker']
    who.profile.__post_init__()
    second = await apply(page, who, lambda: pytest.fail('no'), dry_run=True)
    assert second.status == easy_apply.READY and await page.evaluate('window.seen') == {'docker': '4'}


@pytest.mark.unit
async def test_no_profile_means_no_resume_answers(open_form, resume):
    page = await open_form('python')
    who = Applicant(phone='9876543210', resume=resume)
    result = await apply(page, who, lambda: pytest.fail('no'))
    assert result.status == easy_apply.NEEDS_REVIEW and result.claims == []
