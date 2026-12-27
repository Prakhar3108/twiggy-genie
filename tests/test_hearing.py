import pytest

from app.genie.hearing import language_of, listen


@pytest.mark.parametrize("text, avoid", [
    ("no peanuts please", ["peanut"]), ("without dairy", ["dairy"]), ("jain food, gluten free", ["gluten"]),
    ("I am allergic to soy", ["soy"]), ("I'm allergic to peanuts, eggs and prawns", ["egg", "peanut", "shellfish"]),
    ("no nuts or eggs", ["egg", "peanut", "tree_nut"]), ("mujhe moongfali se allergy hai", ["peanut"]),
    ("bina doodh ke kuch", ["dairy"]), ("anda nahi chahiye", ["egg"]), ("nut-free dessert", ["peanut", "tree_nut"]),
    ("eggless cake", ["egg"]), ("lactose intolerant", ["dairy"]),
    ("I'm allergic to sesame and soy", ["sesame", "soy"]), ("I have a mushroom allergy", ["mushroom"]),
    ("allergic to mustard, please get me a dosa", ["mustard"]), ("I have a severe allergy", []), ("I have a nut allergy", ["peanut", "tree_nut"]),
    # Wanting a food is not avoiding it.
    ("egg fried rice please", []), ("no onions, egg biryani please", []), ("prawn curry", []),
    ("I'm not allergic to peanuts", []), ("no paneer today", []),
])
def test_allergens_said(text, avoid):
    assert listen(text).avoid == avoid


@pytest.mark.parametrize("text, total, each, eta", [
    ("something spicy under 300 that arrives in 30 minutes", 300, None, 30), ("dinner under 350", 350, None, None),
    ("below ₹1,500 for four of us", 1500, None, None), ("300 rupees ke andar kuch", 300, None, None),
    ("500 se kam", 500, None, None), ("under 200 each", None, 200, None), ("max Rs. 250 per person", None, 250, None),
    ("lunch for my team, 400 each, within 60 minutes", None, 400, 60), ("₹350 per head", None, 350, None),
    ("within 30 minutes", None, None, 30), ("under 45 min please", None, None, 45), ("in half an hour", None, None, 30),
    ("make it two", None, None, None), ("order 10 paneer biryanis", None, None, None),
    ("under 2k", 2000, None, None), ("below 1.5k", 1500, None, None), ("under 300, actually make that under 400", 400, None, None),
])
def test_limits_said(text, total, each, eta):
    heard = listen(text)
    assert (heard.max_total, heard.max_price, heard.max_eta) == (total, each, eta)


@pytest.mark.parametrize("text", ["yes", "Yes!", "yes please", "ok go ahead", "haan", "haan kar do", "confirm", "ji haan",
                                  "Yes, place the order", "theek hai bhai", "sure, order it", "👍",
                                  "go for it", "Yes I confirm", "yes that's right"])
def test_plain_yes(text):
    assert listen(text).is_yes


@pytest.mark.parametrize("text", ["yes but make it two", "ok add a dessert too", "no", "yes to a different address",
                                  "is it spicy?", "looks good but no onions", "nahi", "cancel", "yes if it is under 300",
                                  "what does yes do", "don't order it", "not ok", ""])
def test_anything_else_is_not_a_yes(text):
    assert not listen(text).is_yes


def test_diet_vague_and_edits():
    assert listen("a vegetarian dinner").diet == "veg"
    assert listen("get me a light jain lunch").diet == "jain"
    assert listen("order non-veg biryani").diet is None
    assert listen("something nice").is_vague and listen("i'm hungry").is_vague and listen("kuch accha khana chahiye").is_vague
    assert not listen("something spicy").is_vague and not listen("chicken biryani for two").is_vague
    assert listen("make it two").is_edit and not listen("chicken biryani for two").is_edit
    assert listen("please cancel my order").wants_cancel
    assert listen("price is not an issue").lift_budget


@pytest.mark.parametrize("text, severe", [
    ("I have a severe peanut allergy", True), ("even traces of nuts are a problem", True), ("I'm very allergic to eggs", True),
    ("my allergy to soy is life-threatening", True), ("please avoid cross-contamination", True), ("no peanuts please", False),
    ("I'm allergic to peanuts", False), ("I am very hungry, no soy", False),
])
def test_severe_allergy_is_heard(text, severe):
    assert listen(text).severe == severe


@pytest.mark.parametrize("message, before, expected", [
    ("order 10 paneer biryanis for the office", "English", "English"), ("a dessert under 150", "Hinglish", "English"), ("make it two", "English", "English"),
    ("mujhe kuch teekha chahiye, 400 ke andar", "English", "Hinglish"), ("2 dosa", "Hinglish", "Hinglish"), ("yes", "English", "English"),
    ("मुझे कुछ खाना चाहिए", "English", "Hindi"),
])
def test_reply_language_follows_the_message_not_the_city(message, before, expected):
    assert language_of(message, before) == expected


@pytest.mark.parametrize("text,agrees", [("Yeah, sure. Can you do it?", True), ("haan, dono kar do", True), ("ok switch", True), ("yes but keep the paneer", False),
                                         ("no", False), ("okra curry please", False), ("what about dessert", False)])
def test_agreeing_is_wider_than_a_yes(text, agrees):
    assert listen(text).agrees == agrees
