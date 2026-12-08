import builtins
import json
from dataclasses import asdict

import pytest

from linkedin_scraper import job_search
from linkedin_scraper.job_search import APPLY, JobPreferences, remember_facts


@pytest.mark.unit
def test_earlier_typed_answers_become_facts_once():
    preferences = JobPreferences(designations=['ML'], locations=['Pune'])
    preferences.answers = {
        'What is your Current CTC (in LPA).?': '1200000', 'Current CTC?': '12', 'Expected CTC?': '16',
        'Notice period?': '30', 'Are you currently serving your notice period in days.?': '30',
    }
    added = remember_facts(preferences)
    assert sorted(item.split('=')[0] for item in added) == [
        'current_ctc_lpa', 'expected_ctc_lpa', 'notice_period_days', 'pay_unit']
    assert remember_facts(preferences) == []  # nothing new the second time
    preferences.facts['current_ctc_lpa'] = 13.0
    assert remember_facts(preferences) == [] and preferences.facts['current_ctc_lpa'] == 13.0  # yours wins


@pytest.mark.unit
def test_facts_in_the_preferences_file_are_validated():
    base = dict(designations=['ML'], locations=['Pune'])
    JobPreferences(**base, facts={'current_ctc_lpa': 12, 'relocate': False, 'city': 'Pune'})
    for bad in ({'salary': 12}, {'notice_period_days': 'soon'}, {'relocate': 'maybe'}):
        with pytest.raises(ValueError):
            JobPreferences(**base, facts=bad)


@pytest.mark.unit
def test_an_apply_run_never_prompts_even_with_a_person_at_the_keyboard(monkeypatch, tmp_path):
    resume = tmp_path / 'cv.pdf'
    resume.write_bytes(b'%PDF-1.4')
    saved = tmp_path / 'preferences.json'
    saved.write_text(json.dumps(asdict(JobPreferences(designations=['ML'], locations=['Pune'], resume=str(resume)))))
    monkeypatch.setattr(builtins, 'input', lambda *_args: pytest.fail('a run must not ask anything'))
    monkeypatch.setattr(job_search.sys, 'stdin', type('Terminal', (), {'isatty': lambda self: True})())
    monkeypatch.setattr(job_search, 'load_profile', lambda _preferences: None)
    started = []

    async def fake_run(preferences, args, tracker, mode, profile=None, cards=None, follow_up=False):
        started.append((mode, args.non_interactive, cards, follow_up))

    monkeypatch.setattr(job_search, 'run', fake_run)
    code = job_search.main(['search', '--apply', '--preferences', str(saved), '--tracker', str(tmp_path / 't.sqlite3')])
    assert code == 0 and started == [(APPLY, False, None, True)]  # questions are only asked once the run is over


@pytest.mark.unit
def test_answers_apply_sends_only_the_held_jobs_that_are_answered_now(monkeypatch, tmp_path):
    resume = tmp_path / 'cv.pdf'
    resume.write_bytes(b'%PDF-1.4')
    saved = tmp_path / 'preferences.json'
    saved.write_text(json.dumps(asdict(JobPreferences(designations=['ML'], locations=['Pune'], resume=str(resume)))))
    tracker = job_search.ApplicationTracker(tmp_path / 't.sqlite3')
    tracker.record('https://www.linkedin.com/jobs/view/7/', 'ML Engineer @ Acme', 'Needs review',
                   'Needs your answer: Notice period')
    tracker.close()
    monkeypatch.setattr(job_search, 'load_profile', lambda _preferences: None)
    started = []

    async def fake_run(preferences, args, tracker, mode, profile=None, cards=None, follow_up=False):
        started.append((mode, cards))

    monkeypatch.setattr(job_search, 'run', fake_run)
    common = ['--preferences', str(saved), '--tracker', str(tmp_path / 't.sqlite3')]
    assert job_search.main(['answers', *common]) == 0 and started == []  # without --apply it only saves answers
    assert job_search.main(['answers', '--dry-run', *common]) == 0
    assert started == [(job_search.DRY_RUN, [job_search.JobCard('7', 'ML Engineer', 'Acme', '')])]


