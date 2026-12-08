import json
import re
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from playwright.async_api import Error as PlaywrightError
from pypdf import PdfReader

from linkedin_scraper import tailor as T
from linkedin_scraper.sourcing import llm as llm_module

MASTER = '''# Asha Verma
asha@example.com | 9876543210 | https://www.linkedin.com/in/asha/ | not a link

## Summary
Machine Learning Engineer who builds LLM and NLP systems.

## Experience
### Senior ML Engineer – Acme Corp | Apr 2024 – Present | Pune
- Managed a team of 6 engineers and ran sprint planning.
- Built RAG chatbots with LangChain on AWS using FastAPI.
- Trained PyTorch models for OCR.

### Data Analyst – Beta Ltd | Jan 2022 – Mar 2024 | Remote
- Wrote SQL reports for finance.
- Automated reporting in Python.

## Education
### National Institute of Technology – Surat | 2022
Bachelor of Technology in Computer Science | 2018

## Technical Skills
Languages: Python, SQL, C/C++
Frameworks: Flask, FastAPI, LangChain
Skills: Machine Learning, NLP, LLMs, PyTorch/Keras, Vision Language Modeling (VLM), AWS

## Projects
### Invoice Reader
- Built an OCR pipeline with Tesseract.
- Deployed it on a small VM.

### Support Chatbot
- Built a RAG chatbot using LangChain and Chroma.
- Evaluated answers with LLM judges.

## Languages
English, Hindi
'''

JOB = ('We need an engineer to build RAG applications with LangChain and large language models on AWS. '
       'You will use Python and FastAPI, deploy with Docker and Kubernetes, and track experiments in MLOps tooling. '
       'Experience with Azure OpenAI and Terraform is a plus.')


@pytest.fixture
def master():
    return T.parse_master(MASTER)


def headings(master, title_part):
    return [b.heading for s in master.sections if title_part in s.title.lower() for b in s.blocks]


@pytest.mark.unit
def test_the_master_is_read_into_sections_blocks_bullets_and_contact_details(master):
    assert master.name == 'Asha Verma'
    assert master.contact == ['asha@example.com', '9876543210', 'https://www.linkedin.com/in/asha/', 'not a link']
    assert [s.title for s in master.sections] == ['Summary', 'Experience', 'Education', 'Technical Skills', 'Projects', 'Languages']
    experience = master.sections[1]
    assert [b.heading for b in experience.blocks] == [
        'Senior ML Engineer – Acme Corp | Apr 2024 – Present | Pune', 'Data Analyst – Beta Ltd | Jan 2022 – Mar 2024 | Remote']
    assert len(experience.blocks[0].bullets) == 3
    assert master.sections[2].blocks[0].lines == ['Bachelor of Technology in Computer Science | 2018']
    assert master.sections[0].blocks[0].lines == ['Machine Learning Engineer who builds LLM and NLP systems.']


@pytest.mark.unit
@pytest.mark.parametrize('text', ['', '## Summary\nText', '# Name only', '- bullet\n## Summary\nx'])
def test_a_master_without_a_name_or_sections_is_refused(text):
    with pytest.raises(ValueError, match='needs'):
        T.parse_master(text)


@pytest.mark.unit
def test_what_the_job_asks_for_and_you_have_comes_first(master):
    tailored = T.tailor(master, JOB)
    assert set(tailored.emphasised) >= {'RAG', 'LangChain', 'AWS', 'Python', 'FastAPI', 'LLMs'}
    role = tailored.master.sections[1].blocks[0].bullets
    assert role[0] == 'Built RAG chatbots with LangChain on AWS using FastAPI.'  # the one the job is about is first
    assert role[1:] == ['Managed a team of 6 engineers and ran sprint planning.', 'Trained PyTorch models for OCR.']  # ties keep their order
    assert headings(tailored.master, 'project') == ['Support Chatbot', 'Invoice Reader']  # the RAG project leads
    skills = tailored.master.sections[3].blocks[0].lines
    assert skills[0] == 'Languages: Python, SQL, C/C++' and skills[1] == 'Frameworks: FastAPI, LangChain, Flask'
    assert skills[2].startswith('Skills: LLMs, AWS')


