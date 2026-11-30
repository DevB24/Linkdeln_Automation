"""Unit tests for people search result parsing (no browser needed)."""
import pytest

from linkedin_scraper.scrapers.people_search import (
    PeopleSearchScraper,
    normalize_profile_url,
    parse_search_card,
)

pytestmark = pytest.mark.unit


def test_normalize_profile_url():
    assert (
        normalize_profile_url("https://www.linkedin.com/in/asha-k-123?miniProfileUrn=abc")
        == "https://www.linkedin.com/in/asha-k-123/"
    )
    assert normalize_profile_url("/in/ravi/") == "https://www.linkedin.com/in/ravi/"
    assert normalize_profile_url("https://www.linkedin.com/company/acme/") is None
    assert normalize_profile_url("") is None


def test_parse_classic_card():
    text = "\n".join(
        [
            "Asha Kumar",
            "View Asha Kumar’s profile",
            "• 2nd",
            "2nd degree connection",
            "Senior ML Engineer at Acme | LangChain, RAG",
            "Ahmedabad, Gujarat, India",
            "Current: Senior ML Engineer at Acme",
            "Ravi M is a mutual connection",
            "Connect",
        ]
    )
    result = parse_search_card("https://www.linkedin.com/in/asha-kumar?mini=1", text, "Asha Kumar")

    assert result.name == "Asha Kumar"
    assert result.profile_url == "https://www.linkedin.com/in/asha-kumar/"
    assert result.headline == "Senior ML Engineer at Acme | LangChain, RAG"
    assert result.location == "Ahmedabad, Gujarat, India"
    assert result.summary == "Current: Senior ML Engineer at Acme"
    assert not result.open_to_work_hint


def test_parse_card_with_inline_name_and_open_to_work():
    text = "Neha ShahView Neha Shah’s profile • 3rd+\nData Scientist | GenAI\nGandhinagar, Gujarat, India\nFollow"
    result = parse_search_card(
        "https://www.linkedin.com/in/neha", text, image_texts=["Neha Shah, #OPEN_TO_WORK"]
    )

    assert result.name == "Neha Shah"
    assert result.headline == "Data Scientist | GenAI"
    assert result.location == "Gandhinagar, Gujarat, India"
    assert result.open_to_work_hint


def test_parse_card_open_to_work_in_headline():
    result = parse_search_card("https://www.linkedin.com/in/x", "Karan P\nML Engineer | #OpenToWork\nPune")
    assert result.name == "Karan P"
    assert result.open_to_work_hint


def test_out_of_network_members_are_skipped():
    assert parse_search_card("https://www.linkedin.com/in/x", "LinkedIn Member\nML Engineer") is None
    assert parse_search_card("https://www.linkedin.com/search/results/people/headless?x=1", "Someone") is None


def test_build_search_url():
    url = PeopleSearchScraper.build_search_url('"ML Engineer" RAG', page_number=2, geo_urn="urn:li:geo:12345")

    assert url.startswith("https://www.linkedin.com/search/results/people/?")
    assert "keywords=%22ML+Engineer%22+RAG" in url
    assert "geoUrn=%5B%2212345%22%5D" in url
    assert "page=2" in url
    assert "page=" not in PeopleSearchScraper.build_search_url("ML Engineer")
