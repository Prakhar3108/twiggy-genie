"""Cart, preview, order, tracking, cancellation. Every rule that protects the customer is enforced here,
so it holds for Genie, for Claude or Cursor over MCP, and for plain API calls.

Three promises:
1. You get exactly what you approved. A confirmation is tied to the items, prices, address and food rules
   that were shown. If any of them changed, no order is made.
2. One yes makes one order. The confirmation id is also the retry key.
3. Unsafe food is stopped at every step, not only in search.
"""
import secrets
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .catalogue import rules_for
from .config import get_settings
from .errors import Refusal
from .geo import distance_km, travel_minutes
from .models import (Cart, CartItem, Confirmation, Dish, GroupOrder, Order, OrderEvent, OrderItem, Restaurant, User, aware,
                     now)
from .quotes import (cart_quote, check_restaurant, differences, fingerprint, group_quote, lock_cart, new_confirmation,
                     refuse_unsafe)

MAX_QUANTITY = 50
STATUSES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = ("PLACED", "ACCEPTED")


# --- Cart ----------------------------------------------------------------------------------------
def _quantity(value, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= MAX_QUANTITY:
        raise Refusal("BAD_INPUT", f"Quantity must be a whole number from {minimum} to {MAX_QUANTITY}.")
    return value


def cart_view(user: User, cart: Cart | None) -> dict:
    """What the server holds right now. Sent back after every change, so nobody has to guess."""
    if cart is None or not cart.items:
        return {"restaurant": None, "items": [], "total": 0, "budget": user.budget, "over_budget": False,
                "address": user.address, "problems": []}
    rules, restaurant = rules_for(user, cart), cart.restaurant
    items, problems = [], []
    for line in cart.items:
        items.append({"dish_id": line.dish_id, "name": line.dish.name, "quantity": line.quantity,
                      "unit_price": line.dish.price, "line_total": line.dish.price * line.quantity,
                      "spice_level": line.dish.spice_level, "allergens": line.dish.allergens})
        problems += [p["message"] for p in rules.problems(line.dish)]
    if not restaurant.is_open:
        problems.append(f"{restaurant.name} is closed")
    total = sum(i["line_total"] for i in items)
    km = distance_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    return {
        "restaurant": {"restaurant_id": restaurant.id, "name": restaurant.name}, "items": items, "total": total,
        "budget": user.budget, "over_budget": total > user.budget, "address": user.address,
        "eta_minutes": max(line.dish.prep_minutes for line in cart.items) + travel_minutes(km), "problems": problems,
    }


def view_cart(db: Session, user: User) -> dict:
    return cart_view(user, db.get(Cart, user.id))


def _empty(db: Session, cart: Cart) -> None:
    cart.items.clear()
    cart.restaurant_id, cart.restaurant = None, None
    cart.extra_allergens, cart.extra_diet, cart.extra_severe = [], None, False
    db.flush()


def _remember(cart: Cart, avoid_allergens: list[str] | None, severe_allergy: bool) -> None:
    """Keep what was said for this order, so a later step cannot forget it."""
    if avoid_allergens:
        cart.extra_allergens = sorted({*cart.extra_allergens, *(str(a) for a in avoid_allergens)})
    cart.extra_severe = cart.extra_severe or bool(severe_allergy)


def keep_what_was_said(db: Session, user: User, action: str, said: dict) -> None:
    """After a refusal. "I'm allergic to peanuts" stays true when the call that carried it was refused; otherwise the same call
    without the allergy would go through a moment later."""
    if said.get("avoid_allergens") or said.get("severe_allergy") or said.get("diet"):
        cart = lock_cart(db, user)
        _remember(cart, said.get("avoid_allergens"), said.get("severe_allergy", False))
        if action == "preview_order" and said.get("diet"):  # in add_to_cart the diet is for that dish only
            cart.extra_diet = rules_for(user, cart, diet=said["diet"]).diet


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, *, avoid_allergens: list[str] | None = None,
                diet: str | None = None, severe_allergy: bool = False, replace_cart: bool = False) -> dict:
    quantity = _quantity(quantity, 1)
    dish = db.get(Dish, str(dish_id).strip().upper())
    if dish is None:
        raise Refusal("NOT_FOUND", f"No dish with id '{dish_id}'. Use a dish_id from search_restaurants or get_menu.")
    cart = lock_cart(db, user)
    refuse_unsafe(db, user, dish, rules_for(user, cart, avoid_allergens, diet, severe_allergy))
    check_restaurant(user, dish.restaurant)

    removed = []
    if cart.items and cart.restaurant_id != dish.restaurant_id:
        held = [f"{line.quantity} x {line.dish.name}" for line in cart.items]
        if not replace_cart:
            raise Refusal("DIFFERENT_RESTAURANT",
                          f"The cart already has {', '.join(held)} from {cart.restaurant.name}. One order comes from one "
                          "restaurant. Ask the user before replacing it, then call again with replace_cart=true.",
                          cart=cart_view(user, cart))
        removed, said = held, (cart.extra_allergens, cart.extra_diet, cart.extra_severe)
        _empty(db, cart)
        cart.extra_allergens, cart.extra_diet, cart.extra_severe = said
    _remember(cart, avoid_allergens, severe_allergy)
    cart.restaurant_id, cart.restaurant = dish.restaurant_id, dish.restaurant
    line = next((i for i in cart.items if i.dish_id == dish.id), None)
    if line:
        line.quantity = _quantity(line.quantity + quantity, 1)
    else:
        cart.items.append(CartItem(dish_id=dish.id, dish=dish, quantity=quantity))
    db.flush()
    result = cart_view(user, cart)
    if removed:
        result["removed_items"] = removed
    return result


