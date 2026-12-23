"""Group orders: one link, private needs, one restaurant that works for everyone, one yes.

Today the host picks a restaurant and then finds out who cannot eat there. Here the restaurant is chosen last.

  1. The host starts a group and shares the link. No restaurant, no food yet.
  2. Everyone says privately what they can and cannot eat.
  3. The solver (matching.py) finds the place that suits everybody, and a dish for each person.
  4. The host sees names and dishes, and approves once. place_order works exactly as for a single cart.

Privacy: `GroupMember.needs` is read here and by the solver only. Nothing returned to the host, to an AI model or to
the logs contains it, and it is erased when the order is placed or the link expires.
"""
import hashlib
import re
import secrets
import unicodedata
from datetime import timedelta
from math import inf

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .catalogue import dish_view, nearby_restaurants, read_query, vocabulary_of, words_in
from .config import get_settings
from .errors import Refusal
from .geo import travel_minutes
from .genie.hearing import listen
from .guardrails import clean_text, normalize_allergens, normalize_diet, stricter_diet
from .matching import Answer, Kitchen, Limits, Need, find_place, safe_choices
from .models import Dish, GroupMember, GroupOrder, Order, User, aware, new_id, now
from .ordering import advance, order_view
from .quotes import group_quote, lock_cart, member_rules, new_confirmation

OPEN_HOURS = 6  # how long a link accepts answers
MAX_PEOPLE = 20
_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # nothing that looks alike when read aloud


