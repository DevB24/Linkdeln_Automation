from datetime import date

import pytest

from linkedin_scraper import answers as A
from linkedin_scraper.resume import parse_resume, read_resume_text, whole_years

TODAY = date(2026, 11, 3)

RESUME = '''Asha Verma
asha.verma@example.com
+91 98765 43210
SUMMARY
Machine Learning Engineer with over 3 years of experience building NLP and computer vision systems.
EXPERIENCE
Senior ML Engineer \u2013 Acme Corp Apr 2024 \u2013 Present | Pune
\u2022 Built RAG chatbots with LangChain and FastAPI on AWS.
Machine Learning Engineer \u2013 Beta Labs Jan 2023 \u2013 Mar 2024 | Remote
\u2022 Trained PyTorch models for OCR and object detection.
Data Analyst Intern \u2013 Gamma Ltd Jun 2022 \u2013 Dec 2022 | Pune
\u2022 Wrote SQL and Python reports.
EDUCATION
National Institute of Technology \u2013 Surat 2022
Bachelor of Technology in Computer Science
TECHNICAL SKILLS
Languages: Python, SQL, C++
Frameworks: FastAPI, Flask, LangChain,
LangGraph, scikit-learn
Skills: Machine Learning, Deep Learning, NLP, Computer Vision, LLMs, AWS
PROJECTS
Chatbot Platform
\u2022 Built an AI agent for support using Python.
'''


@pytest.fixture(scope='module')
def profile():
    return parse_resume(RESUME, TODAY)


@pytest.mark.unit
def test_parser_reads_contact_roles_and_education(profile):
    assert profile.name == 'Asha Verma'
    assert profile.email == 'asha.verma@example.com'
    assert profile.phone == '+91 98765 43210'
    assert [(r.title, r.company) for r in profile.roles] == [
        ('Senior ML Engineer', 'Acme Corp'), ('Machine Learning Engineer', 'Beta Labs'),
        ('Data Analyst Intern', 'Gamma Ltd'),
    ]
    assert profile.current_title == 'Senior ML Engineer' and profile.current_company == 'Acme Corp'
    assert profile.degrees == {'bachelor'} and profile.has_degree('bachelor') and not profile.has_degree('master')
    assert profile.stated_years == 3.0


@pytest.mark.unit
def test_total_years_merge_overlaps_and_never_round_up(profile):
    # Jun 2022 - Nov 2026 is 4 years 6 months with no gaps
    assert profile.computed_years == pytest.approx(54 / 12)
    assert profile.total_years == pytest.approx(4.5) and profile.form_years == 4
    assert whole_years(0.3) == 0 and whole_years(0.5) == 1 and whole_years(2.99) == 2 and whole_years(5.0) == 5


@pytest.mark.unit
def test_overlapping_and_separate_roles():
    text = 'EXPERIENCE\nDeveloper \u2013 A Jan 2020 \u2013 Dec 2020\nDeveloper \u2013 B Jun 2020 \u2013 Jun 2021\nAnalyst \u2013 C Jan 2023 \u2013 Dec 2023\n'
    found = parse_resume(text, TODAY)
    assert found.computed_years == pytest.approx((18 + 12) / 12)


@pytest.mark.unit
def test_education_dates_are_not_counted_as_experience():
    text = 'EXPERIENCE\nEngineer \u2013 A 2021 \u2013 2023\nEDUCATION\nB.Tech Computer Science 2017 \u2013 2021\n'
    found = parse_resume(text, TODAY)
    assert len(found.roles) == 1 and found.computed_years == pytest.approx(3.0)


@pytest.mark.unit
def test_stated_years_used_when_there_are_no_dates():
    found = parse_resume('Summary\nEngineer with 6+ years of experience in data.\n', TODAY)
    assert found.computed_years is None and found.total_years == 6.0 and found.form_years == 6


@pytest.mark.unit
def test_preference_override_beats_the_resume(profile):
    other = parse_resume(RESUME, TODAY)
    other.override_years = 3
    assert other.total_years == 3 and other.form_years == 3


@pytest.mark.unit
def test_skills_wrapped_across_lines_are_all_found(profile):
    for skill in ('Python', 'FastAPI', 'LangChain', 'LangGraph', 'scikit-learn', 'Computer Vision', 'AWS', 'C++'):
        assert skill in profile.skills, skill


