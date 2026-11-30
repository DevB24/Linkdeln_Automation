import pytest

from linkedin_scraper.facts import (Facts, derive_facts, fact_answer, parse_fact, plausible, topics_in,
                                    validate_facts)

YES_NO = ['Yes', 'No']
FACTS = Facts({'current_ctc_lpa': 12.0, 'expected_ctc_lpa': 16.0, 'notice_period_days': 30, 'city': 'Vadodara',
               'relocate': True, 'pay_unit': 'lpa'}, ('onsite', 'remote'))


def ask(question, options=(), facts=FACTS):
    return fact_answer(facts, question, list(options))


@pytest.mark.unit
@pytest.mark.parametrize('question, topics', [
    ('What is your Current CTC (in LPA).?', ['current_ctc']),
    ("What's your Expected CTC?", ['expected_ctc']),
    ('1.What is your current CTC?', ['current_ctc']),
    ('May Know your current/latest CTC annual?', ['current_ctc']),
    ('Please mention your expected annual CTC in INR.', ['expected_ctc']),
    ('What is your expectation on Compensation?', ['expected_ctc']),
    ('What is your notice period?', ['notice']),
    ('Please mention your Notice Period in Days.', ['notice']),
    ('In how many days you can join once offered a role?', ['notice']),
    ('How soon/how many days you can join new company after offer is released?', ['notice']),
    ('Are you immediate joiner ?', ['immediate']),
    ('We must fill this position urgently. Can you start immediately?', ['immediate']),
    ('Are you comfortable working in an onsite setting?', ['onsite']),
    ('Willing to work for 5.5 days WFO? in Ahmedabad?', ['onsite']),
    ("Are you comfortable commuting to this job's location?", ['onsite']),
    ('Are you able to work hybrid from Pune, India?', ['hybrid']),
    ("Are you comfortable relocating to Ahmedabad, Gujarat? It's an on-time opportunity.", ['relocate']),
    ('Are you comfortable working full-time from the Pune office (Work From Office), and can you join immediately '
     'or within 15 days?', ['immediate', 'onsite']),
    ('Location (city)', ['city']),
    ('What is your current city?', ['city']),
])
def test_topics_in_real_questions(question, topics):
    assert topics_in(question) == topics


@pytest.mark.unit
@pytest.mark.parametrize('question', [
    'Are you currently serving your notice period in days.?',
    'Are you comfortable to work onsite in UK time shift (4:00 PM to 1:00 AM IST).?',
    'How many years of work experience do you have with Python?',
    'Do you have a current CTC letter?',
    'What is your highest level of education?',
])
def test_questions_that_are_not_stable_facts_have_no_topic(question):
    assert topics_in(question) == [] or fact_answer(FACTS, question, YES_NO) is None


@pytest.mark.unit
def test_pay_follows_the_unit_the_form_states():
    assert ask('What is your Current CTC (in LPA).?') == '12'
    assert ask('Expected CTC in LPA') == '16'
    assert ask('Please mention your expected annual CTC in INR.') == '1600000'
    assert ask('Current CTC (per Annum)') == '12'  # unit unstated, so the saved pay_unit decides
    assert ask('Current CTC (per month)') is None
    assert ask('Expected salary in USD') is None
    no_unit = Facts({'current_ctc_lpa': 12.0})
    assert ask('Current CTC (per Annum)', facts=no_unit) is None  # never guess the unit
    assert ask('Current CTC in LPA', facts=no_unit) == '12'
    rupees = Facts({'current_ctc_lpa': 12.5, 'pay_unit': 'inr'})
    assert ask('Current CTC (per Annum)', facts=rupees) == '1250000'


@pytest.mark.unit
def test_pay_ranges_pick_the_bracket_that_contains_the_amount():
    options = ['Select an option', 'Below 5 LPA', '5-10 LPA', '10-15 LPA', '15+ LPA']
    assert ask('What is your current CTC?', options) == '10-15 LPA'
    assert ask('What is your expected CTC?', options) == '15+ LPA'
    assert ask('What is your current CTC?', ['Up to 1000000', '1000001-2000000']) is None


@pytest.mark.unit
def test_notice_period_in_the_unit_asked():
    assert ask('What is your official notice period?') == '30'
    assert ask('Notice period in days?') == '30'
    assert ask('Notice period in months?') == '1'
    assert ask('Notice period in weeks?') is None  # 30 days is not a whole number of weeks
    options = ['Immediate', '15 days', '30 days', '60 days', '90 days']
    assert ask('What is your notice period?', options) == '30 days'
    assert ask('What is your notice period?', ['Less than 1 month', '1 month', '2 months', '3 months']) == '1 month'
    assert ask('What is your notice period?', options, Facts({'notice_period_days': 0})) == 'Immediate'
    assert ask('What is your notice period?', options, Facts()) is None


@pytest.mark.unit
def test_willingness_follows_what_you_searched_for():
    assert ask('Are you comfortable working in an onsite setting?', YES_NO) == 'Yes'
    assert ask('Willing to work for 5.5 days WFO? in Ahmedabad?', YES_NO) == 'Yes'
    assert ask('Are you able to work hybrid from Pune?', YES_NO) == 'Yes'
    remote_only = Facts({}, ('remote',))
    assert ask('Are you comfortable working in an onsite setting?', YES_NO, remote_only) is None
    assert ask('Are you open to remote work?', YES_NO, remote_only) == 'Yes'
    assert ask('Are you comfortable to work onsite in UK time shift?', YES_NO) is None


