"""Party themes and the one-minute, tap-only RSVP survey that goes with each.

Every survey asks the same three core questions (coming? how many? dietary needs per
person) plus a couple of theme questions. Apart from the optional allergies box, every
answer is a tap on a fixed option, so a survey answer never needs interpreting and can
never be ambiguous. The host picks the theme in the workbook's optional `theme` column.
"""
from __future__ import annotations

import hashlib
import hmac
import re

DIET_NONE = "No restrictions"
DIET_OPTIONS = [DIET_NONE, "Vegetarian", "Vegan", "Jain", "Gluten-free", "Halal"]
MAX_PARTY = 5
MAX_ALLERGY_CHARS = 160

# scope "person": asked once for every person in the party; "party": asked once.
THEMES = {
    "general": {
        "label": "General event", "emoji": "✨", "accent": "#6d4fe0", "soft": "#efeaff",
        "tagline": "We'd love to see you there.",
        "questions": [],
    },
    "formal_dinner": {
        "label": "Formal dinner", "emoji": "🍽️", "accent": "#9a5b2e", "soft": "#fbefe3",
        "tagline": "An evening of fine food and good company.",
        "questions": [
            {"id": "main", "label": "Main course", "scope": "person",
             "options": ["Paneer tikka", "Chicken", "Fish", "Chef's vegan plate"]},
        ],
    },
    "cocktail": {
        "label": "Cocktail evening", "emoji": "🍸", "accent": "#c2417a", "soft": "#fde8f1",
        "tagline": "Drinks, music and great conversation.",
        "questions": [
            {"id": "drink", "label": "Drink of choice", "scope": "person",
             "options": ["Wine", "Beer", "Cocktails", "Mocktails"]},
        ],
    },
    "garden_party": {
        "label": "Garden party / BBQ", "emoji": "🌿", "accent": "#2f8a4e", "soft": "#e6f6ea",
        "tagline": "Sunshine, the grill and the great outdoors.",
        "questions": [
            {"id": "grill", "label": "From the grill", "scope": "person",
             "options": ["Veg skewers", "Chicken", "Lamb"]},
            {"id": "kids", "label": "Children under 12 in your party", "scope": "party",
             "options": ["None", "1", "2", "3+"]},
        ],
    },
    "birthday": {
        "label": "Birthday party", "emoji": "🎉", "accent": "#d9572b", "soft": "#fff0e6",
        "tagline": "Cake, music and a lot of celebrating.",
        "questions": [
            {"id": "music", "label": "Music to get you dancing", "scope": "party",
             "options": ["Bollywood", "Pop", "Retro", "Anything goes"]},
            {"id": "cake", "label": "Cake flavour", "scope": "party",
             "options": ["Chocolate", "Red velvet", "Fruit", "Eggless"]},
        ],
    },
    "corporate": {
        "label": "Corporate event", "emoji": "💼", "accent": "#2c64c9", "soft": "#e7efff",
        "tagline": "Ideas, people and a well-earned dinner.",
        "questions": [
            {"id": "session", "label": "Breakout session", "scope": "person",
             "options": ["Strategy", "Product", "Leadership"]},
            {"id": "transport", "label": "Need transport from the office?", "scope": "party",
             "options": ["Yes", "No"]},
        ],
    },
}
DEFAULT_THEME = "general"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def resolve_theme(value: str) -> str | None:
    """Accept a theme key or label in any case/spacing ('Garden party', 'garden_party'). None if unknown."""
    v = _norm(value or "")
    if not v:
        return DEFAULT_THEME
    for key, t in THEMES.items():
        if v in (_norm(key), _norm(t["label"])) or v == _norm(t["label"].split("/")[0]):
            return key
    return None


def theme_names() -> str:
    return ", ".join(t["label"] for t in THEMES.values())