@pytest.mark.unit
@pytest.mark.parametrize(('saved_tailoring', 'options', 'action'), [
    (True, ['--resume-mode', 'original'], '--apply'),
    (False, ['--resume-mode', 'tailored'], '--dry-run'),
    (True, ['--no-tailor'], '--apply'),
])
def test_resume_mode_overrides_the_saved_choice_for_one_run(monkeypatch, tmp_path, saved_tailoring, options, action):
    resume = tmp_path / 'cv.pdf'
    resume.write_bytes(b'%PDF-1.4')
    saved = tmp_path / 'preferences.json'
    saved.write_text(json.dumps(asdict(JobPreferences(
        designations=['ML'], locations=['Pune'], resume=str(resume), tailor_resume=saved_tailoring,
        answers={'Current CTC?': '12'}))))
    monkeypatch.setattr(job_search, 'load_profile', lambda _preferences: None)
    selected = []

    async def fake_run(preferences, args, tracker, mode, profile=None, **_kwargs):
        selected.append((preferences.tailor_resume, preferences.resume))

    monkeypatch.setattr(job_search, 'run', fake_run)
    common = ['search', action, '--non-interactive', '--preferences', str(saved),
              '--tracker', str(tmp_path / 't.sqlite3')]
    assert job_search.main([*common, *options]) == 0
    assert job_search.main(common) == 0
    assert selected == [(not saved_tailoring, str(resume.resolve())), (saved_tailoring, str(resume.resolve()))]
    on_disk = json.loads(saved.read_text(encoding='utf-8'))
    assert 'current_ctc_lpa' in on_disk['facts'] and on_disk['tailor_resume'] is saved_tailoring


@pytest.mark.unit
def test_days_and_max_options_apply_to_one_run_and_are_never_saved(monkeypatch, tmp_path, capsys):
    resume = tmp_path / 'cv.pdf'
    resume.write_bytes(b'%PDF-1.4')
    saved = tmp_path / 'preferences.json'
    # a typed pay answer becomes a fact, which makes the run save the preferences file
    saved.write_text(json.dumps(asdict(JobPreferences(
        designations=['ML'], locations=['Pune'], resume=str(resume), answers={'Current CTC?': '12'}))))
    monkeypatch.setattr(job_search, 'load_profile', lambda _preferences: None)
    started = []

    async def fake_run(preferences, args, tracker, mode, profile=None, **_kwargs):
        started.append((preferences.posted_within_days, preferences.max_applications))

    monkeypatch.setattr(job_search, 'run', fake_run)
    common = ['--preferences', str(saved), '--tracker', str(tmp_path / 't.sqlite3')]
    assert job_search.main(['search', '--apply', '--days', '3', '--max', '2', *common]) == 0
    assert job_search.main(['search', '--apply', *common]) == 0
    assert started == [(3, 2), (None, 5)]  # the second run does not remember the first one's options
    on_disk = json.loads(saved.read_text(encoding='utf-8'))
    assert 'current_ctc_lpa' in on_disk['facts']  # the file was saved...
    assert on_disk['posted_within_days'] is None and on_disk['max_applications'] == 5  # ...without the options
    for bad in ('0', '366', 'soon', '-2'):
        with pytest.raises(SystemExit):
            job_search.main(['search', '--days', bad, *common])
    assert "not a whole number of days from 1 to 365" in capsys.readouterr().err


