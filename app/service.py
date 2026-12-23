"""The one door to the shop. REST and MCP both come through here, so they cannot drift apart."""
from collections.abc import Callable

from . import catalogue, group, ordering
from .db import session_scope
from .errors import Refusal
from .models import GuardrailEvent, User

ACTIONS: dict[str, Callable[..., dict]] = {
    "search_restaurants": catalogue.search,
    "get_menu": catalogue.get_menu,
    "add_to_cart": ordering.add_to_cart,
    "update_cart_item": ordering.update_cart_item,
    "clear_cart": ordering.clear_cart,
    "view_cart": ordering.view_cart,
    "preview_order": ordering.preview_order,
    "place_order": ordering.place_order,
    "track_order": ordering.track_order,
    "cancel_order": ordering.cancel_order,
    "get_usual": ordering.usual,
    "start_group_order": group.start,
    "view_group_order": group.view,
    "plan_group_order": group.plan,
}


def run(user_id: str, action: str, **arguments) -> dict:
    """Run one action in one transaction. A refusal undoes everything except what the user said about allergies, and is logged."""
    try:
        with session_scope() as db:
            result = ACTIONS[action](db, db.get(User, user_id), **arguments)
        if "second_confirmation" in result:  # saved, but it is still a "not yet" for the caller
            raise Refusal(**result["second_confirmation"])
        return result
    except Refusal as refusal:
        with session_scope() as db:
            if action in ("add_to_cart", "preview_order") and refusal.code != "BAD_INPUT":
                ordering.keep_what_was_said(db, db.get(User, user_id), action, arguments)
            if action == "plan_group_order" and refusal.code == "NO_PLACE_FOR_EVERYONE":
                group.keep_what_was_said(db, db.get(User, user_id), arguments)
            db.add(GuardrailEvent(user_id=user_id, action=action, code=refusal.code, detail=refusal.message))
        raise