@pytest.mark.unit
def test_mentions_uses_the_resume_and_declared_skills_only(profile):
    for shown in ('python', 'sql', 'scikit learn', 'sklearn', 'pytorch', 'rag', 'llms', 'machine learning', 'ml engineering',
                  'object detection', 'databases', 'rest apis', 'cloud', 'agentic ai', 'ocr'):
        assert profile.mentions(shown), shown
    for missing in ('docker', 'azure', 'databricks', 'java', 'spark', 'mlops', 'kubernetes', 'webrtc', 'go', 'r', ''):
        assert not profile.mentions(missing), missing
    declared = parse_resume(RESUME, TODAY)
    declared.declared = ['Docker']
    declared.__post_init__()
    assert declared.mentions('docker') and not profile.mentions('docker')


@pytest.mark.unit
def test_read_resume_text_handles_txt_and_rejects_other_types(tmp_path):
    path = tmp_path / 'cv.txt'
    path.write_text(RESUME, encoding='utf-8')
    assert 'Asha Verma' in read_resume_text(path)
    with pytest.raises(ValueError):
        read_resume_text(tmp_path / 'cv.odt')


@pytest.mark.unit
def test_read_resume_text_reads_docx(tmp_path):
    import zipfile
    body = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            '<w:p><w:r><w:t>Asha Verma</w:t></w:r></w:p><w:p><w:r><w:t>EXPERIENCE</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Engineer \u2013 A Jan 2021 \u2013 Jan 2023</w:t></w:r></w:p></w:body></w:document>')
    path = tmp_path / 'cv.docx'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', body)
    found = parse_resume(read_resume_text(path), TODAY)
    assert found.name == 'Asha Verma' and found.computed_years == pytest.approx(25 / 12)  # Jan 2021 to Jan 2023 inclusive


def ask(profile, question, kind='choice', options=('Yes', 'No')):
    return A.answer(profile, question, [] if kind == 'text' else list(options), kind, TODAY)


@pytest.mark.unit
@pytest.mark.parametrize('question', [
    'Do you have hands-on experience with scikit-learn, PyTorch, or TensorFlow?',
    'Do you have experience with cloud platforms such as Azure, AWS, or GCP?',
    'Do you have strong hands-on programming experience in Python, SQL, and data analysis?',
    'Have you worked on LLMs, RAG and AI agents?',
    'Do you have experience in at least two areas such as predictive ML, NLP, computer vision, or optimization?',
    'Have you built and deployed ML or AI models into production?',
    'Do you have 3+ years of experience in Machine Learning?',
    'Do you have at least 2 years of hands-on experience working on AI/ML or Generative AI projects?',
    'Have you completed the following level of education: Bachelor\'s Degree?',
    'Do you have a Bachelor\'s degree in Computer Science?',
])
def test_yes_when_the_resume_shows_every_named_skill(profile, question):
    assert ask(profile, question) == 'Yes'


@pytest.mark.unit
@pytest.mark.parametrize('question', [
    'Do you have hands-on experience working with Azure and Databricks for data engineering?',
    'Have you integrated Azure OpenAI services into a live application?',
    'Do you have hands-on experience in end-to-end MLOps, including deployment and monitoring?',
    'Have you worked with WebRTC, SIP or telephony audio?',
    'Do you have experience with Docker and Kubernetes?',
    'Do you have 5+ years of experience in Machine Learning?',
    'Do you have 4+ years of experience with LangGraph?',
    'Do you have 5+ years of experience in Large Language Models?',
    'Do you have 5+ years of experience leading ML engineers?',
    'Do you have a Master\'s degree in Computer Science?',
    'Do you have a Bachelor\'s degree in Mechanical Engineering?',
    'Do you have experience managing a team of 10+ engineers?',
    'Have you hired or led ML engineers?',
    'Do you have no experience with Java?',
    'Have you never worked with Docker?',
    'Do you require visa sponsorship?',
    'Are you legally authorized to work in India?',
    'Are you comfortable working onsite?',
    'Are you willing to relocate to Pune?',
    'Can you start immediately?',
])
def test_questions_the_resume_cannot_settle_are_left_for_the_user(profile, question):
    assert ask(profile, question) is None