def update_cart_item(db: Session, user: User, dish_id: str, quantity: int) -> dict:
    """Set the exact quantity of a dish already in the cart. 0 removes it."""
    quantity = _quantity(quantity, 0)
    cart = lock_cart(db, user)
    line = next((i for i in cart.items if i.dish_id == str(dish_id).strip().upper()), None)
    if line is None:
        raise Refusal("NOT_IN_CART", f"'{dish_id}' is not in the cart. Use add_to_cart to add a new dish.",
                      cart=cart_view(user, cart))
    if quantity:
        line.quantity = quantity
    else:
        cart.items.remove(line)
    if not cart.items:  # allergies said for this order stay: the next dish needs them too
        cart.restaurant_id, cart.restaurant = None, None
    db.flush()
    return cart_view(user, cart)


def clear_cart(db: Session, user: User) -> dict:
    cart = lock_cart(db, user)
    _empty(db, cart)
    return cart_view(user, cart)


# --- Preview and place ---------------------------------------------------------------------------
def _warnings(user: User, cart: Cart, quote: dict) -> list[str]:
    warnings, limit = [], get_settings().high_value_limit
    if quote["total"] > limit:
        warnings.append(f"This order is above ₹{limit}, so it needs a second yes after the first one.")
    if quote["total"] > user.budget:
        warnings.append(f"This is ₹{quote['total'] - user.budget} over the usual budget of ₹{user.budget}.")
    if quote["unverified_allergens"]:
        warnings.append(f"Restaurants do not declare {', '.join(quote['unverified_allergens'])}, so we could not check it.")
    also_cooked = sorted({a for d in cart.restaurant.dishes for a in d.allergens} & set(quote["avoiding"]))
    if also_cooked:
        warnings.append(f"This kitchen also cooks dishes with {', '.join(a.replace('_', ' ') for a in also_cooked)}. "
                        "For a severe allergy, check with the restaurant.")
    return warnings


def _checks(quote: dict) -> list[str]:
    """What cart_quote has just checked, in words. It refuses the cart when any of these is not true."""
    diet = {"veg": "vegetarian", "jain": "Jain", "eggetarian": "eggetarian"}.get(quote["diet"])
    avoiding = ", ".join(a.replace("_", " ") for a in quote["avoiding"])
    return [*([f"Every dish fits a {diet} diet"] if diet else []),
            *([f"No dish declares {avoiding}"] if avoiding else []),
            f"{quote['restaurant']} is open and delivers to you",
            "Your yes covers only these dishes, prices and address"]


def preview_order(db: Session, user: User, max_total: int | None = None, avoid_allergens: list[str] | None = None,
                  diet: str | None = None, severe_allergy: bool = False) -> dict:
    """`avoid_allergens` and `diet` also apply to dishes added earlier ("wait, I'm allergic to peanuts")."""
    cart = lock_cart(db, user)
    _remember(cart, avoid_allergens, severe_allergy)
    if diet:
        cart.extra_diet = rules_for(user, cart, diet=diet).diet
    quote = cart_quote(db, user, cart)
    if max_total is not None and quote["total"] > max_total:
        raise Refusal("OVER_LIMIT", f"The total is ₹{quote['total']}, above the ₹{max_total} limit set for this order. "
                      "Nothing was confirmed. Make the order cheaper or ask the user to raise the limit.",
                      cart=cart_view(user, cart))
    confirmation = new_confirmation(db, user, quote)
    return {
        "confirmation_id": confirmation.id, "expires_at": aware(confirmation.expires_at).isoformat(),
        **{k: quote[k] for k in ("restaurant", "items", "total", "address", "eta_minutes")},
        "needs_second_confirmation": quote["total"] > get_settings().high_value_limit,
        "checks": _checks(quote), "warnings": _warnings(user, cart, quote),
        "next_step": "Show the items, total and address to the user. Call place_order only after they say yes.",
    }


