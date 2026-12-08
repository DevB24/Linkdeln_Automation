import json
from contextlib import AsyncExitStack
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.async_api import Error as PlaywrightError

from linkedin_scraper import easy_apply, job_search
from linkedin_scraper import tailor as tailoring
from linkedin_scraper.job_search import (
    APPLY, DRY_RUN, FOUND, SEARCH, ApplicationTracker, JobCard, JobPreferences,
    canonical_location, parse_cards, parse_description, search_and_apply, skill_hits,
)
from linkedin_scraper.scrapers.job_search import JobSearchScraper

CARDS = '''
<li><div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:4482849314">
  <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/x-4482849314"><span> Hidden </span></a>
  <h3 class="base-search-card__title"> Artificial Intelligence Engineer </h3>
  <h4 class="base-search-card__subtitle"><a href="#"> Simform </a></h4>
  <span class="job-search-card__location"> Ahmedabad, Gujarat, India </span></div></li>
<li><div class="base-card" data-entity-urn="urn:li:jobPosting:4479322892">
  <h3 class="base-search-card__title">Sr. AI Engineer</h3>
  <h4 class="base-search-card__subtitle">Fulcrum Digital Inc</h4>
  <span class="job-search-card__location">Pune, Maharashtra, India</span></div></li>
<li><div class="base-card" data-entity-urn="urn:li:company:99"><h3 class="base-search-card__title">Not a job</h3></div></li>
'''


@pytest.mark.unit
def test_search_url_filters():
    scraper = JobSearchScraper(MagicMock())
    query = parse_qs(urlparse(scraper._build_search_url(
        'Backend Engineer Python', 'Bengaluru', ['remote', 'hybrid'], True
    )).query)
    assert query == {
        'keywords': ['Backend Engineer Python'], 'location': ['Bengaluru'],
        'f_WT': ['2,3'], 'f_AL': ['true'],
    }
    with pytest.raises(ValueError):
        scraper._build_search_url(work_types=['unknown'])


@pytest.mark.unit
def test_parse_cards_reads_jobs_and_ignores_other_entities():
    cards = parse_cards(CARDS)
    assert [(c.job_id, c.title, c.company, c.location) for c in cards] == [
        ('4482849314', 'Artificial Intelligence Engineer', 'Simform', 'Ahmedabad, Gujarat, India'),
        ('4479322892', 'Sr. AI Engineer', 'Fulcrum Digital Inc', 'Pune, Maharashtra, India'),
    ]
    assert cards[0].url == 'https://www.linkedin.com/jobs/view/4482849314/'
    assert parse_cards('') == [] and parse_cards('  \n ') == []


@pytest.mark.unit
def test_parse_cards_reads_the_posted_date_and_a_clean_company_link():
    markup = '''<li><div class="base-card job-search-card" data-entity-urn="urn:li:jobPosting:11">
      <h3 class="base-search-card__title">ML Engineer</h3>
      <h4 class="base-search-card__subtitle"><a class="hidden-nested-link"
        href="https://www.linkedin.com/company/avoma?trk=public_jobs_jserp-result_job-search-card-subtitle"> Avoma </a></h4>
      <span class="job-search-card__location">Pune</span>
      <time class="job-search-card__listdate" datetime="2026-10-29"> 5 days ago </time></div></li>
    <li><div data-entity-urn="urn:li:jobPosting:12"><h3 class="base-search-card__title">No link</h3>
      <h4 class="base-search-card__subtitle"><a href="javascript:alert(1)">Evil</a></h4>
      <time datetime="soon">now</time></div></li>
    <li><div data-entity-urn="urn:li:jobPosting:13"><h3 class="base-search-card__title">Elsewhere</h3>
      <h4 class="base-search-card__subtitle"><a href="https://evil.example/company/x">Elsewhere</a></h4></div></li>'''
    first, second, third = parse_cards(markup)
    assert (first.posted, first.company_url) == ('2026-10-29', 'https://www.linkedin.com/company/avoma')
    assert (second.posted, second.company_url) == ('', '')  # a bad date and a script link are not kept
    assert third.company_url == ''  # only LinkedIn company pages are kept
    assert parse_cards(CARDS)[0].posted == '' and parse_cards(CARDS)[0].company_url == ''