@pytest.mark.unit
@pytest.mark.parametrize('question, expected', [
    ('How many years of work experience do you have with Python (Programming Language)?', '4'),
    ('How many years of work experience do you have with Machine Learning?', '4'),
    ('How many years of Information Technology experience do you currently have?', '4'),
    ('How many years of work experience do you have with REST APIs?', '4'),
    ('How many years of work experience do you have with Generative AI?', None),
    ('How many years of work experience do you have with Large Language Models (LLM)?', '4'),
    ('How many years of work experience do you have with LangGraph?', '2'),
    ('How many years of work experience do you have with Agentic AI Development?', '3'),
    ('What is your experience in AI software development excluding internship?', None),
    ('How many years of work experience do you have with Docker Products?', None),
    ('How many years of work experience do you have with MLOps?', None),
    ('How many years of hands-on experience do you have in developing data pipelines using Python, Java, and Spark?', None),
    ('How many years of experience do you have leading teams?', None),
    ('What is your current CTC?', None),
])
def test_years_use_the_total_but_never_exceed_how_long_a_technology_has_existed(profile, question, expected):
    assert ask(profile, question, 'text') == expected


@pytest.mark.unit
def test_years_cap_depends_on_the_date():
    later = parse_resume(RESUME, date(2030, 1, 1))  # 7.6 years of experience by then
    today = date(2030, 1, 1)
    assert A.answer(later, 'How many years of work experience do you have with Python?', [], 'text', today) == '7'
    assert A.answer(later, 'How many years of work experience do you have with LangGraph?', [], 'text', today) == '6'


@pytest.mark.unit
def test_title_and_company_come_from_the_latest_role(profile):
    assert ask(profile, 'Your title', 'text') == 'Senior ML Engineer'
    assert ask(profile, 'Current job title', 'text') == 'Senior ML Engineer'
    assert ask(profile, 'What is your current company?', 'text') == 'Acme Corp'
    assert ask(profile, 'Desired title', 'text') is None


@pytest.mark.unit
def test_dropdowns_get_the_option_that_contains_the_years(profile):
    options = ['Select an option', 'Less than 1 year', '1-3 years', '3-5 years', '5+ years']
    assert ask(profile, 'How many years of experience do you have with Python?', 'choice', options) == '3-5 years'
    assert ask(profile, 'How many years of experience do you have with Docker?', 'choice', options) is None
    veteran = parse_resume(RESUME, date(2033, 1, 1))  # 10+ years of experience by then
    assert A.answer(veteran, 'How many years of experience do you have with Python?', options, 'choice',
                    date(2033, 1, 1)) == '5+ years'
    degrees = ['Select an option', "High school", "Bachelor's Degree", "Master's Degree"]
    assert ask(profile, 'Highest level of education completed?', 'choice', degrees) == "Bachelor's Degree"


@pytest.mark.unit
def test_total_years_and_additional_months_boxes_are_answered_from_the_resume(profile):
    years = ['0 year', '1 year'] + [f'{n} years' for n in range(2, 31)] + ['30+ years']  # as LinkedIn lists them
    months = ['0 month', '1 month'] + [f'{n} months' for n in range(2, 13)]
    assert ask(profile, 'Please select your total years of professional experience:', 'choice', years) == '4 years'
    assert ask(profile, 'Please select your total additional months of experience:', 'choice', months) == '6 months'
    assert ask(profile, 'Total additional months of experience', 'text') == '6'
    exact = parse_resume('Summary\nEngineer with 6+ years of experience in data.\n', TODAY)
    assert ask(exact, 'Please select your total additional months of experience:', 'choice', months) == '0 month'
    # a named skill the resume does not show, or months for a named skill, stay with the user
    assert ask(profile, 'Please select your total years of experience with Docker:', 'choice', years) is None
    assert ask(profile, 'Please select your additional months of experience with Python:', 'choice', months) is None
    assert ask(parse_resume('Asha\nSkills: Python\n', TODAY), 'Total additional months of experience', 'text') is None


@pytest.mark.unit
def test_nothing_is_claimed_without_total_experience():
    bare = parse_resume('Asha\nSkills: Python, SQL, Machine Learning\n', TODAY)
    assert ask(bare, 'How many years of work experience do you have with Python?', 'text') is None
    assert ask(bare, 'Do you have 3+ years of experience in Python?') is None
    assert ask(bare, 'Do you have experience with Python and SQL?') == 'Yes'