@pytest.mark.unit
def test_roles_and_sections_keep_their_order(master):
    tailored = T.tailor(master, JOB)
    assert [s.title for s in tailored.master.sections] == [s.title for s in master.sections]
    assert headings(tailored.master, 'experience') == headings(master, 'experience')
    assert headings(tailored.master, 'education') == headings(master, 'education')


@pytest.mark.unit
def test_skills_the_job_asks_for_but_the_resume_lacks_are_named_and_never_added(master):
    tailored = T.tailor(master, JOB)
    assert {'Docker', 'Kubernetes', 'Terraform', 'MLOps', 'Azure OpenAI'} <= set(tailored.missing)
    assert 'OpenAI' not in tailored.missing  # not listed beside "Azure OpenAI"
    markup = T.to_html(tailored)
    for lacking in ('Docker', 'Kubernetes', 'Terraform', 'MLOps', 'Azure'):
        assert lacking not in markup
    assert not set(tailored.key_skills) & set(tailored.missing)


@pytest.mark.unit
def test_the_key_skills_line_repeats_only_skills_the_master_lists(master):
    tailored = T.tailor(master, JOB)
    assert tailored.key_skills == ['Python', 'FastAPI', 'LangChain', 'LLMs', 'AWS']
    known = {item.casefold() for item in T._skill_items(master)}
    assert all(skill.casefold() in known for skill in tailored.key_skills)
    assert len(T.tailor(master, 'Python ' * 40).key_skills) <= T.MAX_KEY_SKILLS


@pytest.mark.unit
def test_different_names_for_the_same_skill_match(master):
    tailored = T.tailor(master, 'Experience with Large Language Models and Retrieval-Augmented Generation is essential.')
    assert {'LLMs', 'RAG'} <= set(tailored.emphasised)
    assert 'LLMs' in tailored.key_skills
    plural = T.tailor(master, 'We use many chatbots and vision language modelings.')
    assert plural.master.sections[0].blocks == master.sections[0].blocks  # a summary is never reordered


@pytest.mark.unit
def test_a_job_name_for_a_skill_is_recognised_when_the_resume_shows_it_another_way():
    text = ('# A\n\n## Experience\n### Dev – Co | 2024\n- Built APIs with FastAPI.\n- Kept data in PostgreSQL.\n'
            '- Wrote reports.\n\n## Skills\nTools: FastAPI, PostgreSQL\n')
    tailored = T.tailor(T.parse_master(text), 'You know SQL and REST APIs, plus MySQL and Docker.')
    assert 'SQL' in tailored.emphasised and 'REST API' in tailored.emphasised  # PostgreSQL shows SQL, FastAPI shows REST
    assert 'MySQL' in tailored.missing and 'Docker' in tailored.missing  # but PostgreSQL does not show MySQL
    assert 'SQL' not in tailored.missing and 'REST API' not in tailored.missing
    assert tailored.master.sections[0].blocks[0].bullets[:2] == ['Built APIs with FastAPI.', 'Kept data in PostgreSQL.']
    assert tailored.key_skills == ['FastAPI', 'PostgreSQL']


@pytest.mark.unit
def test_a_job_text_that_names_nothing_on_the_resume_changes_nothing(master):
    tailored = T.tailor(master, 'We are looking for a motivated accountant with excellent communication skills.')
    assert tailored.emphasised == [] and tailored.key_skills == []
    assert tailored.master == master


