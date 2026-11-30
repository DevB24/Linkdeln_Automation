"""Unit tests for the candidate sourcing agent (no browser or network needed)."""
import json
from datetime import date
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from linkedin_scraper.core.exceptions import RestrictedAccountError
from linkedin_scraper.models import Candidate, Experience, FitScore, Person, PersonSearchResult
from linkedin_scraper.scrapers.people_search import PeopleSearchScraper
from linkedin_scraper.scrapers.person import PersonScraper
from linkedin_scraper.sourcing import (
    CandidateTracker,
    SourcingAgent,
    SourcingConfig,
    load_candidates,
    parse_requirement,
    save_requirement,
)
from linkedin_scraper.sourcing import llm as llm_module
from linkedin_scraper.sourcing.candidates import company_from_text
from linkedin_scraper.sourcing.cli import main
from linkedin_scraper.sourcing.llm import LLMClient, parse_json_object
from linkedin_scraper.sourcing.requirement import default_search_queries
from linkedin_scraper.sourcing.scoring import (
    detect_open_to_work,
    score_candidates,
    score_rules,
    years_of_experience,
)
from linkedin_scraper.sourcing.vocabulary import location_matches

pytestmark = pytest.mark.unit

JD = (
    "ML Engineer Req: REQ-2026-9054 Dept: AI Loc: Hybrid / Ahmedabad Openings: 3 "
    "Exp: 5-8 Years (Senior) Type: Full-time\n"
    "KEY SKILLS & TECH STACK Python Machine Learning Pandas Scikit-Learn PyTorch TensorFlow Generative AI "
    "RAG Systems CI/CD Docker LangChain NLP GCP Vector database Kubernetes MLOps LLMs FAISS AWS\n"
    "REQUIREMENTS 5–8 years of experience building production ML systems with Python. Hands-on PyTorch "
    "and TensorFlow. RAG Systems using LangChain on AWS and GCP. Bachelor’s or Master’s in Computer Science.\n"
    "PREFERRED QUALIFICATIONS Experience with SageMaker, Vertex AI, MLflow and Airflow."
)


