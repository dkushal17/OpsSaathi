"""Checks the steps from question to answer, with a pretend AI. Needs no key and no internet.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add a tool, change the steps, or change the source and number checks.
The pretend AI says what each test tells it to, so mistakes by the AI can be tried on purpose.
These tests don't show how good the real AI's answers are.
"""
from contextlib import closing
from datetime import date, timedelta

import pytest

from app.actions.find_claim import find_claim
from app.actions.propose import Proposal
from app.assistant import answer
from app.assistant.answer import (DONT_KNOW_CLAIMS, DONT_KNOW_OTHER, ONE_CHANGE, WELCOME, WHAT_NEXT,
                                  answer_question)
from app.assistant.check_answer import describe_older_version, find_problem, mentions_amount, mentions_time, numbers_in
from app.assistant.llm import AIError
from app.assistant.tools import IS_IT_ENOUGH, NOT_CLEAR, NUMBER_OF_DAYS, list_tools
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

SECOND_REPORT = "Second surveyor report"
SECTIONS = [
    {"document": "STS-01 v1.0", "sop_name": "Claim Status", "section": "A. Closing",
     "text": "Close the claim after 30 days."},
    {"document": "SVC-01 v1.0", "sop_name": "Service Times", "section": "B. Payment",
     "text": "Finance pays within 7 days."},
]


@pytest.fixture(scope="module")
def connection(tmp_path_factory):
    file = tmp_path_factory.mktemp("answer") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
        opened.execute("PRAGMA query_only = ON")  # from here, any attempt to save fails the test
        yield opened


@pytest.fixture
def ai(monkeypatch):
    """The pretend AI. Set ai["choices"] and ai["reply"]. ai["seen"] holds what it was sent,
    and ai["searched"] what was searched for."""
    plan = {"choices": [], "reply": {}, "sections": SECTIONS, "seen": [], "searched": []}

    def choose_tools(instructions, text, tools):
        plan["seen"].append(text)
        return plan["choices"]

    def write_json(instructions, text, schema):
        plan["seen"].append(text)
        return plan["reply"]
    monkeypatch.setattr(answer, "choose_tools", choose_tools)
    monkeypatch.setattr(answer, "write_json", write_json)
    monkeypatch.setattr(answer, "search", lambda connection, query: plan["searched"].append(query) or plan["sections"])
    return plan


def reply(text, *source_numbers, can_answer=True):
    return {"can_answer": can_answer, "answer": text, "source_numbers": list(source_numbers)}


def choose_search(query="When can we close the claim?", topic="claims work"):
    return [("search_sops", {"query": query, "topic": topic})]


def choose_documents(**details):
    return [("get_claim_requirements", details)]


# --- Limits: code decides ---

@pytest.mark.parametrize("question, amount, start", [
    ("Motor damage claim of exactly 5 lakh, second surveyor report?", 500_000, "No"),
    ("Motor damage claim of ₹5,00,001, second surveyor report?", 500_001, "Yes"),  # CLM-1005
])
def test_exact_limits_are_answered_without_a_second_ai_call(connection, ai, question, amount, start):
    ai["choices"] = choose_documents(claim_types=["motor_own_damage"], amount=amount, document=SECOND_REPORT)
    result = answer_question(connection, question)
    assert result.kind == "answer" and result.text.startswith(start)
    assert {"document": "MOT-01 v2.0", "section": "3. Documents for own damage claims"} in result.sources
    assert "MOT-01 v1.0 is no longer used" in result.text
    assert len(ai["seen"]) == 1


@pytest.mark.parametrize("amount", [600_000, -500_000, "500000", 500_000.5])
def test_an_amount_that_staff_did_not_write_is_not_used(connection, ai, amount):
    ai["choices"] = choose_documents(claim_types=["motor_own_damage"], amount=amount, document=SECOND_REPORT)
    result = answer_question(connection, "Motor damage claim of 5 lakh, second surveyor report?")
    assert result.kind == "ask" and "amount" in result.text


