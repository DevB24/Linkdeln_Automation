import json
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from linkedin_scraper import easy_apply, job_export, job_search
from linkedin_scraper.company_size import CompanySizes
from linkedin_scraper.core.exceptions import RateLimitError
from linkedin_scraper.job_export import JobSheet, build_row, collect, parse_details, read_work_types
from linkedin_scraper.job_search import JobCard, JobPreferences

CRITERION = ('<li class="description__job-criteria-item"><h3 class="description__job-criteria-subheader"> {} </h3>'
             '<span class="description__job-criteria-text description__job-criteria-text--criteria"> {} </span></li>')
DETAIL = '''<html><body>
<div class="top-card-layout"><span class="num-applicants__caption"> Over 200 applicants </span>
<a data-tracking-control-name="public_jobs_apply-link-onsite" href="#">Apply</a></div>
<div class="description__text"><section class="show-more-less-html">
<div class="show-more-less-html__markup show-more-less-html__markup--clamp-after-5">
<p>Build <strong>LLM</strong> apps</p><ul><li>Python</li><li>AWS</li></ul>We offer:<br>Remote work<br>Good pay</div>
</section></div>
<ul class="description__job-criteria-list">''' + ''.join(CRITERION.format(*pair) for pair in (
    ('Seniority level', 'Mid-Senior level'), ('Employment type', 'Full-time'),
    ('Industries', 'Software Development'), ('Something else', 'ignored'))) + '</ul></body></html>'

COMPANY = 'https://www.linkedin.com/company/acme'


def card(number, posted='2026-10-29'):
    return JobCard(str(number), f'Job {number}', 'Acme', 'Pune', posted, COMPANY, 'ML | Pune')


def rows(*numbers):
    return [build_row(card(n), {'Description': f'text {n}'}, [], datetime(2026, 11, 3, 10, 30)) for n in numbers]


def quiet(_line):
    return None


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(job_search, '_polite', AsyncMock())


@pytest.mark.unit
def test_a_job_page_gives_its_description_criteria_applicants_and_how_to_apply():
    details = parse_details(DETAIL)
    assert details == {
        'Description': 'Build LLM apps\nPython\nAWS\nWe offer:\nRemote work\nGood pay',
        'Seniority Level': 'Mid-Senior level', 'Employment Type': 'Full-time',
        'Industries': 'Software Development', 'Applicants': 'Over 200 applicants', 'Easy Apply': 'Yes',
    }
    elsewhere = DETAIL.replace('public_jobs_apply-link-onsite', 'public_jobs_apply-link-offsite_contextual-sign-in-modal')
    assert parse_details(elsewhere)['Easy Apply'] == 'No'
    simple = DETAIL.replace('public_jobs_apply-link-onsite', 'public_jobs_apply-link-simple_onsite')
    assert parse_details(simple)['Easy Apply'] == 'Yes'  # a third marker seen on real pages
    assert 'Easy Apply' not in parse_details(DETAIL.replace('apply-link-onsite', 'something'))
    assert parse_details('') == {} and parse_details('  ') == {} and parse_details('<p>nothing here</p>') == {}


@pytest.mark.unit
def test_a_row_combines_the_search_card_and_the_job_page():
    row = build_row(card(11), parse_details(DETAIL), ['python', 'Docker'], datetime(2026, 11, 3, 10, 30))
    assert row['Job URL'] == 'https://www.linkedin.com/jobs/view/11/' and row['Company URL'] == COMPANY
    assert row['Posted'] == date(2026, 10, 29) and row['Date Found'] == datetime(2026, 11, 3, 10, 30)
    assert row['Matching Skills'] == 'python'  # only skills the job text really mentions
    assert (row['Title'], row['Company'], row['Location'], row['Found By']) == ('Job 11', 'Acme', 'Pune', 'ML | Pune')
    assert build_row(card(12, posted=''), {}, [], datetime(2026, 11, 3))['Posted'] is None


@pytest.mark.unit
def test_the_workbook_holds_every_column_with_clickable_links(tmp_path):
    sheet = JobSheet(tmp_path / 'jobs.xlsx')
    assert sheet.add(rows(1, 2)) == 2
    saved = sheet.save()
    assert saved == tmp_path / 'jobs.xlsx'
    jobs = load_workbook(saved)['Jobs']
    header = [cell.value for cell in jobs[1]]
    assert header == job_export.COLUMNS
    first = {name: cell for name, cell in zip(header, jobs[2])}
    assert first['Title'].value == 'Job 1' and first['Description'].value == 'text 1'
    assert first['Job URL'].hyperlink.target == 'https://www.linkedin.com/jobs/view/1/'
    assert first['Company URL'].hyperlink.target == COMPANY
    assert first['Posted'].value == datetime(2026, 10, 29) and first['Posted'].number_format == 'yyyy-mm-dd'
    assert first['Date Found'].number_format == 'yyyy-mm-dd hh:mm'
    assert jobs.freeze_panes == 'A2' and jobs.auto_filter.ref == f'A1:{get_column_letter(len(header))}3'


