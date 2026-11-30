from datetime import datetime
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from linkedin_scraper import job_report, job_search
from linkedin_scraper.company_size import CompanySizes
from linkedin_scraper.job_report import build_row, split_notes, write_report
from linkedin_scraper.job_search import ApplicationTracker

URL = 'https://www.linkedin.com/jobs/view/{}/'
STAMP = '2026-11-05T04:33:25.303713+00:00'
ASKED = 'Needs your answer: What is your English level? | Notice period in days?'
TAILORED = ('Resume tailored to this job (resumes/eInfochips (An Arrow Company)/4474694602/Dev_Bhatt_ML_Resume.pdf); '
            'emphasised: AWS, NLP; asked for but not on your resume, so left out: Kafka, PySpark')
CLAIMS = ('From your resume and saved facts: How many years of work experience do you have with Python? = 5; '
          'Do you have hands-on experience building RAG systems? = Yes')


def entry(number, status, detail='', label=None, updated=STAMP):
    return URL.format(number), label or f'Job {number} @ Acme', status, detail, updated


def local(stamp):
    return datetime.fromisoformat(stamp).astimezone().replace(tzinfo=None, microsecond=0)


@pytest.mark.unit
def test_the_notes_the_tracker_joined_are_split_back_into_their_parts():
    assert split_notes(' | '.join([ASKED, TAILORED, CLAIMS])) == {'reason': ASKED, 'resume': TAILORED, 'claims': CLAIMS}
    own = 'Your own resume was sent: nothing in it matches this job text.'
    assert split_notes(f'Form complete; not submitted (dry run). | {own}') == {
        'reason': 'Form complete; not submitted (dry run).', 'resume': own, 'claims': ''}
    assert split_notes('') == {'reason': '', 'resume': '', 'claims': ''}


@pytest.mark.unit
def test_a_row_has_the_title_company_questions_resume_and_answers_in_their_own_columns():
    row = build_row(URL.format(1), 'Senior Data Engineer @ eInfochips (An Arrow Company)', 'Needs review',
                    ' | '.join([ASKED, TAILORED, CLAIMS]), STAMP)
    assert row == {
        'Status': 'Needs review', 'Title': 'Senior Data Engineer', 'Company': 'eInfochips (An Arrow Company)',
        'Job URL': URL.format(1), 'Updated': local(STAMP),
        'Needs Your Answer': 'What is your English level?\nNotice period in days?', 'Notes': '',
        'Resume Used': 'resumes/eInfochips (An Arrow Company)/4474694602/Dev_Bhatt_ML_Resume.pdf',
        'Skills Emphasised': 'AWS, NLP', 'Skills Left Out': 'Kafka, PySpark',
        'Answers From Resume And Facts': 'How many years of work experience do you have with Python? = 5\n'
                                         'Do you have hands-on experience building RAG systems? = Yes',
    }


@pytest.mark.unit
def test_other_statuses_keep_their_reason_and_missing_parts_stay_empty():
    skipped = build_row(URL.format(2), 'Snowflake Architect @ Sigma Solve, Inc.', 'Skipped',
                        'This job is hybrid; your preferences allow onsite, remote.', STAMP)
    assert (skipped['Status'], skipped['Notes'], skipped['Resume Used']) == (
        'Skipped', 'This job is hybrid; your preferences allow onsite, remote.', '')
    failed = build_row(URL.format(3), 'ML Engineer @ Acme', 'Needs review: job detail page did not load.', '', STAMP)
    assert (failed['Status'], failed['Notes'], failed['Needs Your Answer']) == (
        'Needs review', 'job detail page did not load.', '')  # a reason can ride on the status itself
    own = build_row(URL.format(4), 'ML Engineer @ Acme', 'Applied',
                    'Your own resume was sent: nothing in it matches this job text.', STAMP)
    assert own['Resume Used'] == 'Your own resume: nothing in it matches this job text.'
    assert own['Skills Emphasised'] == own['Skills Left Out'] == ''
    old = build_row(URL.format(5), 'AIML Engineer @ TCS', 'Ready to submit',
                    'Form complete; not submitted (dry run). | Resume tailored to this job (Dev_Bhatt_Resume_TCS_5.pdf); '
                    'emphasised: AI Agents', STAMP)
    assert (old['Resume Used'], old['Skills Emphasised'], old['Skills Left Out']) == (
        'Dev_Bhatt_Resume_TCS_5.pdf', 'AI Agents', '')  # the earlier file naming reads too
    found = build_row(URL.format(6), 'Backend Engineer', 'Found', 'Pune, Maharashtra, India', STAMP)
    assert (found['Title'], found['Company'], found['Notes']) == ('Backend Engineer', '', 'Pune, Maharashtra, India')
    both = build_row(URL.format(7), 'Role @ Co @ Team', 'Applied', '', 'not a time')
    assert (both['Title'], both['Company'], both['Updated']) == ('Role @ Co', 'Team', None)