# --- Small helpers -------------------------------------------------------------------------------
def _clean_name(text: str, limit: int = 30) -> str:
    """Names are typed by strangers and read by an AI model, so they may only look like names."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = "".join(c for c in text if unicodedata.category(c)[0] in "LM" or c.isdigit() or c in " .'-")
    text = " ".join(text.split())[:limit].strip()
    if not text or clean_text(text)[1]:
        raise Refusal("BAD_INPUT", f"Please enter a name of up to {limit} letters.")
    return text


def _whole(value: int | None, label: str, low: int, high: int) -> int | None:
    if value is not None and not low <= value <= high:
        raise Refusal("BAD_INPUT", f"{label} must be between {low} and {high}.")
    return value


def _needs(diet: str | None, allergens: list[str] | None, severe: bool, wants: str, max_spice: int | None = None) -> dict:
    """What someone chose, plus any limits they typed into the wishes box ("chaat, but no peanuts")."""
    wants = str(wants or "").strip()[:120]
    heard = listen(wants)
    chosen = normalize_diet(diet) if diet else None
    if diet is not None and chosen is None:
        raise Refusal("BAD_INPUT", "Diet must be veg, jain, eggetarian or nonveg.")
    if heard.diet:
        chosen = stricter_diet(heard.diet, chosen)
    known, unknown = normalize_allergens([*(allergens or []), *heard.avoid])
    return {"diet": chosen, "allergens": known + unknown, "severe": bool(severe or heard.severe), "wants": wants,
            "max_spice": _whole(max_spice, "Spice", 0, 5)}


def _find(db: Session, code: str) -> GroupOrder:
    """Accepts the code or the whole link, since people paste either."""
    match = re.search(rf"([{_LETTERS}]{{10}})/?\s*$", str(code or "").strip().lower())
    group = db.get(GroupOrder, match.group(1)) if match else None
    if group is None:
        raise Refusal("NOT_FOUND", "There is no group order with that link.")
    return group


def _hosted(db: Session, user: User, code: str | None) -> GroupOrder:
    if code:
        group = _find(db, code)
    else:
        group = db.scalars(select(GroupOrder).where(GroupOrder.host_id == user.id)
                           .order_by(GroupOrder.created_at.desc()).limit(1)).one_or_none()
    if group is None or group.host_id != user.id:  # somebody else's group looks like a missing one
        raise Refusal("NOT_FOUND", "You have not started a group order. Use start_group_order.")
    return group


def _order_of(db: Session, group: GroupOrder) -> Order | None:
    order = db.scalars(select(Order).where(Order.group_code == group.code)).one_or_none()
    if order:
        advance(db, order)
    return order


def _status(db: Session, group: GroupOrder) -> str:
    if db.scalar(select(Order.id).where(Order.group_code == group.code)):
        return "ordered"
    return "expired" if aware(group.expires_at) <= now() else "planned" if group.plan else "collecting"


def _still_open(db: Session, group: GroupOrder) -> None:
    status = _status(db, group)
    if status in ("ordered", "expired"):
        raise Refusal("GROUP_CLOSED", "This group has already ordered." if status == "ordered" else "This link has expired. Start a new group order.")


# --- What the host sees --------------------------------------------------------------------------
def host_view(db: Session, group: GroupOrder) -> dict:
    answered = {m.name.lower() for m in group.members}
    view = {
        "group": group.code, "title": group.title, "status": _status(db, group),
        "link": f"{get_settings().base_url}/g/{group.code}", "path": f"/g/{group.code}",
        "answered": [m.name for m in group.members], "waiting_for": [n for n in group.expected if n.lower() not in answered],
        "budget_per_person": group.budget_per_person, "total_budget": group.total_budget, "max_eta_minutes": group.max_eta_minutes,
        "expires_at": aware(group.expires_at).isoformat(),
    }
    if group.plan:
        view["planned_dishes"] = {p["name"]: db.get(Dish, p["dish_id"]).name for p in group.plan["picks"].values()}
    order = _order_of(db, group)
    if order:
        view["order"] = order_view(db, order)
    return view


def start(db: Session, user: User, title: str = "", budget_per_person: int | None = None, total_budget: int | None = None,
          max_eta_minutes: int | None = None, people: list[str] | None = None, host_eats: bool = True, host_wants: str = "",
          avoid_allergens: list[str] | None = None, diet: str | None = None, severe_allergy: bool = False) -> dict:
    if budget_per_person is None and total_budget is None:
        budget_per_person = user.budget
    group = GroupOrder(
        code="".join(secrets.choice(_LETTERS) for _ in range(10)), host_id=user.id, host=user,
        title=_clean_name(title, 60) if title.strip() else "Group order",
        expected=list(dict.fromkeys(_clean_name(p) for p in people or []))[:MAX_PEOPLE],
        budget_per_person=_whole(budget_per_person, "Budget per person", 1, 10_000),
        total_budget=_whole(total_budget, "Total budget", 1, 100_000),
        max_eta_minutes=_whole(max_eta_minutes, "Delivery time", 5, 240), expires_at=now() + timedelta(hours=OPEN_HOURS),
    )
    if host_eats:
        group.members.append(GroupMember(user_id=user.id, name=_clean_name(user.name or "Host"),
                                         needs=_needs(diet or None, avoid_allergens, severe_allergy, host_wants)))
    db.add(group)
    db.flush()
    return {**host_view(db, group), "next_step": "Give the user the link to share. Everyone enters their own diet, allergies and "
            "wishes there, privately: do not ask the host about other people's. When people have answered, call plan_group_order."}


def view(db: Session, user: User, group: str | None = None) -> dict:
    return host_view(db, _hosted(db, user, group))


# --- Finding the place ---------------------------------------------------------------------------
def _kitchens(nearby) -> list[Kitchen]:
    return [Kitchen(r.id, travel_minutes(km), frozenset(words_in(r.cuisine)), tuple(r.dishes),
                    {d.id: frozenset(words_in(d.name)) for d in r.dishes}) for r, km in nearby if r.is_open]


def _need(member: GroupMember, host: User, vocabulary: set[str]) -> Need:
    rules, answer = member_rules(member, host), member.needs or {}
    asked = read_query(answer.get("wants", ""), vocabulary)
    max_spice = answer.get("max_spice")
    return Need(rules.diet, tuple(rules.avoid), rules.severe, frozenset(asked.words), asked.min_spice,
                max_spice if max_spice is not None else asked.max_spice)


def _limits(group: GroupOrder) -> Limits:
    return Limits(group.budget_per_person or inf, group.total_budget or inf, group.max_eta_minutes or inf)


def _nobody_works(group: GroupOrder, answer: Answer, names: dict[str, str], size: int, only: str | None) -> Refusal:
    """Say what is wrong and the smallest thing that would fix it. Diets and allergies are never offered as the thing to give up."""
    ways = {
        "minutes": f"waiting up to {{}} minutes instead of {group.max_eta_minutes}",
        "total_budget": f"a total budget of ₹{{}} instead of ₹{group.total_budget}",
        "budget_per_person": f"₹{{}} per person instead of ₹{group.budget_per_person}",
    }
    details = {"smallest_changes": answer.help}
    if answer.help:
        text = "It would work with " + ", or ".join(ways[k].format(v) for k, v in answer.help.items()) + "."
    elif only and answer.most_fed:
        text = f"No budget or waiting time would change that; it can feed {answer.most_fed[1]} of {size}. Leave out restaurant_id to look everywhere."
    elif answer.most_fed:
        place, fed = names[answer.most_fed[0]], answer.most_fed[1]
        details["feeds_most"] = {"restaurant_id": answer.most_fed[0], "restaurant": place, "people": fed, "of": size}
        text = (f"No budget or waiting time would change that. {place} comes closest and can feed {fed} of {size}. The others can order "
                "separately, or people can check their answers on their own page.")
    else:
        text = "It would need more time and more money together."
    return Refusal("NO_PLACE_FOR_EVERYONE", f"{only or 'No open restaurant nearby'} {'cannot' if only else 'can'} feed all {size} people within the limits. {text}", **details)


def host_said(group: GroupOrder, avoid_allergens: list[str] | None, diet: str | None, severe_allergy: bool) -> None:
    """The host's own rules, said in chat after starting the group. They add to what we know and never loosen it."""
    row = next((m for m in group.members if m.user_id and m.needs), None)
    if row and (avoid_allergens or diet or severe_allergy):
        old = row.needs
        new = _needs(diet or None, [*old["allergens"], *(avoid_allergens or [])], severe_allergy or old["severe"], old["wants"], old["max_spice"])
        row.needs = {**new, "diet": stricter_diet(new["diet"], old["diet"]) if new["diet"] else old["diet"]}