@pytest.mark.unit
def test_tailoring_is_lossless_and_the_check_catches_any_change(master):
    tailored = T.tailor(master, JOB)
    T.check_lossless(master, tailored)  # reordered only
    dropped = replace(tailored, master=T.Master(master.name, master.contact, [
        replace(s, blocks=[replace(b, bullets=b.bullets[:-1]) for b in s.blocks]) if s.title == 'Experience' else s
        for s in tailored.master.sections]))
    with pytest.raises(T.TailorError, match='does not match'):
        T.check_lossless(master, dropped)
    added = T.tailor(master, JOB)
    added.master.sections[1].blocks[0].bullets.append('Led a Kubernetes migration.')
    with pytest.raises(T.TailorError, match='does not match'):
        T.check_lossless(master, added)
    with pytest.raises(T.TailorError, match='key skills'):
        T.check_lossless(master, replace(tailored, key_skills=['Kubernetes']))
    swapped = T.tailor(master, JOB)
    swapped.master.sections[1].blocks.reverse()
    with pytest.raises(T.TailorError, match='order'):
        T.check_lossless(master, swapped)


@pytest.mark.unit
def test_text_in_the_master_cannot_inject_html_and_only_https_links_are_clickable():
    hostile = T.parse_master('# <b>Eve</b>\nhttps://ok.example/a?x=1&y=2 | javascript:alert(1) | https://x/ y\n\n'
                             '## Summary\n<script>alert(1)</script> & more\n\n## Skills\nTools: <img src=x>, Git\n')
    markup = T.to_html(T.tailor(hostile, 'Git'))
    assert '<script>' not in markup and '<img' not in markup and '<b>Eve' not in markup
    assert '&lt;script&gt;alert(1)&lt;/script&gt; &amp; more' in markup
    assert markup.count('<a href=') == 1 and 'href="https://ok.example/a?x=1&amp;y=2"' in markup
    assert 'javascript:alert(1)</a>' not in markup


@pytest.mark.unit
def test_the_company_folder_name_is_safe_on_every_system():
    assert T.company_folder('Adani Enterprises Limited') == 'Adani Enterprises Limited'
    assert T.company_folder('A/B <Co>.. & Sons') == 'A B Co .. & Sons'
    assert T.company_folder('Zo\u00eb \u00dcnal Pvt. Ltd.') == 'Zo\u00eb \u00dcnal Pvt. Ltd'
    assert T.company_folder('  Acme. ') == 'Acme' and T.company_folder('a\tb\u202ec') == 'a b c'
    assert len(T.company_folder('C' * 90)) == 60
    assert T.company_folder('../../evil') == 'evil'
    for nothing in ('..', '.', '', '   ', '///'):
        assert T.company_folder(nothing) == 'Unknown company'
    for hostile in ('../../evil', 'C:\\Windows\\System32', 'a|b?c*d', '<>"'):
        name = T.company_folder(hostile)
        assert name and not re.search(r'[\\/:*?"<>|]', name) and name not in ('.', '..'), hostile
    assert [T.company_folder(n) for n in ('CON', 'nul.txt', 'Com1', 'Console', 'Lpt10')] == [
        'CON_', 'nul.txt_', 'Com1_', 'Console', 'Lpt10']


@pytest.mark.unit
def test_the_resume_is_kept_under_company_then_job_with_your_own_file_name(tmp_path):
    path = T.resume_path(tmp_path, 'Acme & Co', '4484922562', 'Dev_Bhatt_ML_Resume.pdf')
    assert path == tmp_path / 'Acme & Co' / '4484922562' / 'Dev_Bhatt_ML_Resume.pdf'
    assert T.resume_path(tmp_path, 'Acme', 'x/../9', 'r.pdf') == tmp_path / 'Acme' / '9' / 'r.pdf'
    assert T.resume_path(tmp_path, '', 'abc', 'r.pdf') == tmp_path / 'Unknown company' / 'job' / 'r.pdf'
    assert T.resume_path(tmp_path, '../../x', '1', 'r.pdf').is_relative_to(tmp_path)


@pytest.mark.unit
def test_the_default_file_name_comes_from_the_persons_name():
    assert T.default_filename('Dev Bhatt') == 'Dev_Bhatt_Resume.pdf'
    assert T.default_filename('Zo\u00eb \u00dcnal') == 'Zoe_Unal_Resume.pdf'
    assert T.default_filename('') == 'Resume.pdf'
    long_name = T.default_filename('N' * 80)
    assert len(long_name) < 60 and re.fullmatch(r'[A-Za-z0-9_]+\.pdf', long_name)