@pytest.mark.unit
def test_the_sheet_lists_every_job_grouped_by_status_with_links_and_colours(tmp_path):
    entries = [
        entry(1, 'Found', 'Pune', updated='2026-11-03T12:00:00+00:00'),
        entry(2, 'Applied', TAILORED, updated='2026-11-05T01:00:00+00:00'),
        entry(3, 'Needs review', ASKED, updated='2026-11-05T02:00:00+00:00'),
        entry(4, 'Applied', '', updated='2026-11-05T03:00:00+00:00'),
        entry(5, 'Submission uncertain', 'No confirmation appeared.', updated='2026-11-04T00:00:00+00:00'),
        entry(6, 'Skipped: external'),
        entry(7, 'Ready to submit', 'Form complete; not submitted (dry run).'),
        entry(8, 'Something new'),
    ]
    saved = write_report(entries, tmp_path / 'applications.xlsx')
    book = load_workbook(saved)
    assert saved == tmp_path / 'applications.xlsx' and book.sheetnames == ['Applications', 'Questions']
    sheet = book['Applications']
    assert [cell.value for cell in sheet[1]] == job_report.COLUMNS
    assert [(row[0].value, row[1].value) for row in sheet.iter_rows(min_row=2)] == [
        ('Submission uncertain', 'Job 5'), ('Applied', 'Job 4'), ('Applied', 'Job 2'), ('Needs review', 'Job 3'),
        ('Ready to submit', 'Job 7'), ('Skipped', 'Job 6'), ('Found', 'Job 1'), ('Something new', 'Job 8'),
    ]  # what needs checking first; newest first within a status; an unknown status last
    first = sheet[2]
    link, updated = job_report.COLUMNS.index('Job URL'), job_report.COLUMNS.index('Updated')
    assert first[0].fill.start_color.rgb.endswith('FFC7CE') and sheet.cell(row=9, column=1).fill.fill_type is None
    assert first[link].hyperlink.target == URL.format(5)
    assert first[updated].number_format == 'yyyy-mm-dd hh:mm'
    assert first[updated].value == local('2026-11-04T00:00:00+00:00')
    last_column = get_column_letter(len(job_report.COLUMNS))
    assert sheet.freeze_panes == 'A2' and sheet.auto_filter.ref == f'A1:{last_column}{len(entries) + 1}'


@pytest.mark.unit
def test_the_questions_sheet_counts_how_many_jobs_asked_each_question_most_asked_first(tmp_path):
    entries = [
        entry(1, 'Needs review', 'Needs your answer: English level? | Notice period?'),
        entry(2, 'Needs review', 'Needs your answer: English level?'),
        entry(3, 'Needs review', 'Needs your answer: English level? | English level? | Notice period?'),
        entry(4, 'Needs review', 'Needs your answer: Shift timing?'),
        entry(5, 'Applied', 'Needs your answer: Answered since?'),
    ]
    sheet = load_workbook(write_report(entries, tmp_path / 'applications.xlsx'))['Questions']
    assert [tuple(cell.value for cell in row) for row in sheet.iter_rows()] == [
        ('Question', 'Jobs Asking', 'Job URL'), ('English level?', 3, URL.format(1)),
        ('Notice period?', 2, URL.format(1)), ('Shift timing?', 1, URL.format(4)),
    ]
    assert sheet['C2'].hyperlink.target == URL.format(1)
    empty = load_workbook(write_report([entry(1, 'Applied')], tmp_path / 'none.xlsx'))['Questions']
    assert [cell.value for cell in empty[1]] == job_report.QUESTION_COLUMNS and empty.max_row == 1