def keep_what_was_said(db: Session, user: User, said: dict) -> None:
    """After a refused plan: the host's allergy stays known, see ordering.keep_what_was_said."""
    lock_cart(db, user)
    host_said(_hosted(db, user, said.get("group")), said.get("avoid_allergens"), said.get("diet"), said.get("severe_allergy", False))


def plan(db: Session, user: User, group: str | None = None, restaurant_id: str | None = None, start_over: bool = False,
         avoid_allergens: list[str] | None = None, diet: str | None = None, severe_allergy: bool = False) -> dict:
    """Find the place and return a preview with a confirmation id, like preview_order does for a cart.

    A plan that still works is kept, so nobody's dish changes without a reason. Dishes people chose themselves are kept
    whenever the restaurant stays the same.
    """
    lock_cart(db, user)
    order = _hosted(db, user, group)
    _still_open(db, order)
    members = order.members
    if not members:
        raise Refusal("NOBODY_ANSWERED", "Nobody has answered yet. Share the link first.")
    host_said(order, avoid_allergens, diet, severe_allergy)

    nearby = nearby_restaurants(db, user)
    names = {r.id: r.name for r, _ in nearby}
    words = vocabulary_of(nearby)
    needs, limits = [_need(m, user, words) for m in members], _limits(order)
    kitchens = everywhere = _kitchens(nearby)
    cravings = [n.craving for n in needs if n.craving]
    if not cravings or not all("dessert" in c for c in cravings):  # safe and well rated, but not lunch
        kitchens = [k for k in kitchens if "dessert" not in k.cuisine]
    old_picks = (order.plan or {}).get("picks", {})
    old_place = (order.plan or {}).get("restaurant_id")

    considered = kitchens
    if restaurant_id:
        considered = [k for k in everywhere if k.id == str(restaurant_id).strip().upper()]
        if not considered:
            raise Refusal("NOT_FOUND", f"'{restaurant_id}' is not an open restaurant that delivers to you.")
    answer = None
    if order.plan and not start_over and not restaurant_id and set(old_picks) == {m.id for m in members}:
        as_it_is = {(old_place, i): old_picks[m.id]["dish_id"] for i, m in enumerate(members)}
        same = find_place([k for k in kitchens if k.id == old_place], needs, limits, as_it_is)
        if same.plans and all(c.dish_id == as_it_is[(old_place, i)] for i, c in enumerate(same.plans[0].picks)):
            answer = same
    if answer is None:
        own = {(old_place, i): old_picks[m.id]["dish_id"] for i, m in enumerate(members)
               if not start_over and old_picks.get(m.id, {}).get("own_choice")}
        answer = find_place(considered, needs, limits, own)
        if not answer.plans:
            raise _nobody_works(order, answer, names, len(members), names[considered[0].id] if restaurant_id else None)
        best = answer.plans[0]
        order.plan = {"restaurant_id": best.kitchen.id, "picks": {
            m.id: {"name": m.name, "dish_id": c.dish_id, "own_choice": own.get((best.kitchen.id, i)) == c.dish_id,
                   "confirmed": old_picks.get(m.id, {}).get("dish_id") == c.dish_id and bool(old_picks[m.id].get("confirmed"))}
            for i, (m, c) in enumerate(zip(members, best.picks, strict=True))}}

    quote = group_quote(db, user, order)
    confirmation = new_confirmation(db, user, quote)
    warnings, limit = [], get_settings().high_value_limit
    if quote["total"] > limit:
        warnings.append(f"This order is above ₹{limit}, so it needs a second yes after the first one.")
    unchecked = sum(bool(member_rules(m, user).unknown) for m in members)
    if unchecked:
        warnings.append(f"{unchecked} of {len(members)} people named an allergy that restaurants do not declare. They were told on their own page.")
    # With only one guest, "someone's diet" would point at that guest, so the reasons are left out.
    guests = sum(m.user_id is None for m in members)
    waiting = host_view(db, order)["waiting_for"]
    if waiting:
        warnings.append(f"Not answered yet: {', '.join(waiting)}.")
    result = {
        "group": order.code, "confirmation_id": confirmation.id, "expires_at": aware(confirmation.expires_at).isoformat(),
        **{k: quote[k] for k in ("restaurant_id", "restaurant", "items", "total", "address", "eta_minutes")},
        "people": [{**p, "confirmed": bool(order.plan["picks"][m.id].get("confirmed"))} for p, m in zip(quote["people"], members, strict=True)],
        "needs_second_confirmation": quote["total"] > limit, "warnings": warnings,
        "checks": ["No dish breaks the diet or declared allergies of the person it is for", f"{quote['restaurant']} is open and delivers to you",
                   "Your yes covers only these people, dishes, prices and address"],
        "next_step": "Show the restaurant, who gets what, the total and the address. Call place_order only after the user says yes.",
    }
    if len(considered) > 1 and answer.ruled_out:
        out = answer.ruled_out
        reasons = [(out[k], why) for k, why in (("needs", "someone's diet or allergy"), ("budget", "the budget"),
                                                                ("time", "the delivery time")) if out[k]]
        result["why"] = f"Works for all {len(members)}. Of {len(kitchens)} open places nearby, {sum(out.values())} could not feed everyone"
        if guests > 1:
            result["why"] += (f" because of {reasons[0][1]}" if len(reasons) == 1
                              else ": " + ", ".join(f"{n} because of {why}" for n, why in reasons))
        result["why"] += "."
    result["other_places"] = [{"restaurant_id": p.kitchen.id, "restaurant": names[p.kitchen.id], "total": p.total, "eta_minutes": p.minutes}
                              for p in answer.plans[1:]]
    return result