@pytest.mark.unit
@pytest.mark.parametrize('question', [
    'Do you mind working onsite?',
    'Are you unwilling to work from office?',
    'Would working onsite be a problem for you?',
    'Is working from the office a concern?',
])
def test_reversed_wordings_are_never_answered_from_willingness(question):
    assert ask(question, YES_NO) is None


@pytest.mark.unit
def test_immediate_joining_is_only_claimed_when_the_notice_allows_it():
    assert ask('Are you immediate joiner?', YES_NO) is None  # 30 days notice
    assert ask('Are you immediate joiner?', YES_NO, Facts({'notice_period_days': 0})) == 'Yes'
    both = 'Are you comfortable working from the Pune office, and can you join immediately or within 15 days?'
    assert ask(both, YES_NO) is None
    assert ask(both, YES_NO, Facts({'notice_period_days': 15}, ('onsite',))) == 'Yes'


@pytest.mark.unit
def test_relocation_and_city():
    q = 'Are you comfortable relocating to Ahmedabad?'
    assert ask(q, YES_NO) == 'Yes'
    assert ask(q, YES_NO, Facts({'relocate': False})) == 'No'
    assert ask(q, YES_NO, Facts()) is None
    assert ask('Location (city)') == 'Vadodara'
    assert ask('Location (city)', facts=Facts()) is None


@pytest.mark.unit
def test_parse_and_validate_facts():
    assert parse_fact('current_ctc_lpa', '12') == 12 and parse_fact('current_ctc_lpa', '1200000') == 12
    assert parse_fact('current_ctc_lpa', '8.5 LPA') == 8.5 and parse_fact('current_ctc_lpa', '9,00,000') == 9
    assert parse_fact('notice_period_days', '30 days') == 30 and parse_fact('notice_period_days', 'Immediate') == 0
    assert parse_fact('relocate', 'Yes') is True and parse_fact('relocate', 'no') is False
    assert parse_fact('city', 'Vadodara') == 'Vadodara' and parse_fact('pay_unit', 'INR') == 'inr'
    for key, bad in (('current_ctc_lpa', 'a lot'), ('current_ctc_lpa', '0'), ('notice_period_days', '2 months'),
                     ('relocate', 'maybe'), ('city', '12345'), ('pay_unit', 'usd')):
        with pytest.raises(ValueError):
            parse_fact(key, bad)
    validate_facts({'current_ctc_lpa': 12.0, 'relocate': True, 'city': 'Pune'})
    for bad in ({'salary': 1}, {'relocate': 'maybe'}, [], {'notice_period_days': 999}):
        with pytest.raises(ValueError):
            validate_facts(bad)


@pytest.mark.unit
def test_facts_are_derived_from_the_answers_you_already_typed():
    answers = {
        'How many years of work experience do you have with Data Science.?': '5',
        'Are you currently serving your notice period in days.?': '30',
        'What is your official or un-served notice period (in days).?': '30',
        'What is your Current CTC (in LPA).?': '1200000',
        'What is your Expected CTC (in LPA).?': '1600000',
        'Current CTC?': '12', 'Expected CTC?': '16', 'Notice period?': '30',
        'Age Group?': '25',
    }
    assert derive_facts(answers) == {
        'notice_period_days': 30, 'current_ctc_lpa': 12.0, 'expected_ctc_lpa': 16.0, 'pay_unit': 'lpa',
    }


@pytest.mark.unit
def test_pay_unit_is_not_guessed_from_mixed_evidence():
    assert 'pay_unit' not in derive_facts({'Current CTC?': '12', 'Expected CTC?': '1600000'})
    assert 'pay_unit' not in derive_facts({'What is your Current CTC (in LPA)?': '12'})


@pytest.mark.unit
def test_rupees_typed_for_a_lakhs_question_are_rejected_not_submitted():
    assert not plausible('What is your Current CTC (in LPA).?', '1200000')
    assert plausible('What is your Current CTC (in LPA).?', '12')
    assert plausible('What is your Current CTC?', '1200000')
    assert plausible('What is your notice period?', 'thirty')


@pytest.mark.unit
def test_lakhs_typed_for_a_rupees_question_are_rejected_too():
    # Fancall asked "Please enter your current ctc in INR"; a saved "12" would tell the employer 12 rupees.
    assert not plausible('Please enter your current ctc in INR', '12')
    assert not plausible('Please enter your expected ctc in INR', '16 LPA')
    assert plausible('Please enter your current ctc in INR', '1200000')
    assert plausible('Please enter your current ctc in INR', '1,200,000')
    assert plausible('Please enter your monthly ctc in INR', '12')  # another unit: cannot judge, so do not interfere
    assert plausible('Current CTC?', '12')
    facts = Facts({'current_ctc_lpa': 12.0, 'expected_ctc_lpa': 16.0, 'pay_unit': 'lpa'})
    assert fact_answer(facts, 'Please enter your current ctc in INR', []) == '1200000'
    assert fact_answer(facts, 'Please enter your expected ctc in INR', []) == '1600000'


@pytest.mark.unit
def test_days_typed_for_a_months_or_weeks_notice_question_are_rejected():
    assert not plausible('Notice period (in months)', '30')
    assert not plausible('What is your notice period in weeks?', '30')
    assert plausible('Notice period (in months)', '1')
    assert plausible('Notice period (in days)', '30')
    assert plausible('Notice period?', '30')
    facts = Facts({'notice_period_days': 30})
    assert fact_answer(facts, 'Notice period (in months)', []) == '1'
