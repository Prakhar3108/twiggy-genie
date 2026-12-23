"""Prices an order from current data, for one person's cart or for a group, and records what was approved.

Preview and place_order build the quote with the same function, so they can only differ if the world did.
"""
import hashlib
import json
import secrets
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from .catalogue import Rules, alternatives, rules_for
from .config import get_settings
from .errors import Refusal
from .geo import distance_km, travel_minutes
from .guardrails import normalize_allergens
from .models import Cart, Confirmation, Dish, GroupMember, GroupOrder, Restaurant, User, now


def lock_cart(db: Session, user: User) -> Cart:
    """Take the write lock first, so two calls at once cannot overwrite each other's changes."""
    locked = db.execute(update(Cart).where(Cart.user_id == user.id).values(version=Cart.version + 1))
    if not locked.rowcount:
        db.add(Cart(user_id=user.id, extra_allergens=[]))
        db.flush()
    return db.get(Cart, user.id, populate_existing=True)


def check_restaurant(user: User, restaurant: Restaurant) -> float:
    km = distance_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    if km > get_settings().max_delivery_km:
        raise Refusal("TOO_FAR", f"{restaurant.name} is in {restaurant.city} and does not deliver to {user.address}.")
    if not restaurant.is_open:
        raise Refusal("RESTAURANT_CLOSED", f"{restaurant.name} is closed and cannot take orders.")
    return km


def refuse_unsafe(db: Session, user: User, dish: Dish, rules: Rules) -> None:
    problems = rules.problems(dish)
    if problems:
        raise Refusal(f"BLOCKED_{problems[0]['code']}",
                      "; ".join(p["message"] for p in problems) + ". It cannot be ordered.",
                      alternatives=alternatives(db, user, dish, rules))


def cart_quote(db: Session, user: User, cart: Cart) -> dict:
    if not cart.items:
        raise Refusal("EMPTY_CART", "The cart is empty. Add a dish first. If the user just ordered, "
                      "check track_order: the order may already exist.")
    rules = rules_for(user, cart)
    km = check_restaurant(user, cart.restaurant)
    for line in cart.items:
        refuse_unsafe(db, user, line.dish, rules)
    items = [{"dish_id": i.dish_id, "name": i.dish.name, "quantity": i.quantity, "unit_price": i.dish.price,
              "line_total": i.dish.price * i.quantity} for i in cart.items]
    return {
        "restaurant_id": cart.restaurant_id, "restaurant": cart.restaurant.name, "items": items,
        "total": sum(i["line_total"] for i in items), "address": user.address, "lat": user.lat, "lng": user.lng,
        "diet": rules.diet, "avoiding": rules.avoid, "unverified_allergens": rules.unknown, "severe_allergy": rules.severe,
        "eta_minutes": max(i.dish.prep_minutes for i in cart.items) + travel_minutes(km),
    }


# --- Groups --------------------------------------------------------------------------------------
def member_rules(member: GroupMember, host: User) -> Rules:
    """The host's rules come from their live profile, a guest's from their own answer."""
    needs = member.needs or {}
    if member.user_id:
        return rules_for(host, None, needs.get("allergens"), needs.get("diet"), needs.get("severe", False))
    avoid, unknown = normalize_allergens(needs.get("allergens"))
    return Rules(needs.get("diet", "jain"), avoid, unknown, needs.get("severe", False))


def group_quote(db: Session, host: User, group: GroupOrder) -> dict:
    """Refusals here never say who has which need. The host reads them."""
    picks = (group.plan or {}).get("picks", {})
    changes = [f"{m.name} joined" for m in group.members if m.id not in picks]
    changes += [f"{p['name']} left" for member_id, p in picks.items() if member_id not in {m.id for m in group.members}]
    if changes or not picks:
        raise Refusal("ORDER_CHANGED", f"The group changed since this plan was made: {', '.join(changes) or 'there is no plan'}. "
                      "Nothing was ordered. Call plan_group_order again.", changes=changes)
    restaurant = db.get(Restaurant, group.plan["restaurant_id"])
    km = check_restaurant(host, restaurant)
    people, lines, slowest = [], {}, 0
    for member in group.members:
        dish = db.get(Dish, picks[member.id]["dish_id"])
        if member_rules(member, host).problems(dish):
            raise Refusal("ORDER_CHANGED", "Someone changed their answer, and a dish in this plan no longer suits the person it is "
                          "for. Nothing was ordered. Call plan_group_order again.", changes=["someone changed their answer"])
        people.append({"name": member.name, "dish_id": dish.id, "dish": dish.name, "price": dish.price})
        line = lines.setdefault(dish.id, {"dish_id": dish.id, "name": dish.name, "quantity": 0, "unit_price": dish.price, "for": []})
        line["quantity"] += 1
        line["for"].append(member.name)
        slowest = max(slowest, dish.prep_minutes)
    items = [{**line, "line_total": line["unit_price"] * line["quantity"]} for _, line in sorted(lines.items())]
    return {
        "group": group.code, "restaurant_id": restaurant.id, "restaurant": restaurant.name, "items": items, "people": people,
        "total": sum(i["line_total"] for i in items), "address": host.address, "lat": host.lat, "lng": host.lng,
        "eta_minutes": slowest + travel_minutes(km),
    }


# --- Approval ------------------------------------------------------------------------------------
def fingerprint(quote: dict) -> str:
    """Everything the user agreed to. The ETA is an estimate, so it is left out."""
    agreed = {k: v for k, v in quote.items() if k != "eta_minutes"}
    return hashlib.sha256(json.dumps(agreed, sort_keys=True).encode()).hexdigest()


def new_confirmation(db: Session, user: User, quote: dict, step: int = 1) -> Confirmation:
    confirmation = Confirmation(
        id=f"cnf_{secrets.token_hex(10)}", user_id=user.id, group_code=quote.get("group"), fingerprint=fingerprint(quote),
        snapshot=quote, total=quote["total"], step=step,
        expires_at=now() + timedelta(seconds=get_settings().confirmation_ttl_seconds),
    )
    db.add(confirmation)
    db.flush()
    return confirmation


def differences(old: dict, new: dict) -> list[str]:
    was, is_ = ({i["dish_id"]: i for i in q["items"]} for q in (old, new))
    changes = [f"{b['name']} now gets {b['dish']} instead of {a['dish']}" for a, b in
               zip(old.get("people", []), new.get("people", []), strict=False) if a["name"] == b["name"] and a["dish_id"] != b["dish_id"]]
    for dish_id in sorted(was | is_) if not changes else []:
        a, b = was.get(dish_id), is_.get(dish_id)
        if a is None:
            changes.append(f"{b['name']} was added")
        elif b is None:
            changes.append(f"{a['name']} was removed")
        else:
            if a["quantity"] != b["quantity"]:
                changes.append(f"{a['name']}: quantity {a['quantity']} is now {b['quantity']}")
            if a["unit_price"] != b["unit_price"]:
                changes.append(f"{a['name']}: price ₹{a['unit_price']} is now ₹{b['unit_price']}")
    if old["address"] != new["address"]:
        changes.append(f"delivery address was {old['address']}, now {new['address']}")
    return changes or ["the diet, allergy or location settings changed"]
