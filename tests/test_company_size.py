import json
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError, async_playwright

from linkedin_scraper import company_size, easy_apply
from linkedin_scraper.company_size import CompanySizes, look_up, parse_block, read_company_size
from linkedin_scraper.core.exceptions import AuthenticationError

BLOCK = ['MeeruAI', 'About the job', 'Build things.', 'About the company', 'MeeruAI', '5,770 followers', 'Follow',
         'Software Development', '\u2022', '11-50 employees', '\u2022', '24 on LinkedIn',
         'Every finance team gets asked. We have 300 employees and 99 on LinkedIn.', 'Show more']


@pytest.mark.unit
def test_the_size_and_members_are_read_from_the_about_the_company_block():
    assert parse_block(BLOCK) == ('11-50 employees', 24)
    big = ['About the company', 'Bajaj Finserv', '1,260,803 followers', '10001+ employees', '81,647 on LinkedIn']
    assert parse_block(big) == ('10001+ employees', 81647)
    assert parse_block(['ABOUT THE COMPANY', '1,001-5,000 employees', '3,765 on LinkedIn']) == (
        '1,001-5,000 employees', 3765)
    assert parse_block(['About the company', '51\u2013200 employees', '87 on LinkedIn']) == (
        '51\u2013200 employees', 87)
    assert parse_block(['About the company', 'Acme', '12 on LinkedIn']) == ('', 12)
    assert parse_block(['About the company', 'Acme', '11-50 employees']) == ('11-50 employees', None)


@pytest.mark.unit
def test_only_the_block_itself_counts_and_a_missing_block_gives_nothing():
    assert parse_block(['About the job', '11-50 employees', '24 on LinkedIn']) == ('', None)  # not under the heading
    far = ['About the company'] + ['text'] * 20 + ['11-50 employees', '24 on LinkedIn']
    assert parse_block(far) == ('', None)  # too far from the heading to be its block
    assert parse_block([]) == ('', None)
    assert parse_block(['About the company', 'We have 500 employees', 'Over 9 on LinkedIn today']) == ('', None)


@pytest.mark.unit
def test_sizes_are_kept_by_company_name_whatever_its_capitals_and_spacing(tmp_path):
    path = tmp_path / 'job_data' / 'companies.json'
    sizes = CompanySizes(path)
    assert sizes.get('Acme') is None and sizes.get('') is None and sizes.get(None) is None
    sizes.remember('Zo\u00eb  Labs', '11-50 employees', 24)
    sizes.save()
    again = CompanySizes(path)
    known = again.get(' zo\u00eb labs ')
    assert (known['size'], known['members'], known['company']) == ('11-50 employees', 24, 'Zo\u00eb  Labs')
    assert 'Zo\u00eb' in path.read_text(encoding='utf-8')  # readable, not escaped


@pytest.mark.unit
def test_a_damaged_cache_file_is_treated_as_empty_not_a_crash(tmp_path):
    path = tmp_path / 'companies.json'
    for text in ('not json', '[1, 2]', '"text"', ''):
        path.write_text(text, encoding='utf-8')
        assert CompanySizes(path).data == {}
    path.write_text(json.dumps({'a': 5, 'b': {'size': '11-50 employees', 'members': 3}}), encoding='utf-8')
    assert list(CompanySizes(path).data) == ['b']


LAZY_PAGE = '''<!doctype html><html><body><main>
<div style="height:4000px">The job text</div><div id="slot"></div></main>
<script>
window.addEventListener('scroll', () => {
  if (window.scrollY > 900 && !document.getElementById('about')) {
    document.getElementById('slot').innerHTML = '<section id="about"><h2>About the company</h2><p>Acme</p>'
      + '<p>5,770 followers</p><p>Software Development</p><p>11-50 employees</p><p>24 on LinkedIn</p></section>';
  }
});
</script></body></html>'''