@pytest.mark.unit
def test_the_job_title_and_company_are_read_from_a_public_job_page():
    page = ('<h2 class="top-card-layout__title font-sans"> Senior AI Engineer </h2><a class="topcard__org-name-link '
            'topcard__flavor--black-link" href="#"> Fulcrum Digital Inc </a>')
    assert T.parse_job_header(page) == ('Senior AI Engineer', 'Fulcrum Digital Inc')
    assert T.parse_job_header('<h1>Only a title</h1>') == ('Only a title', '')
    assert T.parse_job_header('') == ('', '') and T.parse_job_header('<p>x</p>') == ('', '')


class FakeRenderer:
    def __init__(self, error=None, content=b'%PDF-1.4 fake'):
        self.error, self.content, self.rendered = error, content, []

    async def render(self, markup, path):
        if self.error:
            raise self.error
        self.rendered.append(markup)
        Path(path).write_bytes(self.content)


@pytest.mark.unit
async def test_the_job_resume_is_checked_rendered_in_the_company_folder_under_your_own_file_name(master, tmp_path):
    renderer = FakeRenderer()
    tailor = T.ResumeTailor(master, renderer, tmp_path / 'resumes', 'Asha_Verma_ML_CV.docx')
    made = await tailor.for_job('4484922562', 'Acme & Co', JOB)
    assert made.path == tmp_path / 'resumes' / 'Acme & Co' / '4484922562' / 'Asha_Verma_ML_CV.pdf' and made.path.exists()
    assert made.note.startswith(
        'Resume tailored to this job (resumes/Acme & Co/4484922562/Asha_Verma_ML_CV.pdf); emphasised: ')
    assert 'asked for but not on your resume, so left out: ' in made.note and 'Docker' in made.note
    assert 'Key skills for this role' in renderer.rendered[0]
    other = await tailor.for_job('77', 'Acme & Co', JOB)  # a second job at the same company overwrites nothing
    assert other.path == tmp_path / 'resumes' / 'Acme & Co' / '77' / 'Asha_Verma_ML_CV.pdf'
    assert made.path.exists() and other.path.exists()
    assert T.ResumeTailor(master, renderer, tmp_path).filename == 'Asha_Verma_Resume.pdf'  # no original name known
    assert T.ResumeTailor(master, renderer, tmp_path, 'notes.txt').filename == 'notes.pdf'


@pytest.mark.unit
async def test_nothing_is_made_when_nothing_matches_and_failures_are_reported_not_hidden(master, tmp_path):
    renderer = FakeRenderer()
    assert await T.ResumeTailor(master, renderer, tmp_path).for_job('1', 'X', 'We want an accountant.') is None
    assert renderer.rendered == []
    with pytest.raises(T.TailorError, match='PDF could not be made'):
        await T.ResumeTailor(master, FakeRenderer(PlaywrightError('Browser closed')), tmp_path).for_job('1', 'X', JOB)
    with pytest.raises(T.TailorError, match='empty or too large'):
        await T.ResumeTailor(master, FakeRenderer(content=b''), tmp_path).for_job('1', 'X', JOB)
    with pytest.raises(T.TailorError, match='empty or too large'):
        await T.ResumeTailor(master, FakeRenderer(content=b'x' * (T.MAX_PDF_BYTES + 1)), tmp_path).for_job('1', 'X', JOB)


@pytest.mark.unit
async def test_a_real_pdf_has_selectable_text_in_the_tailored_order(master, tmp_path):
    async with T.PdfRenderer() as renderer:
        made = await T.ResumeTailor(master, renderer, tmp_path).for_job('55', 'Acme', JOB)
    reader = PdfReader(str(made.path))
    text = '\n'.join(page.extract_text() for page in reader.pages)
    assert made.path.stat().st_size < T.MAX_PDF_BYTES and len(reader.pages) == 1
    assert text.startswith('Asha Verma\nasha@example.com')
    assert 'Key skills for this role: Python, FastAPI, LangChain, LLMs, AWS' in text
    assert text.index('Built RAG chatbots with LangChain') < text.index('Managed a team of 6')
    assert text.index('Support Chatbot') < text.index('Invoice Reader')
    assert 'Senior ML Engineer – Acme Corp' in text and 'Apr 2024 – Present | Pune' in text.replace('\n', ' ')
    for lacking in ('Docker', 'Kubernetes', 'Terraform'):
        assert lacking not in text