# --- What a guest can do. The link lets anyone answer; the key lets them change only their own answer. -------------
def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _me(group: GroupOrder, key: str | None) -> GroupMember | None:
    hashed = _hash(key) if key else None
    return next((m for m in group.members if hashed and m.key_hash and secrets.compare_digest(m.key_hash, hashed)), None)


def _locked_for_guest(db: Session, code: str, key: str | None = None) -> tuple[GroupOrder, GroupMember | None]:
    """Guests change the group under the host's lock, so a change and a place_order can never overlap."""
    group = _find(db, code)
    lock_cart(db, group.host)
    db.refresh(group)
    _still_open(db, group)
    me = _me(group, key)
    if key is not None and me is None:
        raise Refusal("NOT_FOUND", "We could not find your answer in this group. Please answer again.")
    return group, me


def _swaps(db: Session, group: GroupOrder, me: GroupMember) -> list[dict]:
    """Other dishes at the planned restaurant that suit this person and still fit the group's limits."""
    nearby = nearby_restaurants(db, group.host)
    kitchen = next((k for k in _kitchens(nearby) if k.id == group.plan["restaurant_id"]), None)
    if kitchen is None:
        return []
    limits, picks = _limits(group), group.plan["picks"]
    others = sum(db.get(Dish, p["dish_id"]).price for member_id, p in picks.items() if member_id != me.id)
    need, dishes = _need(me, group.host, vocabulary_of(nearby)), {d.id: d for d in kitchen.dishes}
    fits = [c for c in safe_choices(need, kitchen) if c.price <= limits.per_person and others + c.price <= limits.total
            and kitchen.travel_minutes + c.prep_minutes <= limits.minutes and c.dish_id != picks[me.id]["dish_id"]]
    different = {}  # menus list some dishes twice, with the same name and price
    for c in sorted(fits, key=lambda c: (-c.liking, c.price, c.dish_id)):
        different.setdefault((dishes[c.dish_id].name, c.price), c)
    return [dish_view(dishes[c.dish_id], kitchen.travel_minutes + c.prep_minutes) for c in list(different.values())[:12]]