@pytest.mark.unit
def test_parse_description_and_skill_hits():
    markup = '<section><div class="show-more-less-html__markup"><p>Build <b>LLM</b> apps</p>\n<p>with Python</p></div></section>'
    text = parse_description(markup)
    assert text == 'Build LLM apps with Python'
    assert parse_description('<p>nothing</p>') == '' and parse_description('') == ''
    assert skill_hits('Built RAG pipelines in Python and AWS', ['python', 'AWS', 'go', 'C++']) == ['python', 'AWS']
    assert skill_hits('We use C++ and Go', ['C++', 'go', 'Java']) == ['C++', 'go']
    assert skill_hits('JavaScript only', ['Java']) == []


@pytest.mark.unit
def test_linkedin_pages_without_any_elements_read_as_empty():
    from linkedin_scraper.job_export import parse_details
    from linkedin_scraper.tailor import parse_job_header
    for markup in ('<!DOCTYPE html>', '<!---->', '\ufeff'):
        assert parse_cards(markup) == [] and parse_description(markup) == ''
        assert parse_details(markup) == {} and parse_job_header(markup) == ('', '')


@pytest.mark.unit
def test_location_aliases_fix_common_misspellings():
    assert canonical_location('Banglore') == 'Bengaluru'
    assert canonical_location('  bangalore ') == 'Bengaluru'
    assert canonical_location('Pune') == 'Pune'


def _results(ids):
    return ''.join(f'<li><div data-entity-urn="urn:li:jobPosting:{n}"><h3 class="base-search-card__title">Job {n}</h3>'
                   '</div></li>' for n in ids)


@pytest.mark.unit
async def test_find_jobs_reads_one_page_of_every_search_before_going_deeper(monkeypatch):
    monkeypatch.setattr(job_search, '_polite', AsyncMock())
    asked = []

    async def fake_fetch(_page, _url, params=None):
        asked.append(params)
        first = {'ML': 100, 'NLP': 200}[params['keywords']] + (0 if params['location'] == 'Pune' else 50)
        first += params['start']
        count = 10 if params['keywords'] == 'ML' else 3  # NLP's short first page means it has no second page
        return _results(range(first, first + count))

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    prefs = JobPreferences(designations=['ML', 'NLP'], locations=['Pune', 'Banglore'], work_types=['remote'])
    found = [card async for card in job_search.find_jobs(MagicMock(), prefs, easy_apply=False, pages=2, days=7)]
    assert [(p['keywords'], p['location'], p['start']) for p in asked] == [
        ('ML', 'Pune', 0), ('ML', 'Bengaluru', 0), ('NLP', 'Pune', 0), ('NLP', 'Bengaluru', 0),
        ('ML', 'Pune', 10), ('ML', 'Bengaluru', 10),
    ]
    assert all(p['f_TPR'] == 'r604800' and 'f_AL' not in p and 'f_WT' not in p for p in asked)
    assert len(found) == 10 + 10 + 3 + 3 + 10 + 10 and len({card.job_id for card in found}) == len(found)
    assert found[0].found_by == 'ML | Pune' and found[10].found_by == 'ML | Banglore'


@pytest.mark.unit
async def test_find_jobs_searches_easy_apply_without_a_date_limit_by_default(monkeypatch):
    monkeypatch.setattr(job_search, '_polite', AsyncMock())
    asked = []

    async def fake_fetch(_page, _url, params=None):
        asked.append(params)
        return ''

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    prefs = JobPreferences(designations=['ML'], locations=['Pune'])
    assert [card async for card in job_search.find_jobs(MagicMock(), prefs)] == []
    assert asked == [{'keywords': 'ML', 'location': 'Pune', 'start': 0, 'f_AL': 'true'}]


@pytest.mark.unit
async def test_find_jobs_uses_the_saved_posted_period_unless_one_is_given(monkeypatch):
    monkeypatch.setattr(job_search, '_polite', AsyncMock())
    asked = []

    async def fake_fetch(_page, _url, params=None):
        asked.append(params.get('f_TPR'))
        return ''

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    prefs = JobPreferences(designations=['ML'], locations=['Pune'], posted_within_days=3)
    for kwargs in ({}, {'days': 1}, {'days': 0}):  # nothing given, 1 day asked for, 0 = any date
        assert [card async for card in job_search.find_jobs(MagicMock(), prefs, **kwargs)] == []
    assert asked == ['r259200', 'r86400', None]


def _dated(ids, posted):
    return ''.join(
        f'<li><div data-entity-urn="urn:li:jobPosting:{n}"><h3 class="base-search-card__title">Job {n}</h3>'
        + (f'<time class="job-search-card__listdate" datetime="{when}">x</time>' if when else '') + '</div></li>'
        for n, when in zip(ids, posted))