CV_JOB = ('We need a Computer Vision engineer for object detection and OCR on documents, using PyTorch. '
          'Docker and Kubernetes are a plus.')

PLAN = {
    'requirements': [{'requirement': 'Computer Vision', 'match': 'adjacent', 'evidence': ['s1.b0.u2']},
                     {'requirement': 'OCR', 'match': 'direct', 'evidence': ['s4.b0.u0']},
                     {'requirement': 'Kubernetes', 'match': 'gap', 'evidence': []}],
    'summary': [{'id': 's0.b0.l0', 'text': 'Machine Learning Engineer who builds LLM, NLP and Computer Vision systems.'}],
    'bullets': [
        # related to OCR in the same role: kept
        {'id': 's1.b0.u2', 'text': 'Trained PyTorch Computer Vision models for OCR.',
         'added': [{'term': 'Computer Vision', 'anchor': 'OCR'}]},
        # the number changed: not used
        {'id': 's1.b0.u0', 'text': 'Managed a team of 12 engineers and ran sprint planning.', 'added': []},
        # OCR is not in this role: not used
        {'id': 's1.b1.u0', 'text': 'Wrote SQL reports for finance with object detection.',
         'added': [{'term': 'object detection', 'anchor': 'OCR'}]},
        # names Docker without declaring it: not used
        {'id': 's4.b0.u0', 'text': 'Built an OCR pipeline with Tesseract and Docker.', 'added': []},
    ],
    'bullet_order': [{'id': 's1.b0', 'items': ['s1.b0.u2', 's1.b0.u1', 's1.b0.u0']},
                     {'id': 's1.b1', 'items': ['s1.b1.u0']}],  # the 2nd is incomplete
    'project_order': [{'id': 's4', 'items': ['s4.b1', 's4.b0']}],
    'skills': [{'id': 's3.b0.l2', 'items': ['PyTorch/Keras', 'Computer Vision', 'Kubernetes', 'Machine Learning']}],
    'key_skills': ['PyTorch/Keras', 'Computer Vision', 'Kubernetes'],
}


@pytest.mark.unit
def test_ai_changes_are_kept_only_when_they_add_related_skills_and_keep_every_fact(master):
    from linkedin_scraper import llm_tailor as L
    made = L.apply_plan(master, CV_JOB, L.TailoringPlan.model_validate(PLAN))
    result = made.tailored.master
    acme, beta = result.sections[1].blocks
    assert acme.bullets[0] == 'Trained PyTorch Computer Vision models for OCR.'
    assert 'Managed a team of 6 engineers and ran sprint planning.' in acme.bullets
    assert beta.bullets == master.sections[1].blocks[1].bullets
    assert headings(result, 'projects') == ['Support Chatbot', 'Invoice Reader']
    assert result.sections[4].blocks[1].bullets[0] == 'Built an OCR pipeline with Tesseract.'
    assert result.sections[0].blocks[0].lines[0].endswith('NLP and Computer Vision systems.')
    skills = result.sections[3].blocks[0].lines[2]
    assert skills.startswith('Skills: PyTorch/Keras, Computer Vision, Machine Learning, NLP')  # nothing dropped
    assert 'Kubernetes' not in skills and 'AWS' in skills
    assert made.tailored.key_skills == ['PyTorch/Keras', 'Computer Vision']
    assert made.added == [('Computer Vision', 'OCR')]
    assert {where for where, _ in made.kept} == {'s1.b0.u0', 's1.b1.u0', 's4.b0.u0', 's3.b0.l2'}
    assert made.coverage['gap'] == 1 and 'Kubernetes' in made.gaps
    assert 'related skills added: Computer Vision (from OCR)' in made.note() and 'covers 2/3' in made.note()
    for section, original in zip(result.sections, master.sections):  # headings, companies and dates are untouched
        assert sorted(b.heading for b in section.blocks) == sorted(b.heading for b in original.blocks)
    L.check_faithful(master, result)