def place_order(db: Session, user: User, confirmation_id: str) -> dict:
    """Create the order, or say exactly why not.

    For an order above the high-value limit the first call returns {"second_confirmation": ...} instead.
    """
    cart = lock_cart(db, user)  # also makes parallel place_order calls for one user wait in line
    confirmation = db.get(Confirmation, str(confirmation_id or "").strip(), populate_existing=True)
    if confirmation is None or confirmation.user_id != user.id:
        raise Refusal("INVALID_CONFIRMATION", "That confirmation id is not valid. Call preview_order, show the result to "
                      "the user, and use the id it returns.")
    if confirmation.used_at:
        # A retry after a lost reply. Return the first order instead of failing or ordering again.
        order = db.scalars(select(Order).where(Order.confirmation_id == confirmation.id)).one()
        return {**order_view(db, order), "already_placed": True,
                "note": "This confirmation was already used. This is the original order; no new one was created."}
    if aware(confirmation.expires_at) <= now():
        raise Refusal("CONFIRMATION_EXPIRED", "This confirmation has expired. Call preview_order again and ask the user again.")
    group = db.get(GroupOrder, confirmation.group_code, populate_existing=True) if confirmation.group_code else None
    if group and db.scalar(select(Order.id).where(Order.group_code == group.code)):
        raise Refusal("ALREADY_ORDERED", "This group has already ordered. No second order was created. Check track_order.")
    if not group and not cart.items:
        raise Refusal("ORDER_CHANGED", "The cart is empty now, so nothing was ordered with this id. If the user just "
                      "ordered, check track_order before trying again.")

    quote = group_quote(db, user, group) if group else cart_quote(db, user, cart)
    if fingerprint(quote) != confirmation.fingerprint:
        changes = differences(confirmation.snapshot, quote)
        raise Refusal("ORDER_CHANGED", f"Something changed since the user approved this: {'; '.join(changes)}. No order was "
                      f"placed. Call {'plan_group_order' if group else 'preview_order'} and ask the user again.",
                      changes=changes, approved_total=confirmation.total, current_total=quote["total"])
    if quote["total"] > get_settings().high_value_limit and confirmation.step == 1:
        second = new_confirmation(db, user, quote, step=2)
        return {"second_confirmation": {
            "code": "SECOND_CONFIRMATION_REQUIRED",
            "message": f"NOT placed yet. ₹{quote['total']} is above ₹{get_settings().high_value_limit}. Tell the user the "
                       "total and ask once more. If they say yes again, call place_order with this new confirmation_id.",
            "confirmation_id": second.id, "expires_at": aware(second.expires_at).isoformat(), "total": quote["total"],
        }}

    order = Order(
        id=f"ORD-{secrets.token_hex(4).upper()}", user_id=user.id, restaurant_id=quote["restaurant_id"],
        confirmation_id=confirmation.id, group_code=confirmation.group_code, status="PLACED", total=quote["total"], address=quote["address"],
        eta_minutes=quote["eta_minutes"], placed_at=now(),
        items=[OrderItem(dish_id=i["dish_id"], name=i["name"], unit_price=i["unit_price"], quantity=i["quantity"],
                         people=i.get("for", [])) for i in quote["items"]],
    )
    order.events.append(OrderEvent(status="PLACED", at=order.placed_at))
    db.add(order)
    confirmation.used_at = now()
    if group:
        for member in group.members:
            member.needs = None  # the allergies have done their job; keep nobody's
    else:
        _empty(db, cart)
    db.flush()
    return order_view(db, order)


# --- After the order -----------------------------------------------------------------------------
def _due(order: Order, at: datetime) -> list[tuple[str, datetime]]:
    s, start = get_settings(), aware(order.placed_at)
    plan = zip(STATUSES[1:], (s.sim_accepted_s, s.sim_preparing_s, s.sim_out_for_delivery_s, s.sim_delivered_s))
    return [(status, start + timedelta(seconds=delay)) for status, delay in plan if start + timedelta(seconds=delay) <= at]


def advance(db: Session, order: Order) -> bool:
    """Bring an order up to date with the clock.

    The status depends only on time passed, so a restart or a sleeping server never leaves an order stuck.
    The WHERE clause means a cancellation that got there first always wins.
    """
    if order.status not in STATUSES or order.status == "DELIVERED":
        return False
    steps = [s for s in _due(order, now()) if STATUSES.index(s[0]) > STATUSES.index(order.status)]
    if not steps:
        return False
    moved = db.execute(update(Order).where(Order.id == order.id, Order.status == order.status).values(status=steps[-1][0]))
    if moved.rowcount:
        db.add_all(OrderEvent(order_id=order.id, status=status, at=at) for status, at in steps)
        db.flush()
    db.refresh(order)
    return bool(moved.rowcount)