def guest_view(db: Session, code: str, key: str | None = None) -> dict:
    group = _find(db, code)
    status, me, order = _status(db, group), _me(group, key), _order_of(db, group)
    result = {"title": group.title, "host": next((m.name for m in group.members if m.user_id), group.host.name or "The host"),
              "status": status, "answered": [m.name for m in group.members],
              "names": [n for n in group.expected if n.lower() not in {m.name.lower() for m in group.members}]}
    if me:
        result["me"] = {"name": me.name, "needs": me.needs}
        if me.needs:
            unknown = member_rules(me, group.host).unknown
            if unknown:
                result["me"]["warning"] = (f"Restaurants do not declare {', '.join(unknown)}, so we cannot check it. Please ask the "
                                           "restaurant before you eat.")
        pick = (group.plan or {}).get("picks", {}).get(me.id)
        if pick:
            dish = db.get(Dish, pick["dish_id"])
            result["my_dish"] = {"dish_id": dish.id, "name": dish.name, "price": dish.price, "spice_level": dish.spice_level,
                                 "declared_allergens": dish.allergens, "restaurant": dish.restaurant.name, "confirmed": bool(pick.get("confirmed"))}
            if status == "planned":
                result["swaps"] = _swaps(db, group, me)
    if order:
        seen = order_view(db, order)
        result["order"] = {k: seen[k] for k in ("status", "restaurant", "eta_minutes")}
    return result


def join(db: Session, code: str, name: str, diet: str, allergens: list[str] | None = None, severe: bool = False,
         wants: str = "", max_spice: int | None = None) -> dict:
    group, _ = _locked_for_guest(db, code)
    name = _clean_name(name)
    if name.lower() in {m.name.lower() for m in group.members}:
        raise Refusal("NAME_TAKEN", f"Someone already answered as {name}. Add an initial so the host can tell you apart.")
    if len(group.members) >= MAX_PEOPLE:
        raise Refusal("GROUP_FULL", f"This group already has {MAX_PEOPLE} people.")
    key = secrets.token_urlsafe(18)
    group.members.append(GroupMember(id=new_id(), name=name, key_hash=_hash(key), needs=_needs(diet or "", allergens, severe, wants, max_spice)))
    db.flush()
    return {"key": key, **guest_view(db, code, key)}


def change_answer(db: Session, code: str, key: str, diet: str, allergens: list[str] | None = None, severe: bool = False,
                  wants: str = "", max_spice: int | None = None) -> dict:
    group, me = _locked_for_guest(db, code, key or "")
    me.needs = _needs(diet or "", allergens, severe, wants, max_spice)
    _release(group, me)
    db.flush()
    return guest_view(db, code, key)


def _release(group: GroupOrder, me: GroupMember) -> None:
    """A new answer cancels a dish this person picked for the old one."""
    if group.plan and me.id in group.plan["picks"]:
        picks = {**group.plan["picks"], me.id: {**group.plan["picks"][me.id], "own_choice": False, "confirmed": False}}
        group.plan = {**group.plan, "picks": picks}


def leave(db: Session, code: str, key: str) -> dict:
    group, me = _locked_for_guest(db, code, key or "")
    group.members.remove(me)
    db.flush()
    return guest_view(db, code)


def swap(db: Session, code: str, key: str, dish_id: str) -> dict:
    """A person picks another dish for themselves. If the host had already approved, that approval no longer fits."""
    group, me = _locked_for_guest(db, code, key or "")
    if not group.plan or me.id not in group.plan["picks"]:
        raise Refusal("NO_PLAN_YET", "The host has not picked a place yet.")
    if dish_id not in {d["dish_id"] for d in _swaps(db, group, me)}:
        raise Refusal("NOT_POSSIBLE", "That dish does not fit your answer or the group's limits.")
    picks = {**group.plan["picks"], me.id: {"name": me.name, "dish_id": dish_id, "own_choice": True, "confirmed": True}}
    group.plan = {**group.plan, "picks": picks}
    db.flush()
    return guest_view(db, code, key)


def confirm_dish(db: Session, code: str, key: str, dish_id: str) -> dict:
    """The person who will eat it says it is fine. Labels can be wrong; they know their own body."""
    group, me = _locked_for_guest(db, code, key or "")
    pick = (group.plan or {}).get("picks", {}).get(me.id)
    if not pick or pick["dish_id"] != dish_id:
        raise Refusal("ORDER_CHANGED", "Your dish has just changed. Please look again.")
    group.plan = {**group.plan, "picks": {**group.plan["picks"], me.id: {**pick, "confirmed": True}}}
    db.flush()
    return guest_view(db, code, key)


def forget_expired(db: Session) -> None:
    """Links that ran out without an order: erase what people told us."""
    old = db.scalars(select(GroupOrder).where(GroupOrder.expires_at <= now(), GroupOrder.members.any(GroupMember.needs.is_not(None)))
                     .options(selectinload(GroupOrder.members)))
    for group in old:
        for member in group.members:
            member.needs = None