@pytest.mark.unit
def test_an_ai_resume_that_moves_roles_is_refused(master):
    from linkedin_scraper import llm_tailor as L
    moved = replace(master, sections=[replace(master.sections[1], blocks=master.sections[1].blocks[::-1])
                                      if i == 1 else s for i, s in enumerate(master.sections)])
    with pytest.raises(T.TailorError, match='roles or projects'):
        L.check_faithful(master, moved)


@pytest.fixture
def mock_tailoring_api(monkeypatch):
    def stub(reply, *statuses):
        requests = []
        codes = iter(statuses)

        def fake_post(url, headers, json, timeout):
            requests.append(deepcopy(json))
            return Mock(status_code=next(codes), text='test response',
                        **{'json.return_value': {'choices': [{'message': {'content': reply}}]}})

        monkeypatch.setattr(llm_module.requests, 'post', fake_post)
        return requests

    return stub


@pytest.mark.unit
@pytest.mark.parametrize('statuses', [(200,), (400, 200)])
async def test_the_ai_resume_uses_the_generated_schema_and_is_rendered(master, tmp_path, mock_tailoring_api, statuses):
    from linkedin_scraper import llm_tailor as L

    sent = mock_tailoring_api(json.dumps(PLAN), *statuses)
    renderer = FakeRenderer()
    llm = L.LlmTailor(llm_module.LLMClient.openai('test-key'))
    made = await T.ResumeTailor(master, renderer, tmp_path, llm=llm).for_job('9', 'Acme', CV_JOB)
    assert made is not None
    assert made.note.startswith('Resume tailored by AI to this job') and made.details
    assert 'Trained PyTorch Computer Vision models for OCR.' in renderer.rendered[0]
    user_message = sent[0]['messages'][1]['content']
    assert '"id": "s1.b0.u2"' in user_message and CV_JOB in user_message

    schema = L.TailoringPlan.model_json_schema()
    assert sent[0]['response_format'] == {
        'type': 'json_schema', 'json_schema': {'name': 'TailoringPlan', 'strict': True, 'schema': schema},
    }
    for obj in [schema, *schema['$defs'].values()]:
        assert obj['additionalProperties'] is False
        assert set(obj['required']) == set(obj['properties'])
    assert len(sent) == len(statuses)
    if len(statuses) == 2:
        assert 'response_format' not in sent[1]
        assert json.dumps(schema) in sent[1]['messages'][0]['content']


@pytest.mark.unit
@pytest.mark.parametrize(('reply', 'status', 'reason'), [
    ({**PLAN, 'bullets': [{'id': 's1.b0.u2', 'text': 42, 'added': []}]}, 200,
     'The AI reply did not match the tailoring schema'),
    ({**PLAN, 'bullet_order': {'s1.b0': ['s1.b0.u2']}}, 200, 'The AI reply did not match the tailoring schema'),
    (PLAN, 500, 'AI tailoring failed: OpenAI returned HTTP 500'),
])
async def test_an_invalid_ai_reply_falls_back_to_keyword_reordering(master, tmp_path, mock_tailoring_api,
                                                                   reply, status, reason):
    from linkedin_scraper import llm_tailor as L

    mock_tailoring_api(json.dumps(reply), status)
    renderer = FakeRenderer()
    llm = L.LlmTailor(llm_module.LLMClient.openai('test-key'))
    made = await T.ResumeTailor(master, renderer, tmp_path, llm=llm).for_job('9', 'Acme', JOB)
    assert made is not None
    assert made.note.startswith(reason) and 'Reordered instead.' in made.note
    assert renderer.rendered == [T.to_html(T.tailor(master, JOB))]