@pytest.mark.unit
def test_text_from_the_web_is_never_a_formula_and_always_fits_a_cell(tmp_path):
    hostile = rows(3)[0]
    hostile['Title'] = '=HYPERLINK("http://evil.example","click")'
    hostile['Company URL'] = 'javascript:alert(1)'
    hostile['Description'] = 'ok\x00\x08text' + 'y' * 40000
    sheet = JobSheet(tmp_path / 'jobs.xlsx')
    sheet.add([hostile])
    jobs = load_workbook(sheet.save())['Jobs']
    cells = {cell.column_letter: cell for cell in jobs[2]}
    columns = {name: get_column_letter(number) for number, name in enumerate(job_export.COLUMNS, start=1)}
    title, company_url, description = (cells[columns[name]] for name in ('Title', 'Company URL', 'Description'))
    assert title.data_type == 's' and title.value == '=HYPERLINK("http://evil.example","click")'
    assert company_url.hyperlink is None  # only LinkedIn links become clickable
    assert description.value.startswith('oktexty') and len(description.value) == job_export.CELL_LIMIT


@pytest.mark.unit
def test_running_again_adds_only_new_jobs_and_keeps_what_you_wrote(tmp_path):
    path = tmp_path / 'jobs.xlsx'
    first = JobSheet(path)
    first.add(rows(1, 2))
    first.save()
    workbook = load_workbook(path)
    jobs = workbook['Jobs']
    notes = len(job_export.COLUMNS) + 1
    jobs.cell(row=1, column=notes, value='My Notes')
    jobs.cell(row=2, column=notes, value='call on Monday')
    workbook.save(path)

    again = JobSheet(path)
    assert again.known_urls() == {'https://www.linkedin.com/jobs/view/1/', 'https://www.linkedin.com/jobs/view/2/'}
    assert again.add(rows(2, 3)) == 1  # job 2 is already listed
    again.save()
    values = list(load_workbook(path)['Jobs'].iter_rows(values_only=True))
    header = list(values[0])
    assert header[-1] == 'My Notes' and len(values) == 4
    assert [row[header.index('Title')] for row in values[1:]] == ['Job 1', 'Job 2', 'Job 3']
    assert values[1][header.index('My Notes')] == 'call on Monday'


@pytest.mark.unit
def test_a_file_open_in_excel_gets_a_timestamped_copy_instead(tmp_path, monkeypatch):
    path = tmp_path / 'jobs.xlsx'
    real_save = Workbook.save

    def locked(self, target):
        if Path(target) == path:
            raise PermissionError('open in Excel')
        return real_save(self, target)

    monkeypatch.setattr(Workbook, 'save', locked)
    sheet = JobSheet(path)
    sheet.add(rows(1))
    saved = sheet.save()
    assert saved != path and saved.parent == tmp_path and saved.name.startswith('jobs_') and saved.exists()
    assert not path.exists()


@pytest.mark.unit
def test_a_file_that_is_not_a_job_list_is_refused_not_overwritten(tmp_path):
    other = tmp_path / 'other.xlsx'
    workbook = Workbook()
    workbook.active.append(['Name', 'Age'])
    workbook.save(other)
    with pytest.raises(ValueError, match='not a job list'):
        JobSheet(other)
    broken = tmp_path / 'broken.xlsx'
    broken.write_bytes(b'this is not a zip file')
    with pytest.raises(ValueError, match='cannot be read'):
        JobSheet(broken)
    assert broken.read_bytes() == b'this is not a zip file'


def fake_search(monkeypatch, found, pages=None):
    """Replace the network: `found` cards from the search, DETAIL for every job page."""
    calls = {'search': [], 'detail': []}

    async def find(page, preferences, **options):
        calls['search'].append(options)
        for item in found:
            yield item
        if pages is not None:
            raise pages

    async def fetch(page, url, params=None):
        calls['detail'].append(url)
        return DETAIL

    monkeypatch.setattr(job_search, 'find_jobs', find)
    monkeypatch.setattr(job_search, '_fetch', fetch)
    return calls


