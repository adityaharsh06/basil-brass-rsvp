import pytest

from bb.parser import RSVPInterpretation, RuleParser, clean_reply_body, normalise_dietary, sanitise

P = RuleParser()


@pytest.mark.parametrize("text, intent, size", [
    ("Yes, will bring my wife", "yes", 2),
    ("Count me in!", "yes", 1),
    ("Coming with my two kids", "yes", 3),
    ("yes +2", "yes", 3),
    ("Yes, plus one", "yes", 2),
    ("I'll be there, just me", "yes", 1),
    ("maybe, let me check", "maybe", 0),
    ("I'll try to make it", "maybe", 0),
    ("Sorry, can't make it", "no", 0),
    ("No, I won't be able to come", "no", 0),
    ("Unfortunately I'm unable to attend", "no", 0),
    ("please stop emailing me", "opt_out", 0),
    ("Unsubscribe", "opt_out", 0),
    ("What's the dress code?", "maybe", 0),
])
def test_rule_parser_intents(text, intent, size):
    r = P.parse(text)
    assert (r.intent, r.party_size) == (intent, size)


def test_dietary_extraction_and_normalisation():
    r = P.parse("Yes, coming with my wife. I'm veg and she is gluten free.")
    assert sorted(r.dietary) == ["Gluten-free", "Vegetarian"]
    assert normalise_dietary(["veg", "VEGAN", "none", "peanut allergy", "Low salt"]) == \
        ["Vegetarian", "Vegan", "Nut allergy", "Low salt"]


def test_no_dietary_requirements_phrase():
    r = P.parse("Yes, coming. No dietary requirements.")
    assert r.intent == "yes" and r.dietary == []


def test_quoted_history_is_ignored():
    body = "Sorry, can't come.\n\nOn Mon, 1 Dec 2026, Basil wrote:\n> Will you be attending? yes / no"
    assert clean_reply_body(body) == "Sorry, can't come."
    assert P.parse(body).intent == "no"


def test_sanitise_guards_llm_output():
    # e.g. a prompt-injected reply asking for 50 seats is capped
    r = sanitise(RSVPInterpretation(intent="yes", party_size=50, dietary=["veg"] * 60))
    assert r.party_size == 10 and len(r.dietary) == 10
    r = sanitise(RSVPInterpretation(intent="no", party_size=3, dietary=["veg"]))
    assert r.party_size == 0 and r.dietary == []
    r = sanitise(RSVPInterpretation(intent="yes", party_size=0))
    assert r.party_size == 1