class FakeLLM:
    """Stands in for LLMClient and returns canned replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def chat(self, system, user, json_mode=False):
        self.calls += 1
        return self.replies.pop(0)

    def chat_json(self, system, user):
        return parse_json_object(self.chat(system, user, json_mode=True))


@pytest.fixture
def requirement():
    return parse_requirement(JD, candidate_locations=["Ahmedabad"], seniority="senior")


@pytest.fixture
def strong_candidate():
    return Candidate(
        name="Asha Kumar",
        profile_url="https://www.linkedin.com/in/asha/",
        headline="Senior ML Engineer at Acme | LangChain, RAG, PyTorch",
        company="Acme",
        skills=["LangChain", "RAG", "PyTorch", "FAISS", "AWS", "GCP"],
        summary="Built production RAG systems with LangChain, FAISS and PyTorch on AWS and GCP.",
        education_lines=["B.Tech Computer Science — Nirma University"],
        years_experience=6.5,
    )


def _scores_reply(*rows):
    """One whole-list scoring reply; each row is (id, skills, experience, domain, seniority, project, education)."""
    keys = ("id", "skills", "experience", "domain", "seniority", "project", "education")
    return json.dumps({"scores": [{**dict(zip(keys, row)), "reason": f"reason {row[0]}"} for row in rows]})


def test_rule_based_requirement_from_jd(requirement):
    assert requirement.job_title == "ML Engineer"
    assert (requirement.min_years, requirement.max_years) == (5, 8)
    assert requirement.openings == 3
    assert requirement.department == "AI"
    assert requirement.work_location == "Ahmedabad"
    assert requirement.work_mode == "Hybrid"
    for skill in ("Python", "PyTorch", "LangChain", "RAG"):
        assert skill in requirement.must_have_skills
    assert "SageMaker" in requirement.nice_to_have_skills
    assert "Bachelor's" in requirement.education
    assert "Computer Science" in requirement.education
    assert requirement.nearby_locations == ["Gandhinagar", "Vadodara"]
    assert requirement.seniority == "Senior"
    assert "Machine Learning Engineer" in requirement.title_variants


def test_search_queries_fall_back_to_keyword_rules(requirement):
    queries = requirement.search_queries

    assert queries == default_search_queries(requirement)
    assert queries[0].startswith('"ML Engineer" ') and queries[0].endswith(" Ahmedabad")
    assert '"ML Engineer" Gandhinagar' in queries
    assert len(set(queries)) == len(queries) <= 8


def test_one_ai_call_reads_jd_and_builds_search_queries():
    class RecordingLLM(FakeLLM):
        def chat(self, system, user, json_mode=False):
            self.user = user
            return super().chat(system, user, json_mode)

    llm = RecordingLLM([json.dumps({
        "job_title": "ML Engineer",
        "must_have_skills": ["PyTorch", "RAG"],
        "search_queries": [
            '"ML Engineer"   PyTorch RAG Ahmedabad', '"ML Engineer" PyTorch RAG Ahmedabad',
            '"AI Engineer" LangChain Gandhinagar',
        ],
    })])
    requirement = parse_requirement(JD, llm=llm, candidate_locations=["Ahmedabad"])

    assert llm.calls == 1
    assert "Target cities: Ahmedabad\nNearby cities: Gandhinagar, Vadodara" in llm.user
    assert requirement.must_have_skills == ["PyTorch", "RAG"]
    assert requirement.search_queries == [
        '"ML Engineer" PyTorch RAG Ahmedabad', '"AI Engineer" LangChain Gandhinagar',
    ]


def test_ai_requirement_overrides_rules():
    llm = FakeLLM([
        '{"job_title": "Senior ML Engineer", "must_have_skills": ["LangChain", "RAG pipelines", "PyTorch"],'
        ' "min_years": 5, "max_years": 8, "openings": null, "title_variants": ["ML Engineer", "AI Engineer"]}'
    ])
    requirement = parse_requirement(JD, llm=llm, candidate_locations=["Ahmedabad"])

    assert requirement.job_title == "Senior ML Engineer"
    assert requirement.must_have_skills == ["LangChain", "RAG", "PyTorch"]
    assert requirement.title_variants[:3] == ["Senior ML Engineer", "ML Engineer", "AI Engineer"]
    assert requirement.openings == 3


def test_years_of_experience_merges_overlaps_and_skips_internships():
    experiences = [
        Experience(position_title="Senior ML Engineer", from_date="Jan 2022", to_date="Present"),
        Experience(position_title="ML Engineer", from_date="Jun 2019", to_date="Dec 2022"),
        Experience(position_title="ML Intern", from_date="Jan 2018", to_date="Jun 2018"),
    ]
    assert years_of_experience(experiences, today=date(2026, 10, 27)) == pytest.approx(7.4, abs=0.05)
    assert years_of_experience([Experience(position_title="Engineer", from_date="3 yrs 2 mos")]) == 3.2
    assert years_of_experience([]) is None


def test_location_matching():
    assert location_matches("Ahmedabad, Gujarat, India", ["Ahmedabad"])
    assert location_matches("Bengaluru, Karnataka, India", ["Bangalore"])
    assert location_matches("Gurugram, Haryana, India", ["Delhi-NCR"])
    assert not location_matches("Pune, Maharashtra, India", ["Ahmedabad", "Gandhinagar"])
    assert location_matches(None, ["Ahmedabad"])
    assert location_matches("Pune", ["Remote India"])


def test_open_to_work_signals():
    assert detect_open_to_work(True, []) == ("Confirmed", "#OpenToWork badge")
    assert detect_open_to_work(False, ["Data Scientist | #OpenToWork"])[0] == "Confirmed"
    assert detect_open_to_work(False, ["ML Engineer, seeking new opportunities"])[0] == "Likely"
    ended = detect_open_to_work(False, ["ML Engineer"], ended=date(2026, 9, 1), today=date(2026, 10, 27))
    assert ended == ("Likely", "last role ended Sep 2026")
    assert detect_open_to_work(False, ["ML Engineer at Acme"]) == ("None found", None)


def test_rule_score_separates_strong_and_weak_profiles(requirement, strong_candidate):
    weak = Candidate(
        name="B", profile_url="https://www.linkedin.com/in/b/", headline="Frontend Developer at Foo",
        years_experience=1.5,
    )
    strong_fit, weak_fit = score_rules(strong_candidate, requirement), score_rules(weak, requirement)

    assert strong_fit.percent >= 80 and strong_fit.label == "Strong fit"
    assert weak_fit.percent < 40 and weak_fit.label == "Stretch"
    assert "must-have skills visible" in strong_fit.reason
    assert "below the target level" in weak_fit.reason


def test_ai_scores_whole_list_in_one_call(requirement, strong_candidate):
    weak = Candidate(name="Ravi Mehta", headline="Frontend Developer", years_experience=1.5)
    llm = FakeLLM([_scores_reply((2, 0, 0, 0, 0, 0, 1), (1, 1, 1, 1, 1, 0, 0))])

    strong_fit, weak_fit = score_candidates([strong_candidate, weak], requirement, llm)

    assert llm.calls == 1
    assert (strong_fit.source, strong_fit.percent, strong_fit.reason) == ("llm", round(100 * 9 / 11), "reason 1")
    assert (weak_fit.source, weak_fit.percent) == ("llm", round(100 * 1 / 11))


def test_ai_scoring_uses_rules_for_skipped_candidates_or_bad_reply(requirement, strong_candidate):
    weak = Candidate(name="Ravi Mehta", headline="Frontend Developer", years_experience=1.5)
    llm = FakeLLM([_scores_reply((1, 1, 1, 1, 1, 1, 1), (7, 1, 1, 1, 1, 1, 1))])

    assert [f.source for f in score_candidates([strong_candidate, weak], requirement, llm)] == ["llm", "rules"]
    assert llm.calls == 1
    bad = FakeLLM(["not json"])
    assert [f.source for f in score_candidates([strong_candidate, weak], requirement, bad)] == ["rules", "rules"]
    assert bad.calls == 1
    assert score_candidates([], requirement, FakeLLM([])) == []


@pytest.fixture
def sent_request(monkeypatch):
    """Captures the request LLMClient sends, with no .env and no network."""
    monkeypatch.setattr(llm_module, "load_dotenv", lambda: None)
    for name in ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_API_VERSION", "DEPLOYMENT_NAME", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    sent = {}

    class Reply:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '{"ok": true}'}}]}

    def fake_post(url, headers, json, timeout):
        sent.update(url=url, headers=headers, payload=json)
        return Reply()

    monkeypatch.setattr(llm_module.requests, "post", fake_post)
    return sent


def test_openai_client_uses_gpt_5_4(monkeypatch, sent_request):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    client = LLMClient.from_env()

    assert client.chat_json("system", "user") == {"ok": True}
    assert sent_request["url"] == "https://api.openai.com/v1/chat/completions"
    assert sent_request["headers"]["Authorization"] == "Bearer test-key"
    assert sent_request["payload"]["model"] == "gpt-5.4"
    assert "temperature" not in sent_request["payload"]


def test_azure_client_uses_the_deployment(monkeypatch, sent_request):
    monkeypatch.setenv("LLM_API_KEY", "openai-key")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-key")
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://example.cognitiveservices.azure.com/")
    monkeypatch.setenv("AZURE_API_VERSION", "2025-01-01-preview")
    monkeypatch.setenv("DEPLOYMENT_NAME", "gpt-5")
    client = LLMClient.from_env()

    assert client.provider == "Azure OpenAI"
    assert client.chat_json("system", "user") == {"ok": True}
    assert sent_request["url"] == (
        "https://example.cognitiveservices.azure.com/openai/deployments/gpt-5/chat/completions"
        "?api-version=2025-01-01-preview"
    )
    assert sent_request["headers"]["api-key"] == "azure-key"
    assert "Authorization" not in sent_request["headers"]
    assert "temperature" not in sent_request["payload"]


def test_llm_client_needs_complete_settings(monkeypatch, sent_request):
    assert LLMClient.from_env() is None
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "azure-key")
    assert LLMClient.from_env() is None


def test_company_from_headline():
    assert company_from_text("Senior ML Engineer at Acme Corp | GenAI") == "Acme Corp"
    assert company_from_text("ML Engineer @ Nirma Labs") == "Nirma Labs"
    assert company_from_text("Data Scientist") is None


def test_tracker_dedupes_tracks_status_and_blocks_formulas(tmp_path):
    path = tmp_path / "candidate_tracker.xlsx"
    tracker = CandidateTracker(path)
    with_url = Candidate(
        name="Asha Kumar",
        profile_url="https://www.linkedin.com/in/asha/",
        headline='=HYPERLINK("http://example.com","click")',
        fit=FitScore(percent=82, reason="good"),
    )
    without_url = Candidate(name="Neha Shah", headline="AI Engineer", fit=FitScore(percent=70))
    assert tracker.upsert([with_url, without_url]) == 2
    tracker.save()

    workbook = load_workbook(path)
    assert workbook.sheetnames == ["Candidates"]
    sheet = workbook["Candidates"]
    headline_column = [c.value for c in sheet[1]].index("Headline") + 1
    assert sheet.cell(row=2, column=headline_column).data_type == "s"

    reopened = CandidateTracker(path)
    assert reopened.upsert([with_url, without_url]) == 0
    assert [r["Status"] for r in reopened.rows] == ["Found", "Found"]

    reopened.update_status("asha", "contacted", today=date(2026, 10, 1))
    assert reopened.follow_ups(today=date(2026, 10, 10))[0][2] == "send one follow-up"
    reopened.update_status("https://www.linkedin.com/in/asha", "Interested", today=date(2026, 10, 12))
    assert reopened.stats() == {
        "sourced": 2, "contacted": 1, "replied": 1, "interested": 1, "declined": 0, "no_response": 0,
    }
    with pytest.raises(ValueError):
        reopened.update_status("Asha Kumar", "Hired")
    with pytest.raises(LookupError):
        reopened.update_status("Nobody", "Contacted")


def test_load_candidates_from_csv(tmp_path):
    path = tmp_path / "candidates.csv"
    path.write_text(
        "Candidate Name,LinkedIn URL,Designation,Location,Experience,Key Skills,Open to Work\n"
        'Asha Kumar,https://in.linkedin.com/in/asha-kumar?trk=x,Senior ML Engineer at Acme,Ahmedabad,'
        '6+ years,"Python, PyTorch; RAG",yes\n'
        "Ravi Mehta,linkedin.com/in/ravi,Data Scientist,Pune,5 yrs 6 mos,SQL,\n"
        "asha kumar,https://www.linkedin.com/in/asha-kumar/,Duplicate,,,,\n"
        ",,No name,,,,\n",
        encoding="utf-8",
    )

    asha, ravi = load_candidates(path)

    assert asha.profile_url == "https://www.linkedin.com/in/asha-kumar/"
    assert (asha.company, asha.location, asha.years_experience) == ("Acme", "Ahmedabad", 6.0)
    assert asha.skills == ["Python", "PyTorch", "RAG"]
    assert asha.open_to_work == "Confirmed"
    assert (ravi.profile_url, ravi.years_experience, ravi.source) == (
        "https://www.linkedin.com/in/ravi/", 5.5, "Manual list",
    )
    assert ravi.open_to_work == "None found"


def test_load_candidates_from_xlsx_and_rejects_other_files(tmp_path):
    workbook = Workbook()
    workbook.active.append(["Name", "Headline", "Exp (yrs)", "Skills", "Education"])
    workbook.active.append(["Neha Shah", "AI Engineer | #OpenToWork", 4.5, "NLP, GCP", "M.Tech AI; B.E. IT"])
    path = tmp_path / "candidates.xlsx"
    workbook.save(path)

    [neha] = load_candidates(path)

    assert (neha.name, neha.profile_url, neha.years_experience) == ("Neha Shah", "", 4.5)
    assert (neha.skills, neha.education_lines) == (["NLP", "GCP"], ["M.Tech AI", "B.E. IT"])
    assert neha.open_to_work == "Confirmed"
    with pytest.raises(ValueError):
        load_candidates(tmp_path / "candidates.txt")


def test_agent_scores_list_in_one_call_and_updates_tracker(tmp_path, requirement, strong_candidate):
    requirement.exclude_companies = ["Foo Corp"]
    neha = Candidate(name="Neha Shah", headline="AI Engineer", years_experience=5)
    excluded = Candidate(name="Ravi Mehta", headline="Data Scientist at Foo Corp")
    config = SourcingConfig(data_dir=str(tmp_path))
    llm = FakeLLM([_scores_reply((1, 0.5, 1, 1, 1, 0, 1), (2, 1, 1, 1, 1, 1, 1))])

    report = SourcingAgent(requirement, config, llm=llm).run([neha, strong_candidate, excluded])

    assert llm.calls == 1
    assert [c.name for c in report.candidates] == ["Asha Kumar", "Neha Shah"]
    assert [c.fit.percent for c in report.candidates] == [100, round(100 * 8.5 / 11)]
    assert report.skipped_excluded == 1
    assert report.new_in_tracker == 2
    assert [r["Candidate"] for r in CandidateTracker(report.tracker_path).rows] == ["Asha Kumar", "Neha Shah"]

    again = SourcingAgent(requirement, config, llm=FakeLLM(["not json"])).run([neha, strong_candidate])
    assert again.new_in_tracker == 0


def test_score_command_reads_list_without_ai(tmp_path, capsys):
    save_requirement(parse_requirement(JD, candidate_locations=["Ahmedabad"]), tmp_path / "requirement.json")
    candidates = tmp_path / "list.csv"
    candidates.write_text(
        'Name,Designation,Experience,Skills\nAsha Kumar,Senior ML Engineer,6,"Python, PyTorch, RAG"\n',
        encoding="utf-8",
    )

    assert main(["score", "--candidates", str(candidates), "--data-dir", str(tmp_path), "--no-llm"]) == 0

    out = capsys.readouterr().out
    assert "no AI calls" in out and "Asha Kumar" in out
    assert (tmp_path / "candidate_tracker.xlsx").exists()
    assert main(["score", "--candidates", str(tmp_path / "missing.csv"), "--data-dir", str(tmp_path)]) == 2


async def test_search_opens_profiles_and_scores_everyone_in_one_call(tmp_path, monkeypatch, requirement):
    cards = [
        PersonSearchResult(
            name="Asha Kumar", profile_url="https://www.linkedin.com/in/asha/",
            headline="Senior ML Engineer at Acme | LangChain, RAG", location="Ahmedabad, Gujarat, India",
        ),
        PersonSearchResult(
            name="Ravi Mehta", profile_url="https://www.linkedin.com/in/ravi/",
            headline="Data Scientist", location="Pune, Maharashtra, India",
        ),
        PersonSearchResult(
            name="Neha Shah", profile_url="https://www.linkedin.com/in/neha/",
            headline="AI Engineer | #OpenToWork", location="Gandhinagar, Gujarat, India",
        ),
    ]
    searched = []

    async def fake_search_page(self, keywords, page_number=1, geo_urn=None):
        searched.append(keywords)
        return cards

    async def fake_scrape_summary(self, url):
        self.page.url = url
        return Person(
            linkedin_url=url,
            name="ignored",
            about="Built production RAG with LangChain and PyTorch on AWS.",
            experiences=[
                Experience(position_title="Senior ML Engineer", institution_name="Acme · Full-time",
                           from_date="Jan 2019", to_date="Present"),
            ],
        )

    monkeypatch.setattr(PeopleSearchScraper, "search_page", fake_search_page)
    monkeypatch.setattr(PersonScraper, "scrape_summary", fake_scrape_summary)
    config = SourcingConfig(
        data_dir=str(tmp_path), search_delay=(0, 0), profile_delay=(0, 0), max_search_pages=2
    )
    llm = FakeLLM([_scores_reply((1, 1, 1, 1, 1, 1, 1), (2, 0.5, 1, 1, 1, 0, 1))])

    report = await SourcingAgent(requirement, config, llm=llm).search(SimpleNamespace(url="about:blank"))

    by_name = {c.name: c for c in report.candidates}
    assert searched == requirement.search_queries[:2]
    assert llm.calls == 1
    assert set(by_name) == {"Asha Kumar", "Neha Shah"}
    assert {c.fit.source for c in report.candidates} == {"llm"}
    assert report.skipped_location == 1
    assert (report.pages_loaded, report.profiles_enriched) == (2, 2)
    assert by_name["Neha Shah"].open_to_work == "Confirmed"
    assert by_name["Asha Kumar"].company == "Acme"
    assert by_name["Asha Kumar"].years_experience > 5
    assert CandidateTracker(report.tracker_path).known_urls() == {
        "https://www.linkedin.com/in/asha/", "https://www.linkedin.com/in/neha/",
    }


async def test_search_stops_when_linkedin_hides_results(tmp_path, monkeypatch, requirement):
    async def hidden_results(self, keywords, page_number=1, geo_urn=None):
        raise RestrictedAccountError("LinkedIn hid every name and profile link")

    monkeypatch.setattr(PeopleSearchScraper, "search_page", hidden_results)
    config = SourcingConfig(data_dir=str(tmp_path), search_delay=(0, 0), profile_delay=(0, 0))
    llm = FakeLLM([])

    report = await SourcingAgent(requirement, config, llm=llm).search(SimpleNamespace(url="about:blank"))

    assert report.blocked and report.candidates == []
    assert report.pages_loaded == 1 and llm.calls == 0
    assert report.tracker_path is None and not config.tracker_path.exists()
    assert "hid every name" in report.stopped_reason