@pytest.mark.unit
def test_company_member_options_apply_to_one_run_and_are_never_saved(monkeypatch, tmp_path, capsys):
    resume = tmp_path / 'cv.pdf'
    resume.write_bytes(b'%PDF-1.4')
    saved = tmp_path / 'preferences.json'
    saved.write_text(json.dumps(asdict(JobPreferences(
        designations=['ML'], locations=['Pune'], resume=str(resume), min_company_members=10))))
    monkeypatch.setattr(job_search, 'load_profile', lambda _preferences: None)
    started = []

    async def fake_run(preferences, args, tracker, mode, profile=None, **_kwargs):
        started.append((preferences.min_company_members, preferences.max_company_members))

    monkeypatch.setattr(job_search, 'run', fake_run)
    common = ['--preferences', str(saved), '--tracker', str(tmp_path / 't.sqlite3')]
    assert job_search.main(['search', '--apply', '--max-company-members', '1,000', *common]) == 0
    assert job_search.main(['search', '--apply', '--min-company-members', '50', *common]) == 0
    assert job_search.main(['search', '--apply', *common]) == 0
    assert started == [(10, 1000), (50, None), (10, None)]  # saved limits are used unless the run gives its own
    assert json.loads(saved.read_text(encoding='utf-8'))['max_company_members'] is None
    with pytest.raises(SystemExit):
        job_search.main(['search', '--min-company-members', '-5', *common])
    assert 'not a whole number of 0 or more' in capsys.readouterr().err


@pytest.mark.unit
async def test_the_run_says_which_posting_period_it_covers(monkeypatch, tmp_path, capsys):
    from types import SimpleNamespace

    async def fake_search(*_args, **_kwargs):
        return job_search.RunSummary()

    monkeypatch.setattr(job_search, 'search_and_apply', fake_search)
    monkeypatch.setattr(job_search, '_sign_in', lambda *_a: _async_value(object()))

    class FakeBrowser:
        def __init__(self, **_kwargs):
            self.page = object()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(job_search, 'BrowserManager', FakeBrowser)
    args = SimpleNamespace(preferences=tmp_path / 'p.json', resume_mode=None, headless=True, retry=False,
                           session=tmp_path / 's.json')
    for days, expected in ((None, ''), (1, 'last 1 day are'), (7, 'last 7 days are')):
        prefs = JobPreferences(designations=['ML'], locations=['Pune'], posted_within_days=days)
        await job_search.run(prefs, args, object(), job_search.SEARCH)
        shown = capsys.readouterr().out
        assert (expected in shown) if expected else ('posted in the last' not in shown), shown


async def _async_value(value):
    return value


@pytest.mark.unit
def test_dry_run_apply_command_keeps_the_chosen_resume_mode(capsys):
    job_search._report(job_search.RunSummary(), job_search.DRY_RUN, resume_mode='original')
    assert 'search --apply --resume-mode original' in capsys.readouterr().out


@pytest.mark.unit
def test_unanswered_questions_are_listed_with_how_to_answer_them(capsys):
    summary = job_search.RunSummary(
        counts={'Needs review': 1}, unanswered=['Have you integrated Azure OpenAI services into a live application?'])
    job_search._report(summary, APPLY)
    shown = capsys.readouterr().out
    assert '- Have you integrated Azure OpenAI services into a live application?' in shown
    assert 'nothing is asked or guessed' in shown
    assert '"answers"' in shown and '"extra_skills"' in shown and '--retry' in shown
    assert 'in a terminal' not in shown


@pytest.mark.unit
def test_questions_left_by_a_run_are_answered_afterwards_and_saved(tmp_path):
    from linkedin_scraper.easy_apply import Question
    saved = tmp_path / 'preferences.json'
    saved.write_text(json.dumps(asdict(JobPreferences(designations=['ML'], locations=['Pune'],
                                                      answers={'Current CTC': '12'}))))
    pending = job_search.PendingQuestions(tmp_path / 'pending_questions.json')
    pending.add([Question('Current CTC'), Question('Notice period', ['Immediate', '1 month']),
                 Question('Willing to relocate?', ['Yes', 'No']), Question('Expected CTC')], 'Job 1')
    replies = iter(['3 months', '1 MONTH', '', '16'])  # not an option (asked again), then a fit, a skip, a typed box
    answered = job_search.answer_pending(saved, pending, ask=lambda _prompt: next(replies), say=lambda _line: None)
    assert answered == 2
    assert json.loads(saved.read_text(encoding='utf-8'))['answers'] == {
        'Current CTC': '12', 'Notice period': '1 month', 'Expected CTC': '16'}
    # already answered and skipped questions are handled; the skipped one stays for later, also on disk
    again = job_search.PendingQuestions(tmp_path / 'pending_questions.json')
    assert [item['question'] for item in again.questions()] == ['Willing to relocate?']
