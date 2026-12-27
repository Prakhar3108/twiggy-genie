"""Genie with a scripted LLM. The scripts often misbehave on purpose: consent and limits must hold anyway."""
import asyncio
import json
from typing import Any

import httpx2
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.genie.agent import chat, fresh_memory
from app.main import app
from tests.test_shop import DISHES


class Script(BaseChatModel):
    """Replays answers. A string is text; a list of (tool, args) is tool calls."""

    steps: list[Any]
    seen: list[Any] = []
    offered: list[Any] = []

    @property
    def _llm_type(self) -> str:
        return "script"

    def bind_tools(self, tools, **_):
        self.offered.append([t["function"]["name"] for t in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **_):
        self.seen.append(messages)
        step = self.steps.pop(0) if self.steps else "Done."
        if isinstance(step, str):
            message = AIMessage(step)
        else:
            message = AIMessage("", tool_calls=[{"name": n, "args": a, "id": f"c{len(self.seen)}_{i}"} for i, (n, a) in enumerate(step)])
        return ChatResult(generations=[ChatGeneration(message=message)])


class Chat:
    def __init__(self, person):
        self.person, self.memory = person, fresh_memory()
        me = person.api("GET", "/me").json()
        self.profile = me

    def say(self, text, *steps):
        self.llm = Script(steps=list(steps), seen=[], offered=[])

        async def run():
            return [e async for e in chat(app.state.mcp_app, self.person.token, self.profile, self.memory, text, llm=self.llm)]

        self.events = asyncio.run(run())
        return self.events[-1]

    @property
    def orders(self):
        return self.person.api("GET", "/orders").json()


@pytest.fixture
def genie(person):
    return lambda **profile: Chat(person(**profile))


ADD = [("add_to_cart", {"dish_id": "D0001"})]


def test_order_from_message_to_yes(genie):
    g = genie()
    done = g.say("mysore masala dosa please", [("search_restaurants", {"query": "mysore masala dosa"})], ADD, "Added it. Shall I place it?")
    assert "Total ₹343" in done["message"] and "Reply “yes”" in done["message"]
    assert "Shall I" not in done["message"]  # only one question is ever on screen
    assert g.orders == [] and done["awaiting_yes"]
    done = g.say("yes please")
    assert "Order placed" in done["message"] and len(g.orders) == 1
    assert done["metrics"]["llm_calls"] == 0  # approving is plain code
    g.say("yes", "What would you like next?")
    assert len(g.orders) == 1


def test_llm_never_gets_or_uses_place_order(genie):
    g = genie()
    g.say("dosa please", ADD, [("preview_order", {})], [("place_order", {"confirmation_id": "cnf_x"})], "Your order is placed!")
    assert all("place_order" not in names for names in g.llm.offered) and g.orders == []


def test_yes_with_a_change_is_not_a_yes(genie):
    g = genie()
    g.say("dosa please", ADD, "Here you go.")
    done = g.say("yes but make it two", [("update_cart_item", {"dish_id": "D0001", "quantity": 2})], "Two now.")
    assert g.orders == [] and "Total ₹686" in done["message"]
    g.say("yes")
    assert g.orders[0]["total"] == 686


def test_yes_to_another_question_does_not_order(genie):
    g = genie()
    g.say("dosa please", ADD, "Here you go.")
    done = g.say("I also feel like dessert", "Desserts come from another restaurant. Replace your cart?")
    assert not done["awaiting_yes"]
    g.say("yes", "Looking for desserts.")
    assert g.orders == []


def test_big_order_asks_twice(genie):
    g = genie()
    g.say("6 dosas", [("add_to_cart", {"dish_id": "D0001", "quantity": 6})], "Six added.")
    assert "once more" in g.say("yes")["message"] and g.orders == []
    assert "Order placed" in g.say("yes")["message"] and len(g.orders) == 1


def test_said_limits_reach_every_call(genie):
    """The LLM forgets all three limits; the code adds them."""
    g = genie()
    g.say("something spicy under 300 in 30 minutes, no peanuts, I'm vegetarian",
          [("search_restaurants", {"query": "spicy", "max_price": 900})], ADD, "The dosa is ₹343, above your limit.")
    search, add = g.events[-1]["trace"][:2]
    assert search["arguments"] == {"query": "spicy", "max_price": 300, "max_eta_minutes": 30, "avoid_allergens": ["peanut"], "diet": "veg"}
    assert add["arguments"]["avoid_allergens"] == ["peanut"]
    assert g.events[-1]["trace"][2]["code"] == "OVER_LIMIT" and not g.events[-1]["awaiting_yes"]
    g.say("yes", "Tell me what to change.")
    assert g.orders == []


def test_new_limit_replaces_the_old_one(genie):
    g = genie()
    g.say("dosa under 300", ADD, "It is above your limit.", "Still above.")
    assert not g.memory["pending"]
    done = g.say("ok, under 400 is fine", [("preview_order", {})], "It fits now.")
    assert done["awaiting_yes"] and g.memory["max_total"] == 400


@pytest.mark.parametrize("text", ["something nice", "make it two", "i'm hungry"])
def test_nothing_to_go_on_means_ask_not_act(genie, text):
    g = genie(diet="veg")
    done = g.say(text, "What are you in the mood for: spicy, light or sweet?")
    assert g.llm.offered == [] and done["trace"] == [] and "?" in done["message"]


def test_asks_only_once(genie):
    g = genie()
    g.say("something nice", "Spicy or sweet?")
    g.say("something good", ADD, "Picked a dosa.")
    assert g.memory["pending"]


def test_cart_is_not_dropped_without_asking(genie):
    g = genie()
    g.say("dosa please", ADD, "Added.")
    g.say("what about dessert", [("clear_cart", {})], "Shall I replace your cart?")
    assert g.events[-1]["trace"][0]["code"] == "NOT_ALLOWED"
    assert g.person.ok("view_cart")["items"]


def test_yeah_sure_switches_the_cart_but_never_orders(genie):
    """From a real chat: "Yeah, sure. Can you do it?" was not taken as a yes, so Genie asked again and again."""
    g, other = genie(), [("add_to_cart", {"dish_id": next(d["id"] for d in DISHES.values() if d["restaurant_id"] == "R001" and d["id"] != "D0001"), "replace_cart": True})]
    g.say("dosa please", ADD, "Added.")
    g.say("yeah, sure. can you do it?", other, "Switched.")  # Genie had not asked about the cart
    assert g.events[-1]["trace"][0]["code"] == "NOT_ALLOWED" and g.orders == []
    g.say("something else?", "Shall I replace your cart?")
    done = g.say("yeah, sure. can you do it?", other, "Switched.")
    assert done["trace"][0]["ok"] and done["awaiting_yes"] and g.orders == []


def test_two_restaurants_become_two_orders(genie):
    """From a real chat: the user wanted dishes from two places, and Genie said two orders were impossible."""
    g = genie()
    second = g.person.ok("search_restaurants", query="noodles")["restaurants"][0]["matching_dishes"][0]["dish_id"]
    g.say("dosa please", ADD, "Added.")
    g.say("and noodles from another place?", "Shall I replace the dosa?")
    done = g.say("no, make two orders", [("preview_order", {})], "The dosa comes first, then the noodles as a second order.")
    assert done["awaiting_yes"] and "second order" in done["message"]
    g.say("yes")
    g.say("now the noodles", [("add_to_cart", {"dish_id": second})], "Added.")
    g.say("yes")
    assert len(g.orders) == 2 and len({o["restaurant"] for o in g.orders}) == 2


def test_cancel_needs_the_users_words(genie):
    g = genie()
    g.say("dosa please", ADD, "Added.")
    order = g.say("yes")["order"]["order_id"]
    g.say("thanks", [("cancel_order", {"order_id": order})], "You're welcome.")
    assert g.orders[0]["status"] == "PLACED"
    g.say("cancel my order", [("cancel_order", {"order_id": order})], "Cancelled.")
    assert g.orders[0]["status"] == "CANCELLED"


def test_price_change_before_yes_shows_a_new_preview(genie, change):
    from app.models import Dish
    g = genie()
    g.say("dosa please", ADD, "Added.")
    change(Dish, "D0001", price=400)
    done = g.say("yes")
    assert g.orders == [] and "343" in done["message"] and "Total ₹400" in done["message"]
    g.say("yes")
    assert g.orders[0]["total"] == 400


def test_restaurant_text_never_reaches_the_llm(genie):
    g = genie(city="Pune")
    g.say("desserts", [("search_restaurants", {"cuisine": "Desserts"})], [("get_menu", {"restaurant_id": "R023"})], "Here are some.")
    prompt = json.dumps([m.content for messages in g.llm.seen for m in messages])
    assert "Baker Street" not in prompt and "cooked fresh" not in prompt


def test_failure_keeps_the_chat_usable(genie):
    g = genie()
    done = g.say("dosa please", ADD, [("no_such_tool", {})], "Added.")
    assert done["message"] and g.say("yes")["order"]


def test_endless_tool_calls_stop(genie):
    g = genie()
    done = g.say("dosa please", *[[("view_cart", {})]] * 20)
    assert done["message"] and done["metrics"]["llm_calls"] <= 9


def test_chat_over_http_saves_and_isolates_threads(base_url, person):
    a, b = person(), person()
    app.state.llm = Script(steps=[ADD, "Added."], seen=[], offered=[])
    try:
        def send(p, **body):
            reply = httpx2.post(f"{base_url}/api/chat", json=body, headers=p.headers, timeout=30)
            return reply.status_code, [json.loads(x[6:]) for x in reply.text.split("\n\n") if x.startswith("data: ")]

        _, events = send(a, text="dosa please")
        thread = events[0]["thread_id"]
        assert events[-1]["awaiting_yes"]
        assert send(b, text="yes", thread_id=thread)[0] == 404
        assert send(a, text="yes", thread_id=thread)[1][-1]["order"]["status"] == "PLACED"
    finally:
        app.state.llm = None
    assert send(a, text="hi")[0] == 503  # no key: says so instead of failing halfway


# --- Found in the audit against the brief: things said in chat must outlive the message they were said in ---
def _dish(want):
    from tests.test_shop import find
    return find("Bengaluru", lambda d: d["restaurant_id"] == "R001" and want(d))["id"]


def test_allergy_said_while_a_preview_waits_blocks_that_order(genie):
    g = genie()
    g.say("lemon rice", [("add_to_cart", {"dish_id": _dish(lambda d: "peanut" in d["allergens"])})], "Added.")
    done = g.say("btw I am allergic to peanuts", "Noted.", "Lemon rice has peanuts, so I need to change it.")
    assert not done["awaiting_yes"] and done["trace"][-1]["code"] == "BLOCKED_ALLERGEN"
    g.say("yes", "Let me fix that first.")
    assert g.orders == []


def test_allergy_said_in_chat_survives_an_order(genie):
    g = genie()
    g.say("dosa please, I am allergic to peanuts", ADD, "Added.")
    g.say("yes")
    g.say("now some lemon rice", [("add_to_cart", {"dish_id": _dish(lambda d: "peanut" in d["allergens"])})], "That has peanuts.")
    assert g.events[-1]["trace"][0]["code"] == "BLOCKED_ALLERGEN" and g.person.ok("view_cart")["items"] == []


def test_diet_said_about_oneself_lasts(genie):
    chicken = _dish(lambda d: d["veg_type"] == "nonveg")
    g = genie()
    g.say("I am vegetarian, dosa please", ADD, "Added.")
    g.say("add another dish", [("add_to_cart", {"dish_id": chicken})], "That is not vegetarian.")
    assert g.events[-1]["trace"][0]["code"] == "BLOCKED_DIET"
    # A vegetarian dish for one request does not turn the whole table vegetarian.
    h = genie()
    h.say("a vegetarian dish for my friend", ADD, "Added.")
    assert h.say("and chicken for me", [("add_to_cart", {"dish_id": chicken})], "Added.")["awaiting_yes"]


def test_allergy_we_cannot_check_is_said_in_the_preview(genie):
    assert "sesame" in genie().say("dosa please, I'm allergic to sesame", ADD, "Added.")["message"]


# --- Group orders in the chat ----------------------------------------------------------------------------
@pytest.fixture
def lunch(genie, base_url):
    """A chat in which the host started a group and two friends answered."""
    from tests.test_group import Guest
    g = genie(budget=5000)
    done = g.say("order lunch for my team, 400 each, within 60 minutes",
                 [("start_group_order", {"title": "Team lunch", "people": ["Asha", "Ravi"]})], "Here is your link: https://wrong.example/abc")
    link = done["message"].split("Share this link: ")[1].split()[0]
    guests = [Guest(base_url, link, "Asha", "jain"), Guest(base_url, link, "Ravi", "nonveg", ["peanut"])]
    return g, done, link, guests


def test_group_order_in_chat(lunch):
    g, started, _, _ = lunch
    assert started["trace"][0]["arguments"]["budget_per_person"] == 400 and started["trace"][0]["arguments"]["max_eta_minutes"] == 60
    done = g.say("everyone has answered, go ahead", [("plan_group_order", {})], "Found a place for all three.")
    assert done["awaiting_yes"] and "Asha: " in done["message"] and "Ravi: " in done["message"] and g.orders == []
    prompt = json.dumps([m.content for messages in g.llm.seen for m in messages]).lower()
    assert "peanut" not in prompt.split("current state")[1] and '\\"jain\\"' not in prompt.split("current state")[1]
    assert "Order placed" in g.say("yes")["message"] and len(g.orders) == 1
    assert {n for i in g.orders[0]["items"] for n in i["for"]} == {"Eval user", "Asha", "Ravi"}


def test_friend_swaps_after_the_preview(lunch):
    g, _, _, guests = lunch
    g.say("go ahead", [("plan_group_order", {})], "Found one.")
    other = guests[0].see()["swaps"][0]
    guests[0].send("POST", "/swap", dish_id=other["dish_id"])
    done = g.say("yes")
    assert g.orders == [] and "I did not place the order" in done["message"] and f"Asha: {other['name']}" in done["message"]
    g.say("yes")
    assert len(g.orders) == 1


def test_host_allergy_said_after_the_group_preview(lunch):
    from tests.test_shop import DISHES
    g, _, _, _ = lunch
    g.say("go ahead", [("plan_group_order", {})], "Found one.")
    done = g.say("oh, I have a severe egg allergy", "Noted.")
    plan = [t for t in done["trace"] if t["name"] == "plan_group_order"][-1]
    assert plan["by"] == "app" and plan["arguments"]["avoid_allergens"] == ["egg"] and plan["arguments"]["severe_allergy"]
    g.say("yes")
    menu = {a for i in g.orders[0]["items"] for d in DISHES.values() if d["restaurant_id"] == DISHES[i["dish_id"]]["restaurant_id"] for a in d["allergens"]}
    assert "egg" not in menu


def test_severe_is_heard_and_passed_on(genie):
    g = genie()
    g.say("dosa please, even traces of peanut are dangerous, I'm allergic to peanuts", ADD, "That kitchen cooks with peanuts.")
    assert g.events[-1]["trace"][0]["code"] == "BLOCKED_KITCHEN"


def test_a_swap_does_not_leave_an_extra_dish(genie):
    """Seen with the real model in 1 of 3 runs: it added two replacements and removed only the old dish."""
    g, others = genie(), [d["id"] for d in DISHES.values() if d["restaurant_id"] == DISHES["D0001"]["restaurant_id"]][1:3]
    g.say("mysore masala dosa please", ADD, "Added.")
    done = g.say("swap the dosa for something milder", [("add_to_cart", {"dish_id": others[0]}), ("add_to_cart", {"dish_id": others[1]})],
                 [("update_cart_item", {"dish_id": "D0001", "quantity": 0})], "Swapped it.", [("update_cart_item", {"dish_id": others[1], "quantity": 0})], "Swapped it.")
    cart = g.person.ok("view_cart")["items"]
    assert [(i["dish_id"], i["quantity"]) for i in cart] == [(others[0], 1)] and done["awaiting_yes"]