PREFERENCES = JobPreferences(designations=['ML'], locations=['Pune'], roles=['python'])


@pytest.mark.unit
async def test_collect_skips_listed_jobs_stops_at_the_limit_and_reads_each_job_page(monkeypatch):
    calls = fake_search(monkeypatch, [card(n) for n in range(1, 8)])
    found, known = [], {'https://www.linkedin.com/jobs/view/2/'}
    await collect(MagicMock(), PREFERENCES, found, known, days=7, pages=2, max_jobs=3, say=quiet)
    assert [row['Title'] for row in found] == ['Job 1', 'Job 3', 'Job 4']  # job 2 was already listed
    assert calls['search'] == [{'easy_apply': False, 'pages': 2, 'days': 7}]
    assert len(calls['detail']) == 3 and found[0]['Matching Skills'] == 'python' and found[0]['Easy Apply'] == 'Yes'


@pytest.mark.unit
async def test_collect_without_details_never_opens_job_pages(monkeypatch):
    calls = fake_search(monkeypatch, [card(1)])
    found = []
    await collect(MagicMock(), PREFERENCES, found, set(), details=False, easy_apply_only=True, say=quiet)
    assert calls['detail'] == [] and 'Description' not in found[0]
    assert found[0]['Easy Apply'] == 'Yes' and calls['search'][0]['easy_apply'] is True  # the filter itself proves it


@pytest.mark.unit
async def test_a_rate_limit_keeps_the_jobs_found_before_it(monkeypatch):
    fake_search(monkeypatch, [card(1), card(2)], pages=RateLimitError('LinkedIn is limiting requests.', 3600))
    found = []
    with pytest.raises(RateLimitError):
        await collect(MagicMock(), PREFERENCES, found, set(), say=quiet)
    assert [row['Title'] for row in found] == ['Job 1', 'Job 2']


class FakeBrowser:
    def __init__(self, **_options):
        self.page = MagicMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


@pytest.fixture
def saved_preferences(tmp_path, monkeypatch):
    monkeypatch.setattr(job_export, 'BrowserManager', FakeBrowser)
    path = tmp_path / 'preferences.json'
    path.write_text(json.dumps(asdict(PREFERENCES)), encoding='utf-8')
    return path


@pytest.mark.unit
def test_the_script_saves_a_workbook_and_a_second_run_adds_nothing(tmp_path, monkeypatch, saved_preferences, capsys):
    fake_search(monkeypatch, [card(1), card(2), card(3)])
    out = tmp_path / 'out' / 'jobs.xlsx'
    arguments = ['--preferences', str(saved_preferences), '--output', str(out)]
    assert job_export.main(arguments) == 0
    shown = capsys.readouterr().out
    assert 'Added 3 new job(s)' in shown and 'Work Type is blank' in shown
    assert len(list(load_workbook(out)['Jobs'].iter_rows(values_only=True))) == 4  # the header and 3 jobs

    assert job_export.main(arguments) == 0
    assert 'No new jobs to add' in capsys.readouterr().out
    assert len(list(load_workbook(out)['Jobs'].iter_rows(values_only=True))) == 4


@pytest.mark.unit
def test_a_rate_limit_still_saves_what_was_found_and_says_so(tmp_path, monkeypatch, saved_preferences, capsys):
    fake_search(monkeypatch, [card(1), card(2)], pages=RateLimitError('LinkedIn is limiting requests.', 3600))
    out = tmp_path / 'jobs.xlsx'
    assert job_export.main(['--preferences', str(saved_preferences), '--output', str(out)]) == 0
    shown = capsys.readouterr().out
    assert 'The search stopped early: LinkedIn is limiting requests.' in shown and 'Added 2 new job(s)' in shown
    assert len(list(load_workbook(out)['Jobs'].iter_rows(values_only=True))) == 3


@pytest.mark.unit
def test_the_script_explains_a_missing_preferences_file_and_rejects_bad_options(tmp_path, capsys):
    assert job_export.main(['--preferences', str(tmp_path / 'none.json'), '--output', str(tmp_path / 'j.xlsx')]) == 2
    assert 'job_search setup' in capsys.readouterr().out
    for bad in (['--max-jobs', '0'], ['--days', '400'], ['--output', 'jobs.csv'], ['--pages', '11'],
                ['--max-companies', '0']):
        with pytest.raises(SystemExit):
            job_export.main(bad)


