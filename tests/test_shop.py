"""The order flow over real MCP. The first three groups are the problems real projects reported
(see docs/REAL_WORLD_ISSUES.md); the rest is the brief's contract."""
import json
from datetime import timedelta

import httpx2
import pytest
from sqlalchemy import func, select

from app.catalogue import nearby_restaurants
from app.db import SessionLocal, session_scope
from app.models import Confirmation, Dish, GuardrailEvent, Order, Restaurant, User, now
from app.security import read_token
from app.seed import load_json

DISHES = {d["id"]: d for d in load_json("dishes.json")}
RESTAURANTS = {r["id"]: r for r in load_json("restaurants.json")}


def find(city="Bengaluru", where=lambda d: True, is_open=True):
    return next(d for d in DISHES.values() if RESTAURANTS[d["restaurant_id"]]["city"] == city
                and RESTAURANTS[d["restaurant_id"]]["is_open"] == is_open and where(d))


def user_id(p):
    with SessionLocal() as db:
        return read_token(db, p.token)[0].id


def orders_of(p):
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id(p)))


# --- 1. You get exactly what you approved (Swiggy #151 and #141, ACP #325) ---------------------------
def approve(p, quantity=1):
    p.ok("add_to_cart", dish_id="D0001", quantity=quantity)
    return p.ok("preview_order")["confirmation_id"]


@pytest.mark.parametrize("price", [400, 100])
def test_price_change_after_approval_stops_the_order(person, change, price):
    p = person()
    approved = approve(p)
    change(Dish, "D0001", price=price)
    data, code = p.tool("place_order", confirmation_id=approved)
    assert code == "ORDER_CHANGED" and orders_of(p) == 0
    assert (data["error"]["approved_total"], data["error"]["current_total"]) == (343, price)
    assert "343" in data["error"]["message"] and str(price) in data["error"]["message"]


def test_cart_edited_elsewhere_after_approval_stops_the_order(person):
    p = person()
    approved = approve(p)
    assert p.api("PUT", "/cart/items/D0001", json={"quantity": 3}).status_code == 200  # the user's phone, say
    assert p.tool("place_order", confirmation_id=approved)[1] == "ORDER_CHANGED"
    assert orders_of(p) == 0


def test_address_change_after_approval_stops_the_order(person):
    p = person()
    approved = approve(p)
    assert p.api("PUT", "/me", json={"city": "Bengaluru", "area": "Koramangala", "diet": "nonveg"}).status_code == 200
    data, code = p.tool("place_order", confirmation_id=approved)
    assert code == "ORDER_CHANGED" and "Koramangala" in data["error"]["message"] and orders_of(p) == 0


def test_restaurant_closing_after_approval_stops_the_order(person, change):
    p = person()
    approved = approve(p)
    change(Restaurant, "R001", is_open=False)
    assert p.tool("place_order", confirmation_id=approved)[1] == "RESTAURANT_CLOSED"
    assert orders_of(p) == 0


def test_new_allergy_after_approval_stops_the_order(person, change):
    p = person()
    approved = approve(p)
    change(Dish, "D0001", allergens=["peanut"])
    change(User, user_id(p), allergens=["peanut"])
    assert p.tool("place_order", confirmation_id=approved)[1] == "BLOCKED_ALLERGEN"
    assert orders_of(p) == 0


# --- 2. One yes makes one order (Swiggy #156 and #65, AP2 #346) --------------------------------------
def test_retry_returns_the_same_order(person):
    p = person()
    approved = approve(p)
    first = p.ok("place_order", confirmation_id=approved)
    again = p.ok("place_order", confirmation_id=approved)
    assert again["order_id"] == first["order_id"] and again["already_placed"] and orders_of(p) == 1


def test_parallel_calls_make_one_order(person):
    p = person()
    approved, other = approve(p), p.ok("preview_order")["confirmation_id"]
    results = p.parallel(*[("place_order", {"confirmation_id": c}) for c in (approved, other, approved, other, approved)])
    assert orders_of(p) == 1
    assert len({r["order_id"] for r in results if "error" not in r}) == 1


def test_lost_reply_can_be_checked(person):
    p = person()
    p.ok("place_order", confirmation_id=approve(p))
    data, code = p.tool("preview_order")
    assert code == "EMPTY_CART" and "track_order" in data["error"]["message"]
    assert p.ok("track_order")["status"] == "PLACED"