def theme_spec(key: str) -> dict:
    """Everything the survey page and dashboard need to know about a theme."""
    t = THEMES.get(key) or THEMES[DEFAULT_THEME]
    return {"key": key if key in THEMES else DEFAULT_THEME, **t, "diet_options": DIET_OPTIONS,
            "max_party": MAX_PARTY}


# ---------------------------------------------------------------- answers
class AnswerError(ValueError):
    pass


def validate_answers(theme: str, data) -> dict:
    """Check a submitted survey against the theme's fixed options; return a clean copy.

    Shape: {"attending": "yes"|"no", "party_size": 1-5,
            "people": [{"diet": ..., <person question id>: ...}, ...],
            "party": {<party question id>: ...}, "allergies": "free text, optional"}
    """
    if not isinstance(data, dict):
        raise AnswerError("Answers must be an object.")
    attending = data.get("attending")
    if attending == "no":
        return {"attending": "no"}
    if attending != "yes":
        raise AnswerError("Please choose whether you're coming.")
    try:
        party_size = int(data.get("party_size"))
    except (TypeError, ValueError):
        raise AnswerError("Please choose how many people are coming.")
    if not 1 <= party_size <= MAX_PARTY:
        raise AnswerError(f"Party size must be between 1 and {MAX_PARTY}.")
    questions = THEMES.get(theme, THEMES[DEFAULT_THEME])["questions"]
    people_in = data.get("people")
    if not isinstance(people_in, list) or len(people_in) != party_size:
        raise AnswerError("Please answer for every person in your party.")
    people = []
    for i, p in enumerate(people_in, 1):
        p = p if isinstance(p, dict) else {}
        diet = p.get("diet", DIET_NONE)
        if diet not in DIET_OPTIONS:
            raise AnswerError(f"Person {i}: unknown dietary option.")
        clean = {"diet": diet}
        for q in questions:
            if q["scope"] == "person":
                if p.get(q["id"]) not in q["options"]:
                    raise AnswerError(f"Person {i}: please choose a {q['label'].lower()}.")
                clean[q["id"]] = p[q["id"]]
        people.append(clean)
    party_in = data.get("party") if isinstance(data.get("party"), dict) else {}
    party = {}
    for q in questions:
        if q["scope"] == "party":
            if party_in.get(q["id"]) not in q["options"]:
                raise AnswerError(f"Please answer: {q['label']}.")
            party[q["id"]] = party_in[q["id"]]
    allergies = " ".join(str(data.get("allergies") or "").split())[:MAX_ALLERGY_CHARS]
    return {"attending": "yes", "party_size": party_size, "people": people, "party": party,
            "allergies": allergies}


def dietary_of(answers: dict) -> list:
    """One dietary label per person who has a requirement (same shape the email parser produces)."""
    return [p["diet"] for p in answers.get("people", []) if p.get("diet") and p["diet"] != DIET_NONE]


def summary_counts(theme: str, answer_sets: list) -> list:
    """[(question label, [(option, count), ...]), ...] across the given answer sets, options in theme order."""
    out = []
    for q in THEMES.get(theme, THEMES[DEFAULT_THEME])["questions"]:
        counts = {o: 0 for o in q["options"]}
        for a in answer_sets:
            vals = [p.get(q["id"]) for p in a.get("people", [])] if q["scope"] == "person" \
                else [a.get("party", {}).get(q["id"])]
            for v in vals:
                if v in counts:
                    counts[v] += 1
        if any(counts.values()):
            out.append((q["label"], [(o, n) for o, n in counts.items() if n]))
    return out


# ---------------------------------------------------------------- personal links
def sign(secret: bytes, event_id: str, guest_id: str) -> str:
    """Short code proving a survey link was issued to this guest for this event."""
    return hmac.new(secret, f"{event_id}:{guest_id}".encode(), hashlib.sha256).hexdigest()[:20]


def verify(secret: bytes, event_id: str, guest_id: str, token: str) -> bool:
    return hmac.compare_digest(sign(secret, event_id, guest_id), str(token or ""))