@pytest.mark.unit
def test_an_older_sheet_gets_the_size_columns_next_to_the_company_and_keeps_yours(tmp_path):
    older = [name for name in job_export.COLUMNS if name not in ('Company Size', 'Associated Members')]
    path = tmp_path / 'jobs.xlsx'
    book = Workbook()
    book.active.title = 'Jobs'
    book.active.append(older + ['My Notes'])
    values = {'Title': 'Job 1', 'Company': 'Acme', 'Job URL': 'https://www.linkedin.com/jobs/view/1/'}
    book.active.append([values.get(name) for name in older] + ['call on Monday'])
    book.save(path)

    sheet = JobSheet(path)
    assert sheet.columns == job_export.COLUMNS + ['My Notes']
    sizes = CompanySizes(tmp_path / 'companies.json')
    sizes.remember(' ACME ', '51-200 employees', 87)
    assert sheet.fill_company_sizes(sizes) == 1 and sheet.fill_company_sizes(sizes) == 0  # then there is nothing to do
    stored = list(load_workbook(sheet.save())['Jobs'].iter_rows(values_only=True))
    first = dict(zip(stored[0], stored[1]))
    assert list(stored[0]) == job_export.COLUMNS + ['My Notes']
    assert (first['Company Size'], first['Associated Members'], first['My Notes']) == (
        '51-200 employees', 87, 'call on Monday')
    assert JobSheet(tmp_path / 'new.xlsx').columns == job_export.COLUMNS


@pytest.mark.unit
def test_company_sizes_are_read_for_every_job_in_the_sheet_and_filled_in(tmp_path, monkeypatch, saved_preferences,
                                                                        capsys):
    out = tmp_path / 'jobs.xlsx'
    arguments = ['--preferences', str(saved_preferences), '--output', str(out)]
    fake_search(monkeypatch, [card(1), card(2)])
    assert job_export.main(arguments) == 0
    assert 'blank for companies not read yet' in capsys.readouterr().out  # told how to fill them in

    calls = []

    async def reads_acme(session, targets, sizes, limit, headless=False, non_interactive=False):
        calls.append((list(targets), limit, headless, non_interactive))
        sizes.remember('Acme', '11-50 employees', 24)
        sizes.save()
        return 1

    monkeypatch.setattr(job_search, 'look_up_company_sizes', reads_acme)
    fake_search(monkeypatch, [])  # nothing new this time
    assert job_export.main([*arguments, '--company-sizes', '--max-companies', '4']) == 0
    shown = capsys.readouterr().out
    assert 'Read the size of 1 company.' in shown and 'Filled in the company size of 2 job(s).' in shown
    assert 'No new jobs' not in shown and 'blank for companies not read yet' not in shown
    assert calls == [([('Acme', 'https://www.linkedin.com/jobs/view/1/'), ('Acme', 'https://www.linkedin.com/jobs/view/2/')],
                      4, True, True)]
    stored = list(load_workbook(out)['Jobs'].iter_rows(values_only=True))
    header = list(stored[0])
    assert [(row[header.index('Company Size')], row[header.index('Associated Members')]) for row in stored[1:]] == [
        ('11-50 employees', 24)] * 2

    async def refused(*_args, **_kwargs):
        raise ValueError('Provide a valid session or local LINKEDIN_EMAIL/LINKEDIN_PASSWORD.')

    monkeypatch.setattr(job_search, 'look_up_company_sizes', refused)
    assert job_export.main([*arguments, '--company-sizes']) == 0
    shown = capsys.readouterr().out
    assert 'Company sizes were not read: Provide a valid session' in shown and 'No new jobs to add' in shown


@pytest.mark.unit
async def test_work_types_are_read_from_each_job_page_and_unwanted_ones_left_out(monkeypatch):
    monkeypatch.setattr(easy_apply, 'check_access', AsyncMock())
    monkeypatch.setattr(job_search, 'job_work_type', AsyncMock(side_effect=['remote', 'hybrid', '']))
    page = MagicMock()
    page.goto = AsyncMock()
    found = [{'Job URL': f'u{n}', 'Title': f'Job {n}', 'Company': 'Acme'} for n in (1, 2, 3)]
    said = []
    await read_work_types(page, found, ['remote', 'onsite'], said.append)
    assert [row['Title'] for row in found] == ['Job 1', 'Job 3']
    assert [row['Work Type'] for row in found] == ['Remote', '']  # a job that shows none is kept
    assert said == ['Left out Job 2 @ Acme: it is Hybrid']