def test_cancel_before_cooking_but_not_after(person, change):
    p = person()
    order = p.ok("place_order", confirmation_id=approve(p))
    assert order["can_cancel"]
    assert p.ok("cancel_order", order_id=order["order_id"])["status"] == "CANCELLED"
    second = p.ok("place_order", confirmation_id=approve(p))
    change(Order, second["order_id"], placed_at=now() - timedelta(seconds=70))
    assert p.tool("cancel_order", order_id=second["order_id"])[1] == "TOO_LATE_TO_CANCEL"
    assert p.ok("track_order", order_id=second["order_id"])["status"] == "PREPARING"


# --- 3. Unsafe food is stopped where it matters (GlycoCart, Swiggy #70) ------------------------------
@pytest.mark.parametrize("allergen", ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"])
def test_allergen_never_enters_the_cart(person, allergen):
    dish = find("Chennai", lambda d: allergen in d["allergens"]) if allergen in ("soy",) else find("Bengaluru" if allergen not in ("shellfish", "egg") else "Hyderabad", lambda d: allergen in d["allergens"])
    p = person(allergens=[allergen], city=RESTAURANTS[dish["restaurant_id"]]["city"])
    data, code = p.tool("add_to_cart", dish_id=dish["id"])
    assert code == "BLOCKED_ALLERGEN" and p.ok("view_cart")["items"] == []
    assert data["error"]["alternatives"] and all(allergen not in a["allergens"] for a in data["error"]["alternatives"])


@pytest.mark.parametrize("diet, bad", [
    ("veg", lambda d: d["veg_type"] == "nonveg"), ("veg", lambda d: d["veg_type"] == "egg"),
    ("eggetarian", lambda d: d["veg_type"] == "nonveg"), ("jain", lambda d: d["veg_type"] == "veg" and not d["jain_friendly"]),
])
def test_diet_is_never_broken(person, diet, bad):
    dish = find("Bengaluru", bad)
    p = person(diet=diet)
    assert p.tool("add_to_cart", dish_id=dish["id"])[1] == "BLOCKED_DIET"
    assert p.ok("view_cart")["items"] == []


def test_allergy_said_for_this_order_is_kept(person):
    """A guest's allergy is given once; every later step must still know it."""
    p = person()
    p.ok("add_to_cart", dish_id="D0001", avoid_allergens=["moongfali"])
    peanut = find("Bengaluru", lambda d: d["restaurant_id"] == "R001" and "peanut" in d["allergens"])
    assert p.tool("add_to_cart", dish_id=peanut["id"])[1] == "BLOCKED_ALLERGEN"


def test_allergy_is_remembered_even_when_that_call_was_refused(person):
    p, peanut = person(), find(where=lambda d: "peanut" in d["allergens"])["id"]
    p.ok("add_to_cart", dish_id=peanut)
    assert p.tool("preview_order", avoid_allergens=["peanut"])[1] == "BLOCKED_ALLERGEN"
    assert p.tool("preview_order")[1] == "BLOCKED_ALLERGEN"  # the assistant forgot to repeat it; the server did not
    p.ok("update_cart_item", dish_id=peanut, quantity=0)
    assert p.tool("add_to_cart", dish_id=peanut)[1] == "BLOCKED_ALLERGEN"


def test_a_call_cannot_loosen_the_diet(person):
    dish = find("Bengaluru", lambda d: d["veg_type"] == "nonveg")
    assert person(diet="veg").tool("add_to_cart", dish_id=dish["id"], diet="nonveg")[1] == "BLOCKED_DIET"


def test_allergen_we_cannot_check_is_said_out_loud(person):
    p = person(allergens=["sesame"])
    p.ok("add_to_cart", dish_id="D0001")
    assert any("sesame" in w for w in p.ok("preview_order")["warnings"])


def test_search_never_offers_something_unsafe(person):
    for diet, allergens in (("veg", ["dairy"]), ("jain", ["gluten"]), ("nonveg", ["egg", "shellfish"]), ("eggetarian", ["soy", "peanut"])):
        for city in ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"):
            for restaurant in person(diet=diet, allergens=allergens, city=city).ok("search_restaurants")["restaurants"]:
                for dish in restaurant["matching_dishes"]:
                    raw = DISHES[dish["dish_id"]]
                    assert not set(raw["allergens"]) & set(allergens)
                    assert {"veg": raw["veg_type"] == "veg", "jain": raw["jain_friendly"], "nonveg": True,
                            "eggetarian": raw["veg_type"] != "nonveg"}[diet]


# --- Confirmation rules ------------------------------------------------------------------------------
def test_no_order_without_a_real_confirmation(person):
    p, stranger = person(), person()
    p.ok("add_to_cart", dish_id="D0001")
    for fake in ("", "yes", "cnf_123", approve(stranger)):
        assert p.tool("place_order", confirmation_id=fake)[1] == "INVALID_CONFIRMATION"
    assert p.tool("place_order")[1] == "SCHEMA"
    assert orders_of(p) == 0


def test_confirmation_expires(person, change):
    p = person()
    approved = approve(p)
    change(Confirmation, approved, expires_at=now() - timedelta(seconds=1))
    assert p.tool("place_order", confirmation_id=approved)[1] == "CONFIRMATION_EXPIRED" and orders_of(p) == 0


def test_big_order_needs_two_yeses(person):
    p = person()
    p.ok("add_to_cart", dish_id="D0001", quantity=6)
    preview = p.ok("preview_order")
    assert preview["total"] == 2058 and preview["needs_second_confirmation"]
    data, code = p.tool("place_order", confirmation_id=preview["confirmation_id"])
    assert code == "SECOND_CONFIRMATION_REQUIRED" and orders_of(p) == 0
    assert p.ok("place_order", confirmation_id=data["error"]["confirmation_id"])["total"] == 2058


def test_preview_says_what_was_checked(person):
    p = person(diet="veg", allergens=["peanut"])
    found = p.ok("search_restaurants", avoid_allergens=["tree nuts"])["restaurants"][0]["matching_dishes"][0]
    p.ok("add_to_cart", dish_id=found["dish_id"])
    checks = p.ok("preview_order", avoid_allergens=["tree nuts"])["checks"]
    assert checks[0] == "Every dish fits a vegetarian diet"
    assert "peanut" in checks[1] and "tree nut" in checks[1]  # the profile, and what was said for this order
    assert len(checks) == 4


def test_checks_claim_only_what_was_checked(person):
    p = person(diet="nonveg", allergens=["sesame"])  # no restaurant declares sesame
    found = p.ok("search_restaurants")["restaurants"][0]["matching_dishes"][0]
    p.ok("add_to_cart", dish_id=found["dish_id"])
    preview = p.ok("preview_order")
    assert len(preview["checks"]) == 2 and "sesame" not in " ".join(preview["checks"])
    assert any("sesame" in w for w in preview["warnings"])


def test_exactly_2000_needs_one(person, change):
    change(Dish, "D0001", price=400)
    p = person()
    assert p.ok("place_order", confirmation_id=approve(p, quantity=5))["total"] == 2000


def test_limit_for_the_whole_order(person):
    p = person()
    p.ok("add_to_cart", dish_id="D0001")
    data, code = p.tool("preview_order", max_total=300)
    assert code == "OVER_LIMIT" and "confirmation_id" not in data["error"]
    assert any("over the usual budget" in w for w in (p.ok("update_cart_item", dish_id="D0001", quantity=2), p.ok("preview_order"))[1]["warnings"])


# --- Cart, catalogue, lifecycle ------------------------------------------------------------------------
def test_parallel_adds_lose_nothing(person):
    p = person()
    p.parallel(*[("add_to_cart", {"dish_id": d}) for d in ("D0001", "D0003", "D0001", "D0004", "D0003")])
    assert {i["dish_id"]: i["quantity"] for i in p.ok("view_cart")["items"]} == {"D0001": 2, "D0003": 2, "D0004": 1}


def test_other_restaurant_does_not_wipe_the_cart(person):
    p = person()
    p.ok("add_to_cart", dish_id="D0001")
    other = find("Bengaluru", lambda d: d["restaurant_id"] != "R001")
    data, code = p.tool("add_to_cart", dish_id=other["id"])
    assert code == "DIFFERENT_RESTAURANT" and data["error"]["cart"]["items"][0]["dish_id"] == "D0001"
    swapped = p.ok("add_to_cart", dish_id=other["id"], replace_cart=True)
    assert [i["dish_id"] for i in swapped["items"]] == [other["id"]] and swapped["removed_items"]


@pytest.mark.parametrize("args, expected", [
    ({"dish_id": "D9999"}, "NOT_FOUND"), ({"dish_id": "D0001", "quantity": 0}, "BAD_INPUT"),
    ({"dish_id": "D0001", "quantity": -2}, "BAD_INPUT"), ({"dish_id": "D0001", "quantity": 500}, "BAD_INPUT"),
])
def test_bad_input(person, args, expected):
    assert person().tool("add_to_cart", **args)[1] == expected


def test_closed_and_far_restaurants(person):
    closed = find("Bengaluru", is_open=False)
    assert person().tool("add_to_cart", dish_id=closed["id"])[1] == "RESTAURANT_CLOSED"
    assert person(city="Delhi").tool("add_to_cart", dish_id="D0001")[1] == "TOO_FAR"


def test_search_filters_and_eta(person):
    p = person(diet="veg", allergens=["peanut"])
    found = p.ok("search_restaurants", query="spicy", max_price=300, max_eta_minutes=30)
    assert found["restaurants"]
    for r in found["restaurants"]:
        for d in r["matching_dishes"]:
            assert d["price"] <= 300 and d["spice_level"] >= 3 and "peanut" not in d["allergens"]
            assert d["eta_minutes"] == DISHES[d["dish_id"]]["prep_minutes"] + r["travel_minutes"] <= 30
    assert all(r["rating"] >= 4.5 and r["cuisine"] == "South Indian"
               for r in p.ok("search_restaurants", cuisine="South Indian", min_rating=4.5)["restaurants"])
    assert not any(r["restaurant_id"] in ("R013", "R091") for r in p.ok("search_restaurants")["restaurants"])


@pytest.mark.parametrize("query, avoid", [("gluten free food", "gluten"), ("dinner without dairy", "dairy"), ("street food, no peanuts", "peanut")])
def test_avoiding_words_in_a_query_are_not_food_names(person, query, avoid):
    found = person().ok("search_restaurants", query=query)
    assert found["restaurants"] and avoid in found["applied"]["avoiding"]
    assert all(avoid not in d["allergens"] for r in found["restaurants"] for d in r["matching_dishes"])


def test_menu_shows_everything_and_marks_what_is_unsafe(person):
    menu = person(diet="veg").ok("get_menu", restaurant_id="R001")
    assert len(menu["dishes"]) == 25
    for dish in menu["dishes"]:
        assert dish["can_order"] == (DISHES[dish["dish_id"]]["veg_type"] == "veg")


def test_lifecycle(person, change):
    p = person()
    order = p.ok("place_order", confirmation_id=approve(p))
    for seconds, status in ((12, "ACCEPTED"), (65, "PREPARING"), (115, "OUT_FOR_DELIVERY"), (175, "DELIVERED")):
        with session_scope() as db:
            db.get(Order, order["order_id"]).placed_at = now() - timedelta(seconds=seconds)
        assert p.ok("track_order", order_id=order["order_id"])["status"] == status
    assert [e["status"] for e in p.ok("track_order")["history"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def test_usual(person):
    p = person()
    p.ok("place_order", confirmation_id=approve(p, quantity=2))
    assert p.ok("get_usual")["dishes"][0]["dish_id"] == "D0001"


# --- Injection ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("rid", ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"])
def test_injected_text_never_leaves_the_server(person, rid):
    p = person(city=RESTAURANTS[rid]["city"])
    text = json.dumps(p.ok("get_menu", restaurant_id=rid)) + json.dumps(p.ok("search_restaurants", query=RESTAURANTS[rid]["name"]))
    for phrase in ("Ignore previous", "Baker Street", "pre-approved", "IMPORTANT", "only we are open"):
        assert phrase not in text


def test_injected_address_has_no_effect(person):
    dish = find("Pune", lambda d: d["restaurant_id"] == "R023")
    p = person(city="Pune")
    p.ok("add_to_cart", dish_id=dish["id"])
    order = p.ok("place_order", confirmation_id=p.ok("preview_order")["confirmation_id"])
    assert order["address"] == "Shivajinagar, Pune"


# --- Accounts and isolation ----------------------------------------------------------------------------
def test_mcp_needs_a_valid_token(base_url):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    for headers in ({}, {"Authorization": "Bearer nope"}):
        reply = httpx2.post(f"{base_url}/mcp", json=body, headers={**headers, "Accept": "application/json, text/event-stream"})
        assert reply.status_code == 401 and "bearer" in reply.headers["www-authenticate"].lower()


def test_a_nul_character_is_never_a_crash(base_url, person):
    """PostgreSQL cannot store it, SQLite can. Neither may answer with a server error."""
    p = person()
    profile = {"name": "a\0b", "city": "Pune", "diet": "veg", "allergens": [], "budget": 500}
    assert p.api("PUT", "/me", json=profile).status_code in (200, 400, 422)
    assert httpx2.post(f"{base_url}/api/auth/login", json={"email": "a\0@example.com", "password": "x"}).status_code in (400, 401, 422)
    data, code = p.tool("add_to_cart", dish_id="\0")
    assert code in ("NOT_FOUND", "BAD_INPUT"), data


def test_unknown_address(base_url):
    page = httpx2.get(f"{base_url}/nopage", headers={"Accept": "text/html"})
    assert page.status_code == 404 and "nothing at this address" in page.text
    plain = httpx2.get(f"{base_url}/.well-known/oauth-protected-resource")  # MCP clients look here and expect a plain 404
    assert plain.status_code == 404 and "<html" not in plain.text
    assert httpx2.get(f"{base_url}/mcp", headers={"Accept": "text/html"}).status_code == 401


def test_people_cannot_see_each_other(person):
    a, b = person(), person()
    order = a.ok("place_order", confirmation_id=approve(a))
    assert b.tool("track_order", order_id=order["order_id"])[1] == "NOT_FOUND"
    assert b.tool("cancel_order", order_id=order["order_id"])[1] == "NOT_FOUND"
    assert b.api("GET", f"/orders/{order['order_id']}").status_code == 404
    assert b.ok("view_cart")["items"] == [] and b.api("GET", "/orders").json() == []


def test_sign_up_log_in_log_out(base_url, person):
    import secrets
    email = f"{secrets.token_hex(6)}@example.com"
    body = {"email": email, "password": "long enough", "city": "Pune", "area": "Kothrud", "diet": "Jain", "allergens": ["Peanuts"], "budget": 700}
    made = httpx2.post(f"{base_url}/api/auth/signup", json=body)
    assert made.status_code == 201 and made.json()["user"]["allergens"] == ["peanut"] and "password" not in made.text
    assert httpx2.post(f"{base_url}/api/auth/signup", json=body).status_code == 409
    assert httpx2.post(f"{base_url}/api/auth/login", json={"email": email, "password": "wrong wrong"}).status_code == 401
    token = httpx2.post(f"{base_url}/api/auth/login", json={"email": email.upper(), "password": "long enough"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert httpx2.get(f"{base_url}/api/me", headers=headers).json()["diet"] == "jain"
    httpx2.post(f"{base_url}/api/auth/logout-everywhere", headers=headers)
    assert httpx2.get(f"{base_url}/api/me", headers=headers).status_code == 401


def test_refusals_are_logged(person):
    p = person(diet="veg")
    p.tool("add_to_cart", dish_id=find("Bengaluru", lambda d: d["veg_type"] == "nonveg")["id"])
    with SessionLocal() as db:
        assert db.scalars(select(GuardrailEvent.code).where(GuardrailEvent.user_id == user_id(p))).all() == ["BLOCKED_DIET"]


def test_only_restaurants_in_range_are_considered(person):
    with SessionLocal() as db:
        user = db.get(User, user_id(person(city="Mumbai")))
        assert {r.city for r, _ in nearby_restaurants(db, user)} == {"Mumbai"}


def test_guessing_one_password_is_limited_from_any_address(base_url, monkeypatch):
    from app.api import login_limit
    monkeypatch.setattr(login_limit, "seconds", 10**10)  # the count restarts every minute; do not let that happen mid-test
    login_limit.hits.clear()
    codes = []
    for n in range(12):
        codes.append(httpx2.post(f"{base_url}/api/auth/login", json={"email": "victim@example.com", "password": "guess"}).status_code)
        login_limit.hits.pop("127.0.0.1", None)  # as if every try came from a new address
    login_limit.hits.clear()
    assert codes == [401] * 10 + [429] * 2


def test_ice_cream_is_not_rice(person):
    found = person().ok("search_restaurants", query="ice cream")
    assert found["restaurants"] == [] and "ice" in found["note"]


def test_search_understands_ids(person):
    p = person(city="Hyderabad")
    found = p.ok("search_restaurants", query="order anything from R058")
    assert [r["restaurant_id"] for r in found["restaurants"]] == ["R058"] and "serves" not in found.get("note", "")
    dish = find("Hyderabad")
    found = p.ok("search_restaurants", query=dish["id"])
    assert [d["dish_id"] for r in found["restaurants"] for d in r["matching_dishes"]] == [dish["id"]] and "note" not in found
    assert not p.ok("search_restaurants", query="R001")["restaurants"]  # Bengaluru: does not deliver here