def advance_all(db: Session) -> None:
    for order in db.scalars(select(Order).where(Order.status.in_(STATUSES[:-1]))):
        advance(db, order)


def order_view(db: Session, order: Order) -> dict:
    elapsed = (now() - aware(order.placed_at)).total_seconds() / 60
    finished = order.status in ("DELIVERED", "CANCELLED")
    return {
        "order_id": order.id, "status": order.status,
        "restaurant": order.restaurant.name if order.restaurant else db.get(Restaurant, order.restaurant_id).name,
        "items": [{"dish_id": i.dish_id, "name": i.name, "quantity": i.quantity, "unit_price": i.unit_price,
                   "line_total": i.unit_price * i.quantity, **({"for": i.people} if i.people else {})} for i in order.items],
        "total": order.total, "address": order.address, "placed_at": aware(order.placed_at).isoformat(),
        "eta_minutes": 0 if finished else max(1, round(order.eta_minutes - elapsed)),
        "can_cancel": order.status in CANCELLABLE,
        "history": [{"status": e.status, "at": aware(e.at).isoformat()} for e in
                    sorted(order.events, key=lambda e: (*STATUSES, "CANCELLED").index(e.status))],
    }


def find_order(db: Session, user: User, order_id: str | None = None) -> Order:
    mine = select(Order).where(Order.user_id == user.id)  # another user's order looks exactly like a missing one
    if order_id:
        order = db.scalars(mine.where(Order.id == str(order_id).strip().upper())).one_or_none()
    else:
        order = db.scalars(mine.order_by(Order.placed_at.desc()).limit(1)).one_or_none()
    if order is None:
        raise Refusal("NOT_FOUND", f"You have no order '{order_id}'." if order_id else "You have no orders yet.")
    return order


def track_order(db: Session, user: User, order_id: str | None = None) -> dict:
    order = find_order(db, user, order_id)
    advance(db, order)
    return order_view(db, order)


def cancel_order(db: Session, user: User, order_id: str) -> dict:
    if not order_id:
        raise Refusal("BAD_INPUT", "Say which order to cancel. track_order returns the latest order_id.")
    order = find_order(db, user, order_id)
    advance(db, order)
    if order.status == "CANCELLED":
        return order_view(db, order)
    done = db.execute(update(Order).where(Order.id == order.id, Order.status.in_(CANCELLABLE)).values(status="CANCELLED"))
    if not done.rowcount:
        db.refresh(order)
        raise Refusal("TOO_LATE_TO_CANCEL", f"Order {order.id} is {order.status.replace('_', ' ').lower()}, so it can no "
                      "longer be cancelled.", status=order.status)
    db.add(OrderEvent(order_id=order.id, status="CANCELLED", at=now()))
    db.flush()
    db.refresh(order)
    return order_view(db, order)


def list_orders(db: Session, user: User, limit: int = 20) -> list[dict]:
    orders = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit))
    result = []
    for order in orders:
        advance(db, order)
        result.append(order_view(db, order))
    return result


def usual(db: Session, user: User, restaurant: str | None = None) -> dict:
    """"My usual": what this person orders most, checked against today's rules and prices."""
    orders = db.scalars(select(Order).where(Order.user_id == user.id, Order.status != "CANCELLED",
                                             Order.group_code.is_(None))
                        .order_by(Order.placed_at.desc()).limit(50)).all()
    if restaurant:
        orders = [o for o in orders if restaurant.lower() in o.restaurant.name.lower() or restaurant.upper() == o.restaurant_id]
    counts = Counter(i.dish_id for o in orders for i in o.items)
    rules, dishes = rules_for(user, db.get(Cart, user.id)), []
    for dish_id, times in counts.most_common(5):
        dish = db.get(Dish, dish_id)
        typical = Counter(i.quantity for o in orders for i in o.items if i.dish_id == dish_id).most_common(1)[0][0]
        dishes.append({"dish_id": dish.id, "name": dish.name, "price": dish.price, "restaurant": dish.restaurant.name,
                       "times_ordered": times, "usual_quantity": typical,
                       "can_order": dish.restaurant.is_open and not rules.problems(dish)})
    return {"orders_looked_at": len(orders), "dishes": dishes,
            **({} if dishes else {"note": "No past orders to learn from. Ask what they would like."})}