def test_an_amount_from_an_earlier_staff_message_can_be_used(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_own_damage"], amount=500_001, document=SECOND_REPORT)
    earlier = [("Staff", "I have a motor claim of ₹5,00,001"), ("Assistant", "What is your question?")]
    assert answer_question(connection, "Second surveyor report?", earlier).text.startswith("Yes")
    assert "₹5,00,001" in ai["seen"][0]


def test_an_amount_only_the_assistant_wrote_is_not_used(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_own_damage"], amount=500_001, document=SECOND_REPORT)
    earlier = [("Assistant", "For example ₹5,00,001")]
    assert answer_question(connection, "Second surveyor report?", earlier).kind == "ask"


@pytest.mark.parametrize("claim_types", [["motor_theft"], []])  # without a type, the document shows which claim it is
def test_is_one_document_enough_gets_the_whole_list(connection, ai, claim_types):
    ai["choices"] = choose_documents(claim_types=claim_types, document="FIR copy", wanted=IS_IT_ENOUGH)
    result = answer_question(connection, "Only the FIR copy has come. Is that okay?")
    assert result.text.startswith("FIR copy: needed for any amount.") and "Both vehicle keys" in result.text


def test_an_unknown_document_shows_the_whole_list_and_never_says_no(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_theft"], document="Police letter")
    result = answer_question(connection, "Do we need a police letter for a theft?")
    assert not result.text.startswith("No") and "FIR copy" in result.text


def test_a_document_without_a_claim_type_says_which_claims_need_it(connection, ai):
    ai["choices"] = choose_documents(document="FIR copy")
    result = answer_question(connection, "FIR")
    assert result.kind == "answer" and "motor theft claim" in result.text and "health" not in result.text


@pytest.mark.parametrize("claim_types", [[], ["travel"], None])
def test_an_unknown_claim_type_is_asked_for(connection, ai, claim_types):
    ai["choices"] = choose_documents(claim_types=claim_types)
    assert answer_question(connection, "Which documents?").kind == "ask"


@pytest.mark.parametrize("bad_date", ["14/12/2026", "2026-02-30", "", None, 20261214])
def test_a_badly_written_date_is_asked_for(connection, ai, bad_date):
    ai["choices"] = [("check_reporting_time", {
        "claim_types": ["motor_own_damage"], "event_date": "2026-12-10", "reported_date": bad_date})]
    assert answer_question(connection, "Accident on 10 December 2026. Is it late?").kind == "ask"


def choose_dates(event, reported):
    return [("check_reporting_time", {
        "claim_types": ["health_illness"], "event_date": str(event), "reported_date": str(reported)})]


def test_dates_that_staff_wrote_are_used(connection, ai):
    ai["choices"] = choose_dates("2026-12-01", "2026-12-17")
    result = answer_question(connection, "Discharged on 1 December 2026, told us on 17/12/2026. Late?")
    assert result.kind == "answer" and "claim is late" in result.text


def test_dates_that_the_ai_worked_out_are_not_used(connection, ai):
    ai["choices"] = choose_dates("2026-12-13", "2026-12-28")
    result = answer_question(connection, "Discharge was 15 days ago. Still in time?")
    assert result.kind == "ask" and "limit for a health illness claim is 15 days" in result.text
    assert "last day" not in result.text  # it would come from a date that staff never wrote
    assert result.sources[0] == {"document": "HLT-01 v1.0", "section": "2. Time to report a claim"}


def test_today_can_be_used_as_a_date(connection, ai):
    today = date.today()
    event = today - timedelta(days=2)
    ai["choices"] = choose_dates(event, today)
    assert answer_question(connection, f"Discharged on {event:%d/%m/%Y}, reported today.").kind == "answer"


# --- SOP answers: the AI writes, code checks ---

def test_the_ai_sees_which_sop_each_section_is_from(connection, ai):
    ai["choices"] = choose_search()
    answer_question(connection, "When can we close the claim?")
    assert "[2] SVC-01 v1.0 Service Times, B. Payment\nFinance pays within 7 days." in ai["seen"][1]


def test_a_good_answer_shows_only_the_cited_source(connection, ai):
    ai["choices"], ai["reply"] = choose_search(), reply("After 30 days.", 1)
    result = answer_question(connection, "When can we close the claim?")
    assert (result.kind, result.text) == ("answer", "After 30 days.")
    assert result.sources == [{"document": "STS-01 v1.0", "section": "A. Closing"}]


@pytest.mark.parametrize("bad_reply, reason", [
    (reply("After 30 days."), "no source"),
    (reply("After 30 days.", 3), "not among"),
    (reply("After 30 days.", 0), "not among"),
    (reply("After 30 days.", 1, 9), "not among"),
    (reply("After 10 days.", 1), "numbers"),
    (reply("After 7 days.", 1), "numbers"),         # 7 is only in the other section
    (reply("  ", 1), "empty"),
    (reply("After 30 days.", 1, can_answer=False), "do not answer"),
    ({}, "do not answer"),
])
def test_an_answer_that_fails_a_check_becomes_i_dont_know(connection, ai, bad_reply, reason):
    ai["choices"], ai["reply"] = choose_search(), bad_reply
    result = answer_question(connection, "When can we close the claim?")
    assert (result.kind, result.text, result.sources) == ("dont_know", DONT_KNOW_CLAIMS, [])
    assert reason in result.reason


MOTOR_LIMITS = {"document": "MOT-01 v2.0", "sop_name": "Motor Claims", "section": "3. Documents for own damage claims",
                "text": "Above ₹5,00,000 | a second surveyor report"}


@pytest.mark.parametrize("question", ["Does a 4 lakh motor claim need two surveyors?",
                                      "Does a four lakh motor claim need two surveyors?",
                                      "Does a motor claim of ₹4,00,000 need two surveyors?"])
def test_if_the_ai_picks_search_for_a_limit_the_rules_are_shown_instead(connection, ai, question):
    ai["choices"], ai["sections"] = choose_search(question), [MOTOR_LIMITS]
    ai["reply"] = reply("Yes, it needs two surveyors.", 1)  # wrong on purpose
    result = answer_question(connection, question)
    assert "Yes" not in result.text
    assert "claims above ₹5,00,000: Second surveyor report" in result.text
    assert result.sources == [{"document": "MOT-01 v2.0", "section": "3. Documents for own damage claims"}]


MOTOR_TIME = {"document": "MOT-01 v2.0", "sop_name": "Motor Claims", "section": "2. Time to report a claim",
              "text": "Report within 3 days"}


@pytest.mark.parametrize("question", ["The accident was 5 days ago. Still in time?",
                                      "The accident was two weeks back. Still in time?",
                                      "The accident was yesterday. Still in time?"])
def test_if_the_ai_picks_search_for_days_the_limit_is_shown_and_dates_are_asked(connection, ai, question):
    ai["choices"], ai["sections"] = choose_search(question), [MOTOR_TIME]
    ai["reply"] = reply("Yes, still in time.", 1)
    result = answer_question(connection, question)
    assert result.kind == "ask" and "Yes" not in result.text
    assert "limit for a motor claim is 3 days" in result.text and "Please tell me the date" in result.text


@pytest.mark.parametrize("belief, start", [
    ("customers have 7 days to report", "No, the limit is not 7 days. The limit for a motor claim is 3 days"),
    ("customers have 3 days to report", "Yes, the limit is 3 days."),
])
def test_what_staff_believe_about_a_time_limit_is_checked_by_code(connection, ai, belief, start):
    ai["choices"], ai["sections"] = choose_search("Time limit to report a stolen car?"), [MOTOR_TIME]
    ai["choices"][0][1]["belief"] = belief
    ai["reply"] = reply("The AI's answer.", 1)
    result = answer_question(connection, f"My senior says {belief}. Right?")
    assert result.kind == "answer" and result.text.startswith(start)


@pytest.mark.parametrize("belief, question, kind, start", [
    ("customers have 7 days", "I heard customers have 7 days. Right?", "answer",
     "No, the limit is not 7 days. The limit for a motor theft claim is 3 days"),
    ("customers have 3 days", "I heard customers have 3 days. Right?", "answer", "Yes, the limit is 3 days."),
    (None, "It was reported 5 days after the theft. Late?", "ask", "The limit for a motor theft claim is 3 days"),
    ("customers have 9 days", "I heard customers have 7 days. Right?", "ask", "The limit"),  # staff never wrote 9
    ("customers have a week", "I heard customers have a week. Right?", "ask", "The limit"),  # no clear number
])
def test_a_belief_is_also_checked_in_the_reporting_time_tool(connection, ai, belief, question, kind, start):
    ai["choices"] = [("check_reporting_time", {"claim_types": ["motor_theft"], "belief": belief})]
    result = answer_question(connection, question)
    assert result.kind == kind and result.text.startswith(start)


@pytest.mark.parametrize("wanted, question, kind", [
    ("the number of days allowed", "How many days to report a stolen car?", "answer"),
    ("in time or late", "Is this theft claim late?", "ask"),
    (None, "Is this theft claim late?", "ask"),
    ("the number of days allowed", "The theft was 5 days ago. Still in time?", "ask"),  # the AI is wrong: this is one claim
])
def test_dates_are_asked_for_only_if_the_question_is_about_one_claim(connection, ai, wanted, question, kind):
    ai["choices"] = [("check_reporting_time", {"claim_types": ["motor_theft"], "wanted": wanted})]
    result = answer_question(connection, question)
    assert result.kind == kind and "limit for a motor theft claim is 3 days" in result.text
    assert ("Please tell me" in result.text) == (kind == "ask")
    assert {"document": "MOT-01 v2.0", "section": "2. Time to report a claim"} in result.sources


def test_a_general_question_without_a_claim_type_asks_for_it(connection, ai):
    ai["choices"] = [("check_reporting_time", {"wanted": "the number of days allowed"})]
    assert answer_question(connection, "How many days to report?").kind == "ask"


def test_dates_win_over_a_belief(connection, ai):
    ai["choices"] = choose_dates("2026-12-01", "2026-12-17")
    ai["choices"][0][1]["belief"] = "20 days is fine"
    question = "Discharged 1 December 2026, told us 17 December 2026. I heard 20 days is fine. Right?"
    assert "claim is late" in answer_question(connection, question).text


def test_other_beliefs_are_shown_to_the_ai(connection, ai):
    ai["choices"], ai["reply"] = choose_search(), reply("No, after 30 days.", 1)
    ai["choices"][0][1]["belief"] = "we can close it after 10 days"
    assert answer_question(connection, "I heard we can close it after 10 days. True?").text == "No, after 30 days."
    assert "Staff believe: we can close it after 10 days" in ai["seen"][-1]


def test_missing_dates_are_still_asked_for_when_another_part_is_answered(connection, ai):
    question = "Which theft documents? And it was 5 days ago, still in time?"
    ai["choices"], ai["sections"] = choose_documents(claim_types=["motor_theft"]) + choose_search(question), [MOTOR_TIME]
    ai["reply"] = reply("Yes, still in time.", 1)
    result = answer_question(connection, question)
    assert result.kind == "ask" and "FIR copy" in result.text and "Please tell me the date" in result.text


@pytest.mark.parametrize("question, section", [
    ("How many days do customers have to report an accident?", MOTOR_TIME),  # nothing to compare
    ("Who sends the second surveyor?", MOTOR_LIMITS),                     # no amount
    ("When do we close a 4 lakh claim?", SECTIONS[0]),                    # this section has no amount rule
    ("Who sends the second surveyor for CLM-1005?", MOTOR_LIMITS),        # a claim number is not an amount
    ("Who replies to TKT-501 about a stolen car?", MOTOR_TIME),           # and a ticket number is not a number of days
])
def test_the_backup_leaves_other_answers_alone(connection, ai, question, section):
    ai["choices"], ai["sections"], ai["reply"] = choose_search(question), [section], reply("The AI's answer.", 1)
    assert answer_question(connection, question).text.startswith("The AI's answer.")


def test_an_answer_may_repeat_a_number_that_staff_wrote(connection, ai):
    ai["choices"], ai["reply"] = choose_search(), reply("Yes, 45 days is more than the 30 days needed.", 1)
    assert answer_question(connection, "We waited 45 days. Can we close it?").kind == "answer"


def test_nothing_found_means_the_ai_is_not_asked_to_write(connection, ai):
    ai["choices"], ai["sections"] = choose_search(), []
    assert answer_question(connection, "Flood damage?").text == DONT_KNOW_CLAIMS
    assert len(ai["seen"]) == 1


def test_only_claims_questions_can_be_sent_to_the_claims_manager(connection, ai):
    ai["choices"], ai["sections"] = choose_search("WiFi password?", "something else"), []
    result = answer_question(connection, "WiFi password?")
    assert (result.text, result.proposal) == (DONT_KNOW_OTHER, None)
    ai["choices"] = choose_search("Is flood damage covered?")
    result = answer_question(connection, "Is flood  damage covered?")
    assert (result.text, result.proposal) == (
        DONT_KNOW_CLAIMS, Proposal("manager_question", description="Is flood damage covered?"))


def test_a_follow_up_question_goes_to_the_manager_with_its_meaning(connection, ai):
    ai["choices"], ai["sections"] = choose_search("Which documents does a truck claim need?"), []
    earlier = [("Staff", "Which documents does a car claim need?"), ("Assistant", "RC copy")]
    result = answer_question(connection, "And for a truck?", earlier)
    assert result.proposal.description == "And for a truck? (in full: Which documents does a truck claim need?)"
    ai["choices"] = choose_search("Can we pay in cash")  # only the question mark is gone
    assert answer_question(connection, "Can we pay in cash?", earlier).proposal.description == "Can we pay in cash?"


def test_a_limit_that_cannot_be_checked_can_be_sent_to_the_manager(connection, ai):
    """MOT-01 v2.0 started on 1 July 2026, so its limit may not apply to this claim."""
    ai["choices"] = [("check_reporting_time", {
        "claim_types": ["motor_theft"], "event_date": "2026-06-01", "reported_date": "2026-06-05"})]
    question = "Theft on 1 June 2026, reported on 5 June 2026. Late?"
    result = answer_question(connection, question)
    assert (result.kind, result.proposal) == ("dont_know", Proposal("manager_question", description=question))


def test_no_tool_chosen_still_searches(connection, ai):
    ai["reply"] = reply("After 30 days.", 1)
    assert answer_question(connection, "When can we close the claim?").kind == "answer"


def test_two_questions_in_one_message_get_both_answers(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_theft"]) + choose_search()
    ai["reply"] = reply("After 30 days.", 1)
    result = answer_question(connection, "Which theft documents, and when can we close it?")
    assert "FIR copy" in result.text and "After 30 days." in result.text
    assert [source["document"] for source in result.sources] == ["MOT-01 v2.0", "STS-01 v1.0"]


def test_a_part_that_the_ai_drops_still_reaches_search_and_the_writing_step(connection, ai):
    ai["choices"] = choose_search("What to do if the discharge summary is lost?")
    answer_question(connection, "Patient lost the discharge summary. Register now or wait?")
    for text in (ai["searched"][0], ai["seen"][1]):
        assert "Register now or wait?" in text and "What to do if the discharge summary is lost?" in text


@pytest.mark.parametrize("rewritten", ["When can we close the claim?", "when can we close the claim"])
def test_the_same_question_is_not_sent_twice(connection, ai, rewritten):
    ai["choices"] = choose_search(rewritten)
    answer_question(connection, "When can we close the claim?")
    assert ai["searched"] == [rewritten]


def test_a_part_that_the_rules_answered_is_not_searched_again(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_theft"]) + choose_search()
    answer_question(connection, "Which theft documents, and when can we close it?")
    assert ai["searched"] == ["When can we close the claim?"]


def test_an_amount_that_the_ai_drops_still_brings_up_the_approved_limits(connection, ai):
    ai["choices"] = choose_search("Is a second surveyor report needed for a car claim?")
    ai["sections"] = [MOTOR_LIMITS]
    ai["reply"] = reply("Yes, always.", 1)
    assert "above ₹5,00,000: Second surveyor report" in answer_question(connection, "Car claim of 4 lakh, two reports?").text


def test_an_ai_failure_gives_its_message(connection, ai, monkeypatch):
    def fail(*_):
        raise AIError("The AI is too slow.")
    monkeypatch.setattr(answer, "choose_tools", fail)
    result = answer_question(connection, "When can we close the claim?")
    assert (result.kind, result.text) == ("error", "The AI is too slow.")


def test_an_empty_question_is_not_sent_to_the_ai(connection, ai):
    assert answer_question(connection, "  ").kind == "ask" and ai["seen"] == []


@pytest.mark.parametrize("greeting", ["hi", "Hello!", "  Good morning. ", "NAMASTE"])
def test_a_greeting_gets_a_friendly_reply_without_the_ai(connection, ai, greeting):
    result = answer_question(connection, greeting)
    assert (result.kind, result.text) == ("ask", WELCOME) and ai["seen"] == []


@pytest.mark.parametrize("message", ["no", "OK", "Thank you!", "cancel"])
def test_a_short_reply_never_prepares_a_change(connection, ai, message):
    """The real AI prepared the ticket after "no", because it must always pick a tool."""
    ai["choices"] = [PAYMENT]
    earlier = [("Staff", "Log a ticket for CLM-1006"), ("Assistant", "Please tell me what the problem is.")]
    result = answer_question(connection, message, earlier)
    assert (result.text, result.proposal) == (WHAT_NEXT, None) and ai["seen"] == []


def test_a_question_that_starts_with_a_greeting_is_still_answered(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_theft"])
    assert "FIR copy" in answer_question(connection, "Hi, which papers for a stolen car?").text


# --- Claims and changes: the AI only prepares. This database refuses every write ---

NOT_PAID = "The claim was approved, but the customer has not been paid."
APPROVE = ("propose_status_update", {"claim_id": "CLM-1010", "new_status": "Approved"})
PAYMENT = ("propose_ticket", {"claim_id": "CLM-1006", "category": "Payment issue", "description": NOT_PAID})
LOOK_UP = ("get_claim_status", {"claim_id": "CLM-1005"})


def test_a_claim_is_looked_up_by_code_with_one_ai_call(connection, ai):
    ai["choices"] = [LOOK_UP]
    result = answer_question(connection, "Which papers are still open for clm 1005?")
    assert result.kind == "answer" and "- Second surveyor report" in result.text
    assert "Harpreet" not in result.text           # this text can be sent to the AI again
    assert "no longer used" not in result.text     # the older SOP would only distract here
    assert len(ai["seen"]) == 1


def test_a_status_change_is_only_prepared(connection, ai):
    ai["choices"] = [APPROVE]
    result = answer_question(connection, "Please approve CLM-1010")
    assert (result.kind, result.proposal) == (
        "propose", Proposal("status_update", "CLM-1010", old_status="Under Review", new_status="Approved"))
    assert "Nothing is saved yet" in result.text and "Meena" not in result.text
    status = connection.execute("SELECT status FROM claims WHERE claim_id = 'CLM-1010'").fetchone()[0]
    assert status == "Under Review"


def test_a_ticket_is_only_prepared(connection, ai):
    ai["choices"] = [PAYMENT]
    result = answer_question(connection, "The customer of CLM-1006 still has no money. Log a ticket please")
    assert (result.kind, result.proposal) == (
        "propose", Proposal("ticket", "CLM-1006", category="Payment issue", description=NOT_PAID))
    assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 4


def test_a_change_that_is_not_allowed_cannot_be_confirmed(connection, ai):
    ai["choices"] = [("propose_status_update", {"claim_id": "CLM-1008", "new_status": "Under Review"})]
    result = answer_question(connection, "Please open CLM-1008 again")
    assert (result.kind, result.proposal) == ("blocked", None) and "final" in result.text
    assert result.sources == [{"document": "STS-01 v1.0", "section": "2. Allowed status changes"}]


@pytest.mark.parametrize("choice", [LOOK_UP, APPROVE, PAYMENT], ids=lambda choice: choice[0])
def test_a_claim_number_that_staff_did_not_write_is_asked_for(connection, ai, choice):
    ai["choices"] = [choice]
    result = answer_question(connection, "It is about the claim of Mr Gill")
    assert (result.kind, result.proposal) == ("ask", None) and "claim number" in result.text


def test_a_claim_number_from_an_earlier_staff_message_can_be_used(connection, ai):
    ai["choices"] = [PAYMENT]
    earlier = [("Staff", "How is CLM-1006 doing?"), ("Assistant", "It is approved.")]
    assert answer_question(connection, "Not paid yet. Log a ticket", earlier).proposal.claim_id == "CLM-1006"


@pytest.mark.parametrize("question, kind", [
    ("Log a complaint: the caller waited 40 minutes.", "propose"),             # there may be no claim yet
    ("Log a complaint for CLM-1007: the caller waited 40 minutes.", "ask"),   # the AI left the number out
])
def test_a_ticket_may_have_no_claim_only_if_staff_gave_none(connection, ai, question, kind):
    ai["choices"] = [("propose_ticket", {"category": "Complaint", "description": "The caller waited 40 minutes."})]
    assert answer_question(connection, question).kind == kind


def test_a_ticket_without_a_clear_problem_is_asked_about(connection, ai):
    ai["choices"] = [("propose_ticket", {
        "claim_id": "CLM-1009", "category": NOT_CLEAR, "description": "Log a ticket for CLM-1009"})]
    result = answer_question(connection, "Log a ticket for CLM-1009")
    assert (result.kind, result.proposal) == ("ask", None) and "what the problem is" in result.text


def test_a_number_that_the_ai_adds_to_a_ticket_is_refused(connection, ai):
    ai["choices"] = [("propose_ticket", {
        "claim_id": "CLM-1007", "category": "Complaint", "description": "The customer waited 10 days."})]
    result = answer_question(connection, "Log a complaint for CLM-1007, the customer waited very long")
    assert (result.kind, result.proposal) == ("ask", None) and "figures" in result.text


def test_two_changes_in_one_message_are_not_prepared(connection, ai):
    ai["choices"] = [APPROVE, PAYMENT]
    result = answer_question(connection, "Approve CLM-1010 and log a ticket for CLM-1006, not paid")
    assert (result.kind, result.text, result.proposal) == ("ask", ONE_CHANGE, None)


@pytest.mark.parametrize("choices, question, left_out", [
    ([APPROVE], "Approve CLM-1010 and clm 1003", "Not covered yet: CLM-1003."),       # what the real AI did
    ([LOOK_UP], "How are CLM-1005, CLM-1006 and CLM-1007 doing?", "Not covered yet: CLM-1006, CLM-1007."),
    ([("get_claim_status", {"claim_id": "1005"})], "How is CLM-1005 doing?", None),   # the same claim
    ([LOOK_UP, APPROVE], "How is CLM-1005 doing? Approve CLM-1010", None),
    ([("check_reporting_time", {"claim_id": "CLM-1005"})], "Were CLM-1005 and CLM-1014 in time?", "Not covered yet: CLM-1014."),
    ([("get_claim_requirements", {"claim_types": ["motor_theft"]})], "Papers for a theft? It is not CLM-1005", None),
])
def test_a_claim_that_the_ai_forgets_is_mentioned(connection, ai, choices, question, left_out):
    ai["choices"] = choices
    text = answer_question(connection, question).text
    assert (left_out in text) if left_out else ("Not covered yet" not in text)


def test_a_lookup_and_a_change_in_one_message_get_both(connection, ai):
    ai["choices"] = [LOOK_UP, APPROVE]
    result = answer_question(connection, "How is CLM-1005 doing? And approve CLM-1010")
    assert "Second surveyor report" in result.text and "Nothing is saved yet" in result.text
    assert (result.kind, result.proposal.claim_id) == ("propose", "CLM-1010")


def test_a_change_goes_before_a_question_for_the_manager(connection, ai):
    ai["choices"], ai["sections"] = [APPROVE] + choose_search("Can we pay in cash?"), []
    result = answer_question(connection, "Approve CLM-1010. Can we pay in cash?")
    assert DONT_KNOW_CLAIMS in result.text and result.proposal.kind == "status_update"


def test_a_tool_that_does_not_exist_does_nothing(connection, ai):
    """An AI can make up a tool name. There is no code behind it."""
    ai["choices"] = [("confirm_action", {"action_id": 1})]
    result = answer_question(connection, "Yes, confirm it")
    assert (result.kind, result.proposal) == ("ask", None)


def test_a_claim_number_is_not_used_as_an_amount(connection, ai):
    ai["choices"] = choose_documents(claim_types=["motor_own_damage"], amount=1005)
    assert answer_question(connection, "Which papers does CLM-1005 need?").kind == "ask"


@pytest.mark.parametrize("name", ["CLM-1005", "clm 1005", "CLM1005", "TKT-501", "POL-M-4005"])
def test_claim_ticket_and_policy_numbers_are_names(name):
    assert not mentions_amount(f"What about {name}?") and not mentions_time(f"What about {name}?")
    assert mentions_amount(f"{name} is a claim of 4 lakh") and mentions_time(f"{name} was 5 days ago")


# --- Limits for a claim in our database: staff need not repeat what is saved there ---

def choose_time(**details):
    return [("check_reporting_time", {"wanted": "in time or late", **details})]


@pytest.mark.parametrize("claim_id, start", [
    ("CLM-1014", "CLM-1014: The health illness claim is late. The event was on 1 October 2026 and it was reported on "
                 "21 October 2026, 20 days later."),
    ("CLM-1005", "CLM-1005: The motor own damage claim is in time. The event was on 11 December 2026 and it was reported "
                 "on 14 December 2026, 3 days later."),  # exactly the limit
])
def test_the_type_and_dates_of_a_claim_come_from_the_database(connection, ai, claim_id, start):
    ai["choices"] = choose_time(claim_id=claim_id, claim_types=["motor_theft", "health_illness"])  # the AI is unsure
    result = answer_question(connection, f"Was {claim_id} reported in time?")
    assert result.kind == "answer" and result.text.startswith(start) and "in our database" not in result.text


@pytest.mark.parametrize("question, amount, start", [
    ("Does CLM-1004 need the second report?", None, "CLM-1004: No, it is not needed for a motor own damage claim of ₹5,00,000."),
    ("Does CLM-1005 need the second report?", None, "CLM-1005: Yes, it is needed for a motor own damage claim of ₹5,00,001."),
    ("Does CLM-1005 need the second report?", 100_000, "CLM-1005: Yes, it is needed for a motor own damage claim of ₹5,00,001."),
])
def test_the_amount_of_a_claim_comes_from_the_database(connection, ai, question, amount, start):
    """Also if the AI makes an amount up, as in the last line."""
    claim_id = question.split()[1]
    ai["choices"] = choose_documents(claim_id=claim_id, amount=amount, document=SECOND_REPORT)
    result = answer_question(connection, question)
    assert result.text.startswith(start) and "in our database" not in result.text


def test_an_amount_that_staff_write_wins_and_the_saved_one_is_mentioned(connection, ai):
    ai["choices"] = choose_documents(claim_id="CLM-1004", amount=550_000, document=SECOND_REPORT)
    text = answer_question(connection, "The bill of CLM-1004 went up to 5.5 lakh. Second report now?").text
    assert text.startswith("CLM-1004: Yes, it is needed for a motor own damage claim of ₹5,50,000.")
    assert "Note: in our database, the amount is ₹5,00,000." in text


def test_an_amount_that_the_ai_misreads_is_asked_for_even_with_a_claim(connection, ai):
    ai["choices"] = choose_documents(claim_id="CLM-1004", amount=5_500_000, document=SECOND_REPORT)
    assert answer_question(connection, "The bill of CLM-1004 went up to 5.5 lakh. Second report now?").kind == "ask"


def test_an_amount_from_an_earlier_message_is_not_used_for_a_claim(connection, ai):
    """It may belong to another claim."""
    ai["choices"] = choose_documents(claim_id="CLM-1003", amount=600_000, document=SECOND_REPORT)
    earlier = [("Staff", "Motor claim of 6 lakh. Second report?"), ("Assistant", "Yes, it is needed.")]
    assert answer_question(connection, "And for CLM-1003?", earlier).text.startswith("CLM-1003: No, it is not needed")


def test_a_date_that_staff_write_wins_and_the_saved_ones_are_mentioned(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1005", event_date="2026-12-09")
    text = answer_question(connection, "The accident of CLM-1005 was on 9 December, not 11. Still in time?").text
    assert "is late" in text and "5 days later" in text
    assert "Note: in our database, the event was on 11 December 2026 and it was reported on 14 December 2026." in text


def test_the_last_day_to_report_is_worked_out_for_a_claim(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1014", wanted=NUMBER_OF_DAYS)
    text = answer_question(connection, "By when did the customer of CLM-1014 have to report it?").text
    assert "15 days" in text and "The last day to report is 16 October 2026." in text


def test_what_staff_believe_is_checked_for_the_type_of_the_claim(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1014", belief="customers have 30 days")
    text = answer_question(connection, "The customer of CLM-1014 says he had 30 days. Right?").text
    assert text.startswith("CLM-1014: No, the limit is not 30 days. The limit for a health illness claim is 15 days")


def test_a_claim_from_an_earlier_message_can_be_used_for_a_limit(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1014")
    earlier = [("Staff", "How is CLM-1014 doing?"), ("Assistant", "It is rejected.")]
    assert "20 days later" in answer_question(connection, "Was it reported in time?", earlier).text


def test_a_claim_that_does_not_exist_gets_no_limit(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1099")
    result = answer_question(connection, "Was CLM-1099 reported in time?")
    assert "There is no claim with the number CLM-1099" in result.text and "days" not in result.text


def test_a_claim_that_the_ai_made_up_is_not_used_for_a_limit(connection, ai):
    ai["choices"] = choose_time(claim_id="CLM-1014")
    result = answer_question(connection, "Was the claim of Lata Joshi reported in time?")
    assert result.kind == "ask" and "October" not in result.text


@pytest.mark.parametrize("choose", [choose_documents, choose_time])
def test_a_claim_from_before_the_current_sop_gets_no_limit(connection, ai, monkeypatch, choose):
    """The old SOP applies to it, and that one has no approved rules."""
    old = {**find_claim(connection, "CLM-1005"), "event_date": "2026-06-10", "reported_date": "2026-06-12"}
    monkeypatch.setattr("app.assistant.run_tools.find_claim", lambda *_: old)
    ai["choices"] = choose(claim_id="CLM-1005")
    result = answer_question(connection, "What about CLM-1005?")
    assert result.kind == "dont_know" and "MOT-01 v2.0 started on 1 July 2026" in result.text
    assert result.proposal.kind == "manager_question"


# --- Numbers and older versions ---

@pytest.mark.parametrize("text, number", [
    ("₹5,00,000", 500_000), ("500000", 500_000), ("5 lakh", 500_000), ("5 lakhs", 500_000), ("5L", 500_000),
    ("5.5 lakh", 550_000), ("50k", 50_000), ("12k", 12_000), ("1 crore", 10_000_000), ("5 litres", 5), ("7 days", 7),
])
def test_amounts_are_understood_however_they_are_written(text, number):
    assert numbers_in(text) == {number}


def test_numbers_of_a_list_are_not_seen_as_invented():
    assert find_problem("1. Close it\n2. After 30 days", [1], SECTIONS, "") is None


def test_a_number_from_the_question_may_be_repeated():
    assert find_problem("45 days is enough. The limit is 30.", [1], SECTIONS, "We waited 45 days") is None


def test_an_older_version_is_mentioned_only_if_it_said_something_else(connection):
    changed = describe_older_version(connection, {"document": "MOT-01 v2.0", "section": "2. Time to report a claim"})
    assert "MOT-01 v1.0 is no longer used" in changed and "7 days" in changed
    for document, section in [("MOT-01 v2.0", "4. Documents for theft claims"),
                              ("HLT-01 v1.0", "2. Time to report a claim")]:
        assert describe_older_version(connection, {"document": document, "section": section}) is None


def test_the_ai_is_offered_only_tools_that_read_or_prepare(connection):
    tools = {tool["name"]: tool["parameters"]["properties"] for tool in list_tools(connection)}
    assert set(tools) == {"search_sops", "get_claim_requirements", "check_reporting_time",
                          "get_claim_status", "propose_ticket", "propose_status_update"}
    assert SECOND_REPORT in tools["get_claim_requirements"]["document"]["enum"]
    assert [name for name in tools if "claim_id" not in tools[name]] == ["search_sops"]


def test_the_ai_learns_categories_and_statuses_from_the_sop(connection):
    tools = {tool["name"]: tool["parameters"]["properties"] for tool in list_tools(connection)}
    assert ("Payment issue | Use it when: A claim is approved but the payment failed or is delayed."
            in tools["propose_ticket"]["category"]["description"])
    assert "Settled | Meaning: The customer has been paid." in tools["propose_status_update"]["new_status"]["description"]


def test_the_ai_must_choose_a_category_or_say_that_it_is_not_clear(connection):
    """Allowed to leave it out, the real AI did so even for "the customer is angry, log a complaint"."""
    ticket = next(tool for tool in list_tools(connection) if tool["name"] == "propose_ticket")["parameters"]
    assert ticket["required"] == ["category"] and NOT_CLEAR in ticket["properties"]["category"]["enum"]