@pytest.mark.unit
async def test_find_jobs_drops_jobs_dated_before_the_period_but_keeps_undated_ones(monkeypatch):
    monkeypatch.setattr(job_search, '_polite', AsyncMock())

    def ago(days):
        return (date.today() - timedelta(days=days)).isoformat()

    pages = {0: _dated(range(1, 11), [ago(30)] * 10),  # a full page, every job too old
             10: _dated([11, 12, 13, 14, 15], [ago(0), ago(4), ago(5), '', '2026-13-45'])}
    asked = []

    async def fake_fetch(_page, _url, params=None):
        asked.append(params['start'])
        return pages[params['start']]

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    prefs = JobPreferences(designations=['ML'], locations=['Pune'], posted_within_days=3)
    found = [card.job_id async for card in job_search.find_jobs(MagicMock(), prefs)]
    assert asked == [0, 10]  # a full page of old jobs does not mean the next page has none
    assert found == ['11', '12', '14', '15']  # one day of slack for time zones; undated or malformed dates are kept

    everything = JobPreferences(designations=['ML'], locations=['Pune'])  # no period: nothing is dropped
    asked.clear()
    assert len([card async for card in job_search.find_jobs(MagicMock(), everything)]) == 15


@pytest.mark.unit
def test_preferences_validation():
    base = dict(designations=['ML Engineer'], locations=['Pune'])
    assert JobPreferences(**base).max_applications == 5
    assert JobPreferences(**base).posted_within_days is None
    assert [JobPreferences(**base, posted_within_days=d).posted_within_days for d in (1, 7, 365)] == [1, 7, 365]
    for bad in (dict(max_applications=6), dict(max_applications=0), dict(work_types=['space']),
                dict(answers={'q': 1}), dict(designations=[]), dict(posted_within_days=0),
                dict(posted_within_days=366), dict(posted_within_days=-3), dict(posted_within_days=True),
                dict(posted_within_days='3'), dict(posted_within_days=2.5)):
        with pytest.raises(ValueError):
            JobPreferences(**{**base, **bad})


@pytest.mark.unit
def test_tracker_skip_rules_by_mode(tmp_path):
    tracker = ApplicationTracker(tmp_path / 't.sqlite3')
    rows = {
        'found': FOUND, 'ready': easy_apply.READY, 'review': 'Needs review: old text',
        'skipped': 'Skipped: external', 'applied': easy_apply.APPLIED,
        'uncertain': easy_apply.UNCERTAIN, 'already': easy_apply.ALREADY_APPLIED,
    }
    for name, status in rows.items():
        tracker.record(name, name, status)

    def skipped(mode, retry=False):
        return {name for name in rows if tracker.should_skip(name, mode, retry)}

    final = {'applied', 'uncertain', 'already'}
    assert skipped(SEARCH) == final | {'found', 'ready', 'review', 'skipped'}
    assert skipped(DRY_RUN) == final | {'ready', 'review', 'skipped'}
    assert skipped(APPLY) == final | {'review', 'skipped'}
    assert skipped(APPLY, retry=True) == final
    assert not tracker.should_skip('never seen', APPLY)
    tracker.close()


@pytest.mark.unit
def test_reserve_blocks_a_second_submission(tmp_path):
    tracker = ApplicationTracker(tmp_path / 't.sqlite3')
    tracker.record('u', 'Job', 'Needs review: form')
    assert tracker.reserve('u', 'Job') is True
    assert tracker.status('u') == easy_apply.UNCERTAIN
    assert tracker.reserve('u', 'Job') is False
    assert tracker.counts() == {easy_apply.UNCERTAIN: 1}
    tracker.close()


