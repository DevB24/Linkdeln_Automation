"""Unit tests for the redesigned LinkedIn profile layout parsers (lines captured from live pages)."""
import pytest

from linkedin_scraper.scrapers.person import (
    PersonScraper,
    experiences_from_items,
    parse_about,
    parse_education_lines,
    parse_experience_lines,
    parse_top_card,
    split_date_range,
)

pytestmark = pytest.mark.unit


def test_top_card_name_headline_location():
    satya = [
        "Satya Nadella", "Chairman and CEO at Microsoft", "Redmond, Washington, United States", "·",
        "Contact info", "Microsoft", "The University of Chicago Booth School of Business", "12,260,723 followers",
    ]
    assert parse_top_card(satya) == (
        "Satya Nadella", "Chairman and CEO at Microsoft", "Redmond, Washington, United States",
    )
    bill = [
        "Bill Gates", "Chair, Gates Foundation and Founder, Breakthrough Energy", "Gates Foundation",
        "Seattle, Washington, United States", "·", "Contact info", "Gates Foundation",
    ]
    assert parse_top_card(bill)[2] == "Seattle, Washington, United States"
    assert parse_top_card(["Asha K", "ML Engineer"]) == ("Asha K", "ML Engineer", None)
    assert parse_top_card(None) == (None, None, None)


def test_about_drops_heading_and_see_more():
    assert parse_about(["About", "Builds RAG systems.", "…see more"]) == "Builds RAG systems."
    assert parse_about(None) is None


def test_split_date_range_accepts_all_dashes():
    assert split_date_range("Feb 2014 - Present") == ("Feb 2014", "Present")
    assert split_date_range("2017 – 2024") == ("2017", "2024")
    assert split_date_range("2015") == ("2015", "")


def test_experience_entry():
    exp = parse_experience_lines(
        ["Chairman and CEO", "Microsoft", "Feb 2014 - Present · 12 yrs 9 mos", "Greater Seattle Area"],
        "https://www.linkedin.com/company/1035/",
    )
    assert (exp.position_title, exp.institution_name) == ("Chairman and CEO", "Microsoft")
    assert (exp.from_date, exp.to_date, exp.duration) == ("Feb 2014", "Present", "12 yrs 9 mos")
    assert exp.location == "Greater Seattle Area"
    assert exp.linkedin_url == "https://www.linkedin.com/company/1035/"

    short = parse_experience_lines(["Board Member", "Starbucks", "2017 – 2024"])
    assert (short.from_date, short.to_date, short.location) == ("2017", "2024", None)

    typed = parse_experience_lines(
        ["ML Engineer", "Acme · Full-time", "Jan 2021 – Present · 4 yrs", "Ahmedabad, Gujarat, India · Hybrid",
         "Built RAG pipelines with LangChain on AWS for enterprise search across 2M documents."]
    )
    assert typed.institution_name == "Acme"
    assert typed.location == "Ahmedabad, Gujarat, India · Hybrid"
    assert typed.description.startswith("Built RAG pipelines")


def test_grouped_roles_inherit_company():
    items = [{
        "lines": ["Microsoft", "Full-time · 33 yrs", "CEO", "Feb 2014 – Present", "EVP Cloud", "2011 – 2014"],
        "href": "https://www.linkedin.com/company/1035/",
        "nested": [["CEO", "Feb 2014 – Present"], ["EVP Cloud", "2011 – 2014"]],
    }]
    roles = experiences_from_items(items)
    assert [(r.position_title, r.institution_name, r.from_date) for r in roles] == [
        ("CEO", "Microsoft", "Feb 2014"), ("EVP Cloud", "Microsoft", "2011"),
    ]


def test_education_entries():
    degree = parse_education_lines(["Manipal Institute of Technology", "Bachelor’s Degree, Electrical Engineering"])
    assert (degree.institution_name, degree.degree, degree.from_date) == (
        "Manipal Institute of Technology", "Bachelor’s Degree, Electrical Engineering", None,
    )
    dated = parse_education_lines(["The University of Chicago Booth School of Business", "1994 – 1996"])
    assert (dated.degree, dated.from_date, dated.to_date) == (None, "1994", "1996")


def test_old_layout_date_helpers_still_work():
    scraper = PersonScraper.__new__(PersonScraper)
    assert scraper._parse_work_times("2000 - Present · 26 yrs 1 mo") == ("2000", "Present", "26 yrs 1 mo")
    assert scraper._parse_work_times("2018 – Present") == ("2018", "Present", None)
    assert scraper._parse_education_times("1973 - 1977") == ("1973", "1977")
    assert scraper._parse_education_times("2015") == ("2015", "2015")