@pytest.mark.unit
def test_rebuilding_updates_statuses_and_keeps_your_columns_and_rows(tmp_path):
    path = tmp_path / 'applications.xlsx'
    write_report([entry(1, 'Needs review', ASKED), entry(2, 'Applied')], path)
    book = load_workbook(path)
    sheet = book['Applications']
    notes = len(job_report.COLUMNS) + 1
    sheet.cell(row=1, column=notes, value='My Notes')
    row_of_job_1 = next(n for n in (2, 3) if sheet.cell(row=n, column=job_report.COLUMNS.index('Job URL') + 1).value == URL.format(1))
    sheet.cell(row=row_of_job_1, column=notes, value='call on Monday')
    sheet.append([None, 'My own row'])  # no job link
    book.save(path)

    # job 1 has since been applied to, job 2 is no longer in the tracker, job 3 is new
    write_report([entry(1, 'Applied'), entry(3, 'Found', 'Pune')], path)
    values = list(load_workbook(path)['Applications'].iter_rows(values_only=True))
    header = list(values[0])
    assert header[:len(job_report.COLUMNS)] == job_report.COLUMNS and header[-1] == 'My Notes'
    by_link = {row[header.index('Job URL')]: row for row in values[1:] if row[header.index('Job URL')]}
    job_1 = by_link[URL.format(1)]
    assert job_1[0] == 'Applied' and job_1[header.index('My Notes')] == 'call on Monday'
    assert not job_1[header.index('Needs Your Answer')]  # what it needed is no longer asked
    assert set(by_link) == {URL.format(n) for n in (1, 2, 3)}
    assert [row[1] for row in values[1:]][-1] == 'My own row'


@pytest.mark.unit
def test_text_from_job_pages_is_never_a_formula(tmp_path):
    hostile = entry(1, 'Applied', label='=HYPERLINK("http://evil.example","x") @ =cmd|calc')
    sheet = load_workbook(write_report([hostile], tmp_path / 'applications.xlsx'))['Applications']
    assert sheet['B2'].data_type == 's' and sheet['B2'].value.startswith('=HYPERLINK(')
    assert sheet['C2'].data_type == 's' and sheet['C2'].value == '=cmd|calc'


@pytest.mark.unit
def test_a_sheet_open_in_excel_gets_a_timestamped_copy_instead(tmp_path, monkeypatch):
    path = tmp_path / 'applications.xlsx'
    real_save = Workbook.save

    def locked(self, target):
        if Path(target) == path:
            raise PermissionError('open in Excel')
        return real_save(self, target)

    monkeypatch.setattr(Workbook, 'save', locked)
    saved = write_report([entry(1, 'Applied')], path)
    assert saved != path and saved.parent == tmp_path and saved.name.startswith('applications_')
    assert saved.exists() and not path.exists()


@pytest.mark.unit
def test_a_file_that_is_not_an_applications_sheet_is_refused_not_overwritten(tmp_path):
    other = tmp_path / 'other.xlsx'
    book = Workbook()
    book.active.append(['Name', 'Age'])
    book.save(other)
    before = other.read_bytes()
    with pytest.raises(ValueError, match='not an applications sheet'):
        write_report([entry(1, 'Applied')], other)
    broken = tmp_path / 'broken.xlsx'
    broken.write_bytes(b'this is not a zip file')
    with pytest.raises(ValueError, match='cannot be read'):
        write_report([entry(1, 'Applied')], broken)
    assert other.read_bytes() == before and broken.read_bytes() == b'this is not a zip file'


@pytest.mark.unit
def test_the_report_command_writes_the_sheet_beside_the_tracker_and_status_points_to_it(tmp_path, capsys):
    tracker_path = tmp_path / 'applications.sqlite3'
    tracker = ApplicationTracker(tracker_path)
    tracker.record(URL.format(1), 'Job 1 @ Acme', 'Applied', TAILORED)
    tracker.record(URL.format(2), 'Job 2 @ Acme', 'Needs review', 'Needs your answer: English level?')
    tracker.close()

    assert job_search.main(['report', '--tracker', str(tracker_path)]) == 0
    shown = capsys.readouterr().out
    assert f"Saved 2 jobs to {tmp_path / 'applications.xlsx'}" in shown and 'Applied 1, Needs review 1' in shown
    sheet = load_workbook(tmp_path / 'applications.xlsx')['Applications']
    assert [row[0].value for row in sheet.iter_rows(min_row=2)] == ['Applied', 'Needs review']

    assert job_search.main(['status', '--tracker', str(tracker_path)]) == 0
    assert 'job_search report' in capsys.readouterr().out


@pytest.mark.unit
def test_the_report_of_an_empty_tracker_says_so_and_writes_nothing(tmp_path, capsys):
    assert job_search.main(['report', '--tracker', str(tmp_path / 'applications.sqlite3')]) == 0
    assert 'no jobs yet' in capsys.readouterr().out and not (tmp_path / 'applications.xlsx').exists()