@pytest.mark.unit
async def test_the_block_that_loads_as_the_page_is_scrolled_is_found_and_a_page_without_one_gives_nothing(monkeypatch):
    monkeypatch.setattr(company_size, 'SCROLL_STEPS', 4)
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(headless=True)
        except Exception as error:  # Chromium not installed
            pytest.skip(f'Chromium is not available: {error}')
        page = await browser.new_page(viewport={'width': 1000, 'height': 700})
        await page.set_content(LAZY_PAGE)
        assert await read_company_size(page) == ('11-50 employees', 24)

        await page.set_content('<main><p>Nothing about any company here</p></main>')
        assert await read_company_size(page) == ('', None)
        await page.close()
        assert await read_company_size(page) == ('', None)  # a closed page is not an error
        await browser.close()


class FakePage:
    def __init__(self, broken=()):
        self.broken, self.visited = set(broken), []

    async def goto(self, url, **_options):
        self.visited.append(url)
        if url in self.broken:
            raise PlaywrightError('Timeout 45000ms exceeded.')


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(company_size.asyncio, 'sleep', AsyncMock())
    monkeypatch.setattr(easy_apply, 'check_access', AsyncMock())
    read = {}

    async def fake_read(page):
        return read.get(page.visited[-1], ('', None))

    monkeypatch.setattr(company_size, 'read_company_size', fake_read)
    return read


def link(number):
    return f'https://www.linkedin.com/jobs/view/{number}/'


@pytest.mark.unit
async def test_each_unknown_company_is_read_once_up_to_the_limit_and_unread_ones_are_not_remembered(tmp_path, quick):
    quick[link(1)] = ('11-50 employees', 24)
    quick[link(6)] = ('', 5)
    sizes = CompanySizes(tmp_path / 'companies.json')
    sizes.remember('Known', '201-500 employees', 99)
    said, page = [], FakePage()
    targets = [('Known', link(9)), ('Acme', link(1)), ('ACME', link(2)), ('', link(3)), ('Nowhere', ''),
               ('Beta', link(4)), ('Gamma', link(5)), ('Delta', link(6))]
    assert await look_up(page, targets, sizes, 2, said.append) == 1
    assert page.visited == [link(1), link(4)]  # known, repeated, nameless and linkless ones cost no visit
    assert said == ['Acme: 11-50 employees, 24 on LinkedIn', 'Beta: LinkedIn shows no size on this job page']
    assert sizes.get('Acme')['members'] == 24 and sizes.get('Beta') is None  # Beta is tried again next time
    assert CompanySizes(tmp_path / 'companies.json').get('acme')['size'] == '11-50 employees'  # saved at once

    page, said = FakePage(), []
    assert await look_up(page, targets, sizes, 5, said.append) == 1  # Gamma shows nothing, Delta only its members
    assert page.visited == [link(4), link(5), link(6)]
    assert said[-1] == 'Delta: size not shown, 5 on LinkedIn' and sizes.get('delta')['size'] == ''


@pytest.mark.unit
async def test_lookups_stop_after_three_failures_in_a_row_but_one_success_resets_the_count(tmp_path, quick):
    quick[link(3)] = ('11-50 employees', 24)
    sizes = CompanySizes(tmp_path / 'companies.json')
    said, page = [], FakePage(broken={link(1), link(2), link(4), link(5), link(6), link(7)})
    targets = [(f'Company {n}', link(n)) for n in range(1, 9)]
    assert await look_up(page, targets, sizes, 30, said.append) == 1
    assert page.visited == [link(n) for n in range(1, 7)]  # 1 and 2 fail, 3 is read, then 4, 5 and 6 fail: stop
    assert said[-1] == 'Stopped after 3 failures in a row.' and 'Timeout' in said[0]


@pytest.mark.unit
async def test_a_login_or_security_page_stops_the_lookups_instead_of_being_skipped(tmp_path, quick, monkeypatch):
    monkeypatch.setattr(easy_apply, 'check_access', AsyncMock(side_effect=AuthenticationError('A CAPTCHA appeared.')))
    with pytest.raises(AuthenticationError):
        await look_up(FakePage(), [('Acme', link(1))], CompanySizes(tmp_path / 'companies.json'), 5, lambda _line: None)