def _prefs(**overrides):
    return JobPreferences(designations=['ML'], locations=['Pune'], max_applications=5, **overrides)


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Run search_and_apply against scripted jobs and scripted Easy Apply outcomes."""
    monkeypatch.setattr(job_search, '_polite', AsyncMock())
    monkeypatch.setattr(easy_apply, 'check_access', AsyncMock())
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(return_value=''))
    page = MagicMock()
    page.goto = AsyncMock()

    async def go(outcomes, mode=APPLY, jobs=12, preferences=None, **kwargs):
        async def fake_jobs(_page, _prefs):
            for number in range(1, jobs + 1):
                yield JobCard(str(number), f'Job {number}', 'Acme', 'Pune')

        script = iter(outcomes)
        calls = []

        async def fake_apply(_page, applicant, reserve, dry_run=False):
            calls.append(dry_run)
            go.resumes.append(applicant.resume)
            outcome = next(script)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(job_search, 'find_jobs', fake_jobs)
        monkeypatch.setattr(easy_apply, 'apply', fake_apply)
        tracker = ApplicationTracker(tmp_path / 'run.sqlite3')
        summary = await search_and_apply(page, preferences or _prefs(), tracker, mode, say=lambda _line: None, **kwargs)
        return summary, tracker, calls

    go.resumes = []  # the resume each application was made with
    return go


R = easy_apply.ApplyResult


@pytest.mark.unit
async def test_cap_counts_submissions_not_attempts(run):
    outcomes = [R('Needs review'), R('Applied'), R('Skipped'), R('Applied'), R('Applied'),
                R('Applied'), R('Applied'), R('Applied')]
    summary, tracker, calls = await run(outcomes)
    assert summary.counts['Applied'] == 5
    assert len(calls) == 7  # the 8th job is never opened
    assert 'limit of 5' in summary.stopped
    assert tracker.status('https://www.linkedin.com/jobs/view/8/') is None
    tracker.close()


@pytest.mark.unit
async def test_saved_max_applications_is_respected(run):
    two = JobPreferences(designations=['ML'], locations=['Pune'], max_applications=2)
    summary, tracker, calls = await run([R('Applied')] * 3, preferences=two)
    assert summary.counts['Applied'] == 2 and len(calls) == 2
    tracker.close()


@pytest.mark.unit
async def test_unconfirmed_submission_stops_the_run(run):
    summary, tracker, calls = await run([R('Applied'), R('Submission uncertain'), R('Applied')])
    assert len(calls) == 2
    assert 'could not be confirmed' in summary.stopped
    tracker.close()


@pytest.mark.unit
async def test_three_browser_errors_in_a_row_stop_the_run(run):
    boom = PlaywrightError('Target closed')
    summary, tracker, calls = await run([boom, boom, R('Applied'), boom, boom, boom, R('Applied')])
    assert len(calls) == 6
    assert summary.counts == {'Needs review': 5, 'Applied': 1}
    assert '3 browser errors' in summary.stopped
    tracker.close()


@pytest.mark.unit
async def test_authentication_problem_aborts_with_the_error(run):
    from linkedin_scraper.core.exceptions import AuthenticationError
    with pytest.raises(AuthenticationError):
        await run([AuthenticationError('checkpoint')])


@pytest.mark.unit
async def test_search_mode_only_records_found_jobs(run):
    summary, tracker, calls = await run([], mode=SEARCH, jobs=3)
    assert calls == [] and summary.counts == {FOUND: 3}
    assert tracker.status('https://www.linkedin.com/jobs/view/2/') == FOUND
    again, _, _ = await run([], mode=SEARCH, jobs=3)
    assert again.counts == {}  # already listed jobs are not shown twice
    tracker.close()


@pytest.mark.unit
async def test_found_jobs_are_applied_to_later(run):
    _, tracker, _ = await run([], mode=SEARCH, jobs=2)
    tracker.close()
    summary, tracker, calls = await run([R('Applied'), R('Applied')], jobs=2)
    assert summary.counts == {'Applied': 2} and len(calls) == 2
    tracker.close()


@pytest.mark.unit
async def test_dry_run_counts_ready_forms_and_never_submits(run):
    summary, tracker, calls = await run([R('Ready to submit')] * 8, mode=DRY_RUN)
    assert summary.counts == {'Ready to submit': 5}
    assert calls == [True] * 5
    tracker.close()


@pytest.mark.unit
async def test_unanswered_questions_are_reported_once(run):
    outcomes = [R('Needs review', 'x', ['Notice period']), R('Needs review', 'x', ['Notice period', 'Current CTC'])]
    summary, tracker, _ = await run(outcomes, jobs=2)
    assert summary.unanswered == ['Notice period', 'Current CTC']
    tracker.close()


@pytest.mark.unit
async def test_unanswered_questions_are_saved_as_each_job_asks_them(run, tmp_path):
    Q = easy_apply.Question
    pending = job_search.PendingQuestions(tmp_path / 'pending_questions.json')
    outcomes = [R('Needs review', 'x', ['Notice period'], questions=[Q('Notice period', ['Immediate', '1 month'])]),
                R('Needs review', 'x', ['Notice period', 'Current CTC'],
                  questions=[Q('Notice period', ['Immediate', '1 month']), Q('Current CTC')])]
    _, tracker, _ = await run(outcomes, jobs=2, pending=pending)
    saved = json.loads((tmp_path / 'pending_questions.json').read_text(encoding='utf-8'))
    assert [(item['question'], item['options'], len(item['jobs'])) for item in saved] == [
        ('Notice period', ['Immediate', '1 month'], 2), ('Current CTC', [], 1)]
    tracker.close()


@pytest.mark.unit
def test_only_held_jobs_with_every_question_answered_are_sent_again(tmp_path):
    tracker = ApplicationTracker(tmp_path / 't.sqlite3')
    url = 'https://www.linkedin.com/jobs/view/{}/'.format
    tracker.record(url(1), 'ML Engineer @ Acme', 'Needs review', 'Needs your answer: Notice period | Resume note')
    tracker.record(url(2), 'Data Scientist @ Beta', 'Needs review', 'Needs your answer: Current CTC')
    tracker.record(url(3), 'Analyst @ Gamma', 'Needs review', 'Browser error: Target closed')
    tracker.record(url(4), 'Engineer @ Delta', 'Applied', 'Needs your answer: Notice period')
    pending = job_search.PendingQuestions(tmp_path / 'pending_questions.json')
    pending.add([easy_apply.Question('Current CTC')], f'Data Scientist @ Beta | {url(2)}')
    assert job_search.answered_jobs(tracker, pending) == [JobCard('1', 'ML Engineer', 'Acme', '')]
    tracker.close()


@pytest.mark.unit
async def test_answers_given_after_a_run_send_the_jobs_they_held(monkeypatch, tmp_path):
    preferences_path = tmp_path / 'preferences.json'
    preferences = _prefs(tailor_resume=False)
    preferences_path.write_text(json.dumps(job_search.asdict(preferences)), encoding='utf-8')
    page = MagicMock()
    page.goto = AsyncMock()
    browser = MagicMock(__aenter__=AsyncMock(return_value=MagicMock()), __aexit__=AsyncMock(return_value=False))
    monkeypatch.setattr(job_search, 'BrowserManager', lambda **_kwargs: browser)
    monkeypatch.setattr(job_search, '_sign_in', AsyncMock(return_value=page))
    monkeypatch.setattr(job_search, '_polite', AsyncMock())
    monkeypatch.setattr(easy_apply, 'check_access', AsyncMock())
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(return_value=''))

    async def fake_jobs(_page, _prefs):
        for number in (1, 2):
            yield JobCard(str(number), f'Job {number}', 'Acme', 'Pune')

    sent = []

    async def fake_apply(_page, applicant, reserve, dry_run=False):
        job = page.goto.call_args[0][0]
        sent.append((job, applicant.answers.get('Notice period')))
        if job.endswith('/1/') and 'Notice period' not in applicant.answers:
            return R('Needs review', 'Needs your answer: Notice period', ['Notice period'],
                     questions=[easy_apply.Question('Notice period', ['Immediate', '1 month'])])
        return R('Applied')

    monkeypatch.setattr(job_search, 'find_jobs', fake_jobs)
    monkeypatch.setattr(easy_apply, 'apply', fake_apply)
    monkeypatch.setattr('builtins.input', lambda _prompt: '1 month')
    args = SimpleNamespace(preferences=preferences_path, headless=True, retry=False, resume_mode=None,
                           no_llm_tailor=True)
    tracker = ApplicationTracker(tmp_path / 'run.sqlite3')
    await job_search.run(preferences, args, tracker, APPLY, follow_up=True)
    job = 'https://www.linkedin.com/jobs/view/{}/'.format
    assert sent == [(job(1), None), (job(2), None), (job(1), '1 month')]  # only the held job, with your answer
    assert tracker.status(job(1)) == 'Applied'
    assert len(job_search.PendingQuestions(tmp_path / 'pending_questions.json')) == 0
    tracker.close()


@pytest.mark.unit
async def test_jobs_of_a_work_type_you_did_not_choose_are_skipped_before_the_form(run, monkeypatch):
    types = iter(['hybrid', 'remote', '', 'onsite'])
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(side_effect=lambda _page: next(types)))
    wanted = JobPreferences(designations=['ML'], locations=['Pune'], work_types=['remote', 'onsite'])
    summary, tracker, calls = await run([R('Applied')] * 3, jobs=4, preferences=wanted)
    assert summary.counts == {'Skipped': 1, 'Applied': 3}  # a job that shows no work type is not excluded
    assert len(calls) == 3  # the hybrid job's form was never opened
    url = 'https://www.linkedin.com/jobs/view/1/'
    assert tracker.status(url) == 'Skipped'
    detail = tracker.connection.execute('SELECT detail FROM applications WHERE url = ?', (url,)).fetchone()[0]
    assert detail == 'This job is hybrid; your preferences allow remote, onsite.'
    tracker.close()


@pytest.mark.unit
async def test_a_work_type_skip_does_not_count_as_a_browser_error(run, monkeypatch):
    boom = PlaywrightError('Target closed')
    types = iter(['', '', 'hybrid', '', ''])
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(side_effect=lambda _page: next(types)))
    summary, tracker, calls = await run([boom, boom, boom, R('Applied')], jobs=5)
    assert '3 browser errors' not in summary.stopped  # the skipped job in between broke the run of errors
    assert summary.counts == {'Needs review': 3, 'Skipped': 1, 'Applied': 1}
    tracker.close()


@pytest.mark.unit
def test_company_member_limits_are_validated():
    base = dict(designations=['ML'], locations=['Pune'])
    assert JobPreferences(**base, min_company_members=0, max_company_members=0).company_members_limited
    assert not JobPreferences(**base).company_members_limited
    for bad in (dict(min_company_members=-1), dict(max_company_members='500'), dict(max_company_members=True),
                dict(min_company_members=2.5), dict(min_company_members=600, max_company_members=500)):
        with pytest.raises(ValueError):
            JobPreferences(**{**base, **bad})


@pytest.mark.unit
async def test_jobs_at_companies_outside_the_member_limits_are_skipped_before_the_form(run, monkeypatch):
    members = iter([30, 50, None, 1000, 1001])
    monkeypatch.setattr(job_search, 'company_members', AsyncMock(side_effect=lambda *_args: next(members)))
    wanted = _prefs(min_company_members=50, max_company_members=1000)
    summary, tracker, calls = await run([R('Applied')] * 3, jobs=5, preferences=wanted)
    assert summary.counts == {'Skipped': 2, 'Applied': 3}  # a company that shows no count is kept
    assert len(calls) == 3
    detail = tracker.connection.execute(
        'SELECT detail FROM applications WHERE url = ?', ('https://www.linkedin.com/jobs/view/1/',)).fetchone()[0]
    assert detail == 'The company has 30 associated members; your minimum is 50.'
    assert tracker.status('https://www.linkedin.com/jobs/view/5/') == 'Skipped'
    tracker.close()


@pytest.mark.unit
async def test_company_members_are_not_read_without_limits(run, monkeypatch):
    lookup = AsyncMock(return_value=5)
    monkeypatch.setattr(job_search, 'company_members', lookup)
    summary, tracker, _ = await run([R('Applied')] * 2, jobs=2)
    assert summary.counts == {'Applied': 2} and lookup.await_count == 0
    tracker.close()


@pytest.mark.unit
async def test_company_members_come_from_the_saved_sizes_or_are_read_once_and_saved(monkeypatch, tmp_path):
    from linkedin_scraper import company_size
    read = AsyncMock(return_value=('51-200 employees', 240))
    monkeypatch.setattr(company_size, 'read_company_size', read)
    page = MagicMock()
    page.evaluate = AsyncMock()
    sizes = company_size.CompanySizes(tmp_path / 'companies.json')
    sizes.remember('Known Co', '11-50 employees', 42)
    assert await job_search.company_members(page, 'Known Co', sizes) == 42
    assert read.await_count == 0
    assert await job_search.company_members(page, 'New Co', sizes) == 240
    assert company_size.CompanySizes(tmp_path / 'companies.json').get('new co')['members'] == 240
    read.return_value = ('', None)
    assert await job_search.company_members(page, 'Hidden Co', sizes) is None
    assert sizes.get('Hidden Co') is None


def _job_page(label='', error=None):
    page = MagicMock()
    page.get_by_text.return_value.first.wait_for = AsyncMock(side_effect=error)
    page.evaluate = AsyncMock(return_value=label)
    return page


@pytest.mark.unit
async def test_job_work_type_names_the_label_and_tolerates_a_page_without_one():
    for shown, expected in (('On-site', 'onsite'), ('Onsite', 'onsite'), ('Remote', 'remote'),
                            ('Hybrid', 'hybrid'), ('', '')):
        assert await job_search.job_work_type(_job_page(shown)) == expected
    assert await job_search.job_work_type(_job_page(error=PlaywrightError('Timeout 12000ms exceeded'))) == ''


@pytest.mark.unit
async def test_jobs_without_any_of_your_skills_are_skipped(run, monkeypatch):
    async def fake_fetch(_page, url, params=None):
        return '<div class="show-more-less-html__markup">We need an accountant</div>'

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    summary, tracker, calls = await run([], jobs=2, preferences=_prefs(roles=['python', 'pytorch']))
    assert calls == [] and summary.counts == {'Skipped': 2}
    tracker.close()


JOB_TEXT = 'Build RAG applications with LangChain on AWS using Python.'
MASTER_TEXT = ('# Asha Verma\n\n## Summary\nML engineer.\n\n## Experience\n### Engineer – Acme | 2024 – Present\n'
               '- Built RAG chatbots with LangChain on AWS in Python.\n')


class FakeTailor:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    async def for_job(self, job_id, company, text):
        self.calls.append((job_id, company, text))
        if self.error:
            raise self.error
        return self.result(job_id) if callable(self.result) else self.result


@pytest.fixture
def job_text(monkeypatch):
    fetched = []

    async def fake_fetch(_page, url, params=None):
        fetched.append(url)
        return f'<div class="show-more-less-html__markup">{JOB_TEXT}</div>'

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    return fetched


@pytest.mark.unit
async def test_each_application_is_made_with_the_resume_tailored_for_that_job(run, job_text, tmp_path):
    tailor = FakeTailor(lambda job_id: tailoring.JobResume(tmp_path / f'Resume_{job_id}.pdf', f'Resume tailored to job {job_id}'))
    summary, tracker, _ = await run([R('Applied'), R('Applied')], jobs=2, tailor=tailor,
                                    preferences=_prefs(resume='original.pdf'))
    assert run.resumes == [str(tmp_path / 'Resume_1.pdf'), str(tmp_path / 'Resume_2.pdf')]
    assert tailor.calls == [('1', 'Acme', JOB_TEXT), ('2', 'Acme', JOB_TEXT)]
    detail = tracker.connection.execute('SELECT detail FROM applications WHERE url = ?',
                                        ('https://www.linkedin.com/jobs/view/2/',)).fetchone()[0]
    assert 'Resume tailored to job 2' in detail and summary.counts == {'Applied': 2}
    tracker.close()


@pytest.mark.unit
async def test_a_tailoring_problem_sends_your_own_resume_says_so_and_still_applies(run, job_text):
    summary, tracker, _ = await run([R('Applied'), R('Applied')], jobs=2, preferences=_prefs(resume='original.pdf'),
                                    tailor=FakeTailor(error=tailoring.TailorError('The PDF could not be made: boom')))
    assert run.resumes == ['original.pdf', 'original.pdf'] and summary.counts == {'Applied': 2}
    detail = tracker.connection.execute('SELECT detail FROM applications WHERE url = ?',
                                        ('https://www.linkedin.com/jobs/view/1/',)).fetchone()[0]
    assert detail == 'Your own resume was sent: The PDF could not be made: boom'
    tracker.close()


@pytest.mark.unit
async def test_a_job_the_resume_does_not_match_gets_your_own_resume(run, job_text):
    summary, tracker, _ = await run([R('Applied')], jobs=1, tailor=FakeTailor(None), preferences=_prefs(resume='original.pdf'))
    assert run.resumes == ['original.pdf']
    detail = tracker.connection.execute('SELECT detail FROM applications').fetchone()[0]
    assert detail == 'Your own resume was sent: nothing in it matches this job text.'
    tracker.close()


@pytest.mark.unit
async def test_nothing_is_tailored_or_fetched_when_only_searching(run, job_text):
    tailor = FakeTailor(tailoring.JobResume(Path('x.pdf'), 'tailored'))
    await run([], mode=SEARCH, jobs=2, tailor=tailor)
    assert tailor.calls == [] and job_text == []


@pytest.mark.unit
async def test_a_job_of_another_work_type_is_skipped_before_anything_is_made(run, job_text, monkeypatch):
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(return_value='hybrid'))
    tailor = FakeTailor(tailoring.JobResume(Path('x.pdf'), 'tailored'))
    summary, tracker, calls = await run([], jobs=2, tailor=tailor, preferences=_prefs(work_types=['remote']))
    assert tailor.calls == [] and calls == [] and summary.counts == {'Skipped': 2}
    tracker.close()


@pytest.mark.unit
async def test_without_a_tailor_the_configured_resume_is_used_as_it_is(run, job_text):
    summary, tracker, _ = await run([R('Applied')], jobs=1, tailor=None, preferences=_prefs(resume='original.pdf'))
    assert run.resumes == ['original.pdf'] and job_text == []  # and the job text is not fetched for nothing
    tracker.close()


@pytest.mark.unit
async def test_the_job_text_is_fetched_once_for_the_skills_filter_and_the_tailor(run, job_text):
    tailor = FakeTailor(tailoring.JobResume(Path('x.pdf'), 'tailored'))
    await run([R('Applied')], jobs=1, tailor=tailor, preferences=_prefs(roles=['python']))
    assert len(job_text) == 1 and len(tailor.calls) == 1


class FakePdf:
    page = object()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def render(self, markup, path):
        Path(path).write_bytes(b'%PDF-1.4 fake')


@pytest.mark.unit
async def test_the_tailor_opens_only_for_runs_that_apply_and_only_with_a_master_resume(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(tailoring, 'PdfRenderer', FakePdf)
    args = SimpleNamespace(preferences=tmp_path / 'preferences.json')
    async with AsyncExitStack() as stack:
        assert await job_search._open_tailor(stack, _prefs(), args, SEARCH) is None
        assert await job_search._open_tailor(stack, _prefs(tailor_resume=False), args, APPLY) is None
        assert capsys.readouterr().out == ''  # these are choices, so nothing is said
        assert await job_search._open_tailor(stack, _prefs(), args, DRY_RUN) is None
        assert 'will be sent as it is' in capsys.readouterr().out  # no master: the reason is given

        (tmp_path / 'resume_master.md').write_text(MASTER_TEXT, encoding='utf-8')
        opened = await job_search._open_tailor(stack, _prefs(), args, DRY_RUN)
        assert isinstance(opened, tailoring.ResumeTailor) and opened.folder == tmp_path / 'resumes'
        shown = capsys.readouterr().out
        assert 'reordered for each job' in shown and "keeps your resume's file name" in shown
        named = await job_search._open_tailor(stack, _prefs(resume=str(tmp_path / 'Dev_CV.docx')), args, DRY_RUN)
        assert named.filename == 'Dev_CV.pdf'  # the copies keep the name of your own resume

        (tmp_path / 'resume_master.md').write_text('no name or sections', encoding='utf-8')
        with pytest.raises(ValueError, match='needs'):
            await job_search._open_tailor(stack, _prefs(), args, APPLY)


@pytest.mark.unit
async def test_the_tailor_command_makes_the_resume_for_one_job_without_applying(monkeypatch, tmp_path, capsys):
    page = ('<h2 class="top-card-layout__title">Senior AI Engineer</h2><a class="topcard__org-name-link">Fulcrum</a>'
            f'<div class="show-more-less-html__markup">{JOB_TEXT} Docker is a plus.</div>')
    seen = []

    async def fake_fetch(_page, url, params=None):
        seen.append(url)
        return page

    monkeypatch.setattr(job_search, '_fetch', fake_fetch)
    monkeypatch.setattr(tailoring, 'PdfRenderer', FakePdf)
    (tmp_path / 'resume_master.md').write_text(MASTER_TEXT, encoding='utf-8')
    args = SimpleNamespace(preferences=tmp_path / 'preferences.json', job='https://www.linkedin.com/jobs/view/4484922562/')
    await job_search.preview_tailor(args)
    shown = capsys.readouterr().out
    assert seen == [job_search.GUEST_DETAIL.format('4484922562')]
    assert 'Senior AI Engineer @ Fulcrum' in shown and 'Docker' in shown and 'left out' in shown
    kept = tmp_path / 'resumes' / 'Fulcrum' / '4484922562' / 'Asha_Verma_Resume.pdf'  # no preferences: name from master
    assert str(kept) in shown and kept.exists()

    args.preferences.write_text('{"resume": "C:/cv/Dev_CV.docx"}', encoding='utf-8')
    await job_search.preview_tailor(args)  # the copy keeps the name of the resume in the preferences
    assert (tmp_path / 'resumes' / 'Fulcrum' / '4484922562' / 'Dev_CV.pdf').exists()
    args.preferences.write_text('not json', encoding='utf-8')
    await job_search.preview_tailor(args)  # unreadable preferences do not stop the preview
    capsys.readouterr()

    for bad, message in ((SimpleNamespace(preferences=args.preferences, job=None), 'job link or number'),
                         (SimpleNamespace(preferences=tmp_path / 'x' / 'p.json', job='123456'), 'does not exist')):
        with pytest.raises(ValueError, match=message):
            await job_search.preview_tailor(bad)
    page = ''
    with pytest.raises(ValueError, match='could not be read'):
        await job_search.preview_tailor(args)