@pytest.mark.unit
def test_the_sheet_shows_the_size_of_each_company_that_has_been_read(tmp_path):
    sizes = CompanySizes(tmp_path / 'companies.json')
    sizes.remember('Acme', '11-50 employees', 1234)
    sizes.remember('Beta', '', 7)
    entries = [entry(1, 'Applied', label='Job 1 @ Acme'), entry(2, 'Applied', label='Job 2 @ ACME'),
               entry(3, 'Applied', label='Job 3 @ Other Co'), entry(4, 'Applied', label='Job 4 @ Beta')]
    sheet = load_workbook(write_report(entries, tmp_path / 'applications.xlsx', sizes))['Applications']
    header = [cell.value for cell in sheet[1]]
    shown = {row[header.index('Title')]: (row[header.index('Company Size')], row[header.index('Associated Members')])
             for row in sheet.iter_rows(min_row=2, values_only=True)}
    assert shown == {'Job 1': ('11-50 employees', 1234), 'Job 2': ('11-50 employees', 1234),
                     'Job 3': (None, None), 'Job 4': (None, 7)}  # the same company under any capitals; unread stays blank
    assert header[header.index('Company') + 1:header.index('Company') + 3] == ['Company Size', 'Associated Members']
    plain = load_workbook(write_report(entries, tmp_path / 'plain.xlsx'))['Applications']  # no cache given
    assert {row[header.index('Company Size')] for row in plain.iter_rows(min_row=2, values_only=True)} == {None}


@pytest.mark.unit
def test_the_companies_to_look_up_are_listed_with_the_jobs_that_matter_most_first():
    entries = [entry(1, 'Found', label='A @ Foo'), entry(2, 'Applied', label='B @ Bar'),
               entry(3, 'Needs review', label='C @ Baz'), entry(4, 'Skipped', label='No company here')]
    assert job_report.lookup_targets(entries) == [('Bar', URL.format(2)), ('Baz', URL.format(3)), ('Foo', URL.format(1))]


@pytest.mark.unit
def test_report_with_company_sizes_reads_them_first_and_still_writes_the_sheet_when_that_fails(
        tmp_path, capsys, monkeypatch):
    tracker_path = tmp_path / 'applications.sqlite3'
    tracker = ApplicationTracker(tracker_path)
    tracker.record(URL.format(1), 'Job 1 @ Acme', 'Applied')
    tracker.record(URL.format(2), 'Job 2 @ Beta', 'Needs review', 'Needs your answer: English level?')
    tracker.close()
    common = ['--tracker', str(tracker_path), '--preferences', str(tmp_path / 'preferences.json')]
    assert job_search.main(['report', *common]) == 0
    assert 'blank for companies not read yet' in capsys.readouterr().out  # told how to fill them in

    calls = []

    async def reads_one(session, targets, sizes, limit, headless=False, non_interactive=False):
        calls.append((Path(session).name, list(targets), limit, non_interactive))
        sizes.remember('Acme', '51-200 employees', 87)
        sizes.save()
        return 1

    monkeypatch.setattr(job_search, 'look_up_company_sizes', reads_one)
    assert job_search.main(['report', '--company-sizes', '--max-companies', '5', *common]) == 0
    shown = capsys.readouterr().out
    assert 'Read the size of 1 company.' in shown and 'blank for companies not read yet' not in shown
    assert calls == [('linkedin_session.json', [('Acme', URL.format(1)), ('Beta', URL.format(2))], 5, False)]
    assert (tmp_path / 'companies.json').exists()
    sheet = load_workbook(tmp_path / 'applications.xlsx')['Applications']
    header = [cell.value for cell in sheet[1]]
    assert {row[header.index('Company')]: row[header.index('Associated Members')]
            for row in sheet.iter_rows(min_row=2, values_only=True)} == {'Acme': 87, 'Beta': None}

    async def refused(*_args, **_kwargs):
        raise ValueError('Provide a valid session or local LINKEDIN_EMAIL/LINKEDIN_PASSWORD.')

    monkeypatch.setattr(job_search, 'look_up_company_sizes', refused)
    assert job_search.main(['report', '--company-sizes', *common]) == 0
    shown = capsys.readouterr().out
    assert 'Company sizes were not read: Provide a valid session' in shown and 'Saved 2 jobs' in shown
    with pytest.raises(SystemExit):
        job_search.main(['report', '--max-companies', '0', *common])
