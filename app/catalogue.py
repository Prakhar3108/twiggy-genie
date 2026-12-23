"""Finding food: which restaurants deliver here, which dishes match, and which are safe for this person."""
import re
from dataclasses import dataclass, field
from difflib import get_close_matches
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .config import get_settings
from .errors import Refusal
from .geo import distance_km, travel_minutes
from .guardrails import ALIASES, clean_text, dish_problems, kitchen_allergens, normalize_allergens, normalize_diet, stricter_diet
from .models import Cart, Dish, Restaurant, User

# Words that carry no search meaning. "veg" is handled as a diet and "spicy" as a spice level.
_STOPWORDS = set("""a an the some any something anything food dish dishes meal item order get want need give me my i we us
for to of in on at from with and or please near nearby around good nice best tasty great restaurant restaurants place
lunch dinner breakfast brunch snack today tonight now quick fast cheap under below light kuch khana mujhe chahiye
serving plate plates person people one two three option options menu friendly free no without that which arrive arriving deliver delivered minute min
rs rupee budget max am are is it very ke ka ki andar se kam mein bhai yaar""".split())
_AVOID_WORDS = "|".join(sorted(ALIASES, key=len, reverse=True))
# "gluten free", "no peanuts", "without dairy": things to avoid, not things to look for.
_AVOIDED = re.compile(rf"\b(?:no|without|avoid|bina)\s+({_AVOID_WORDS})s?\b|\b({_AVOID_WORDS})s?[\s-]+free\b", re.I)
_SYNONYMS = {"sweet": "dessert", "mithai": "dessert", "meetha": "dessert", "chinise": "chinese", "murgh": "chicken",
             "jhinga": "prawn", "machli": "fish", "anda": "egg", "chawal": "rice", "roll": "roll"}
_SPICY = {"spicy", "teekha", "tikha", "hot"}
_MILD = {"mild", "bland"}
_MEALS = {"lunch", "dinner", "meal"}


@dataclass
class Rules:
    """What this person must avoid right now: their profile plus anything said for this order."""

    diet: str
    avoid: list[str]
    unknown: list[str]  # allergens we have no data for; always reported, never hidden
    severe: bool = False  # a safe dish is not enough: the kitchen must not cook with the allergen either
    _kitchens: dict[str, set[str]] = field(default_factory=dict, repr=False)

    def problems(self, dish: Dish) -> list[dict]:
        problems = dish_problems(dish, self.diet, self.avoid)
        if self.severe and self.avoid and not any(p["code"] == "ALLERGEN" for p in problems):
            place = dish.restaurant
            if place.id not in self._kitchens:
                self._kitchens[place.id] = kitchen_allergens(place.dishes) & set(self.avoid)
            if shared := sorted(self._kitchens[place.id]):
                problems.append({"code": "KITCHEN", "message": f"{place.name} also cooks with "
                                 f"{' and '.join(a.replace('_', ' ') for a in shared)}, and the allergy is severe"})
        return problems


def rules_for(user: User, cart: Cart | None = None, avoid_allergens: list[str] | None = None,
              diet: str | None = None, severe_allergy: bool = False) -> Rules:
    said = [*user.allergens, *(cart.extra_allergens if cart else []), *(avoid_allergens or [])]
    avoid, unknown = normalize_allergens(said)
    strictest = stricter_diet(user.diet, cart.extra_diet if cart else None)
    if diet:
        wanted = normalize_diet(diet)
        if wanted is None:
            raise Refusal("BAD_INPUT", f"Unknown diet '{diet}'. Use veg, jain, eggetarian or nonveg.")
        strictest = stricter_diet(strictest, wanted)
    severe = user.severe_allergy or severe_allergy or bool(cart and cart.extra_severe)
    return Rules(strictest, avoid, unknown, severe)


def nearby_restaurants(db: Session, user: User) -> list[tuple[Restaurant, float]]:
    """Restaurants within delivery range, nearest first. The box lets the database skip other cities."""
    reach = get_settings().max_delivery_km
    box = reach / 100  # degrees, slightly generous; the exact distance is checked below
    rows = db.scalars(
        select(Restaurant)
        .where(Restaurant.lat.between(user.lat - box, user.lat + box),
               Restaurant.lng.between(user.lng - box, user.lng + box))
        .options(selectinload(Restaurant.dishes))
    )
    pairs = [(r, distance_km(user.lat, user.lng, r.lat, r.lng)) for r in rows]
    return sorted((p for p in pairs if p[1] <= reach), key=lambda p: p[1])


# --- Text matching -------------------------------------------------------------------------------
def _stem(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


@lru_cache(maxsize=4096)
def words_in(text: str) -> tuple[str, ...]:
    return tuple(_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower()))


@dataclass
class Query:
    words: list[str]        # food words we recognised
    unknown: list[str]      # words that match nothing we sell, such as "sushi"
    diet: str | None
    min_spice: int | None
    max_spice: int | None
    is_meal: bool = False  # "dinner": a dessert shop does not count


def read_query(text: str, vocabulary: set[str]) -> Query:
    query = Query([], [], None, None, None)
    text = re.sub(r"\bnon[\s-]*veg(etarian)?\b", " ", (text or "").lower())
    for word in words_in(text):
        word = _SYNONYMS.get(word, word)
        if word in _MEALS:
            query.is_meal = True
        elif word in _SPICY:
            query.min_spice = 3
        elif word in _MILD:
            query.max_spice = 2
        elif word in ("veg", "vegetarian", "jain"):
            query.diet = stricter_diet("jain" if word == "jain" else "veg", query.diet)
        elif word in _STOPWORDS or word.isdigit():
            continue
        elif word in vocabulary:
            query.words.append(word)
        else:  # "briyani", "panner"; short words are left alone, or "ice" would become "rice"
            close = get_close_matches(word, vocabulary, n=1, cutoff=0.8) if len(word) > 4 else []
            (query.words if close else query.unknown).append(close[0] if close else word)
    return query


def vocabulary_of(nearby: list[tuple[Restaurant, float]]) -> set[str]:
    """Every word that means food here: in dish names and cuisines, not in restaurant names."""
    return ({w for r, _ in nearby for d in r.dishes for w in words_in(d.name)}
            | {w for r, _ in nearby for w in words_in(r.cuisine)})


def _named_restaurant(text: str, nearby: list[Restaurant], all_names: list[str]):
    """Was a restaurant asked for by name? Returns (asked by name, exact match, similar ones nearby).

    Names are misleading here ("Chaat Hub 1" cooks South Indian), so one shared word such as "dosa" is
    not a name match. It takes the full name, or at least two of its words.
    """
    said = set(words_in(text or ""))
    if by_id := re.search(r"\br\d{3}\b", (text or "").lower()):  # assistants also search for "R058"
        return True, next((r for r in nearby if r.id.lower() == by_id.group()), None), []

    def shared(name: str) -> int:
        return len([w for w in set(words_in(name)) & said if not w.isdigit()])

    exact = next((r for r in nearby if set(words_in(r.name)) <= said), None)
    if exact:
        return True, exact, []
    return any(shared(n) >= 2 for n in all_names), None, [r for r in nearby if shared(r.name) >= 2]


# --- Search --------------------------------------------------------------------------------------
_REASONS = {
    "allergen": "contain something to avoid ({avoid})", "diet": "do not fit a {diet} diet",
    "kitchen": "come from kitchens that also cook with it, which matters for a severe allergy",
    "price": "cost more than ₹{max_price}", "eta": "take longer than {max_eta} minutes",
    "closed": "are from restaurants closed right now", "spice": "have the wrong spice level",
    "rating": "are from restaurants rated below {min_rating}",
}


def dish_view(dish: Dish, eta: int) -> dict:
    return {
        "dish_id": dish.id, "name": dish.name, "price": dish.price, "veg_type": dish.veg_type,
        "jain_friendly": dish.jain_friendly, "spice_level": dish.spice_level, "allergens": dish.allergens,
        "rating": dish.rating, "eta_minutes": eta,
    }


def restaurant_view(restaurant: Restaurant, km: float) -> dict:
    description, changed = clean_text(restaurant.description)
    view = {
        "restaurant_id": restaurant.id, "name": clean_text(restaurant.name, 80)[0], "city": restaurant.city,
        "cuisine": restaurant.cuisine, "description": description, "rating": restaurant.rating,
        "is_open": restaurant.is_open, "open_hours": restaurant.open_hours, "price_band": restaurant.price_band,
        "distance_km": round(km, 1), "travel_minutes": travel_minutes(km),
    }
    if changed:
        view["description_note"] = "Text aimed at assistants was removed from this description."
    return view


def search(db: Session, user: User, *, query: str = "", cuisine: str | None = None, veg_only: bool = False,
           max_price: int | None = None, min_rating: float | None = None, max_eta_minutes: int | None = None,
           min_spice: int | None = None, max_spice: int | None = None, avoid_allergens: list[str] | None = None,
           diet: str | None = None, severe_allergy: bool = False, include_closed: bool = False, sort: str = "best", page: int = 1,
           page_size: int = 5) -> dict:
    avoided = [a or b for a, b in _AVOIDED.findall(query or "")]
    query = _AVOIDED.sub(" ", query or "")
    rules = rules_for(user, db.get(Cart, user.id), [*(avoid_allergens or []), *avoided], diet, severe_allergy)
    nearby = nearby_restaurants(db, user)
    vocabulary = vocabulary_of(nearby)

    cuisines_here = sorted({r.cuisine for r, _ in nearby if r.is_open})
    by_name, exact, similar = _named_restaurant(query, [r for r, _ in nearby], list(db.scalars(select(Restaurant.name))))
    if by_name and exact is None:
        note = f"No restaurant called '{query.strip()}' delivers to {user.city}. Tell the user"
        note += (" and ask whether they meant one of similar_names. Do not pick one yourself." if similar
                 else ", then offer a cuisine from cuisines_near_you or ask what they feel like.")
        return {"restaurants": [], "total_restaurants": 0, "page": 1, "has_more": False,
                "applied": {"diet": rules.diet, "avoiding": rules.avoid}, "cuisines_near_you": cuisines_here,
                "similar_names": [{"restaurant_id": r.id, "name": r.name, "cuisine": r.cuisine, "is_open": r.is_open}
                                  for r in similar[:5]], "note": note}
    if exact is not None:
        nearby = [(r, km) for r, km in nearby if r is exact]
        query = " ".join(w for w in words_in(query) if w not in (*words_in(exact.name), exact.id.lower()))

    asked = read_query(query, vocabulary)
    rules.diet = stricter_diet(rules.diet, asked.diet)
    if veg_only:
        rules.diet = stricter_diet(rules.diet, "veg")
    min_spice = min_spice if min_spice is not None else asked.min_spice
    max_spice = max_spice if max_spice is not None else asked.max_spice
    cuisine_words = set(words_in(cuisine or ""))

    # Step 1: what was asked for. Prefer dishes matching every word; otherwise the closest ones, and say so.
    candidates = []
    for restaurant, km in nearby:
        kitchen = set(words_in(restaurant.cuisine))
        if asked.is_meal and "dessert" in kitchen and "dessert" not in {*asked.words, *cuisine_words}:
            continue
        if not cuisine_words <= kitchen:  # "South Indian" must not match "North Indian"
            continue
        for dish in restaurant.dishes:
            name = set(words_in(dish.name))
            hits = sum(w in name or w in kitchen for w in asked.words)
            candidates.append((hits, restaurant, km, dish))
    best_hits = max((c[0] for c in candidates), default=0)
    partial = bool(asked.words) and best_hits < len(asked.words)
    if asked.words or asked.unknown:
        candidates = [c for c in candidates if c[0] == best_hits and best_hits > 0]

    dish_ids = set(re.findall(r"\bd\d{4}\b", query.lower()))
    if dish_ids:
        candidates = [(0, r, km, d) for r, km in nearby for d in r.dishes if d.id.lower() in dish_ids]
        partial, asked.unknown = False, [w for w in asked.unknown if w not in dish_ids] + sorted(dish_ids - {c[3].id.lower() for c in candidates})

    # Step 2: remove what this person cannot have or did not want, and remember why.
    removed: dict[str, int] = {}
    found: dict[str, tuple[Restaurant, float, list[tuple[Dish, int]]]] = {}
    for _, restaurant, km, dish in candidates:
        eta = dish.prep_minutes + travel_minutes(km)
        codes = {p["code"] for p in rules.problems(dish)}
        reason = (
            "allergen" if "ALLERGEN" in codes
            else "diet" if "DIET" in codes
            else "kitchen" if "KITCHEN" in codes
            else "closed" if not restaurant.is_open and not include_closed
            else "rating" if min_rating is not None and restaurant.rating < min_rating
            else "price" if max_price is not None and dish.price > max_price
            else "spice" if (min_spice is not None and dish.spice_level < min_spice)
                            or (max_spice is not None and dish.spice_level > max_spice)
            else "eta" if max_eta_minutes is not None and eta > max_eta_minutes
            else None
        )
        if reason:
            removed[reason] = removed.get(reason, 0) + 1
        else:
            found.setdefault(restaurant.id, (restaurant, km, []))[2].append((dish, eta))

    dish_key = {
        "price": lambda x: (x[0].price, -x[0].rating), "eta": lambda x: (x[1], x[0].price),
    }.get(sort, lambda x: (-x[0].rating, x[0].price))
    groups = [(r, km, sorted(dishes, key=dish_key)) for r, km, dishes in found.values()]
    groups.sort(key={
        "price": lambda g: g[2][0][0].price, "eta": lambda g: g[2][0][1], "rating": lambda g: -g[0].rating,
    }.get(sort, lambda g: -(g[0].rating + g[2][0][0].rating)))

    page = max(page, 1)
    shown = groups[(page - 1) * page_size: page * page_size]
    result = {
        "restaurants": [
            {**restaurant_view(r, km), "eta_minutes": min(eta for _, eta in dishes),
             "matching_dishes_total": len(dishes), "matching_dishes": [dish_view(d, eta) for d, eta in dishes[:4]]}
            for r, km, dishes in shown
        ],
        "total_restaurants": len(groups), "page": page, "has_more": len(groups) > page * page_size,
        "applied": {"diet": rules.diet, "avoiding": rules.avoid, "severe_allergy": rules.severe},
    }

    # Step 3: be honest about anything that would otherwise look like a complete answer.
    notes = []
    facts = {"avoid": ", ".join(a.replace("_", " ") for a in rules.avoid), "diet": rules.diet, "max_price": max_price,
             "max_eta": max_eta_minutes, "min_rating": min_rating}
    if asked.unknown:
        notes.append(f"No place that delivers to {user.city} serves: {', '.join(asked.unknown)}.")
    if groups and (partial or asked.unknown):
        notes.append("These are the closest matches, not what was asked for. Say so before suggesting one.")
    if cuisine_words and not candidates:
        notes.append(f"No {cuisine} restaurant delivers to {user.city}.")
    if not groups:
        result["cuisines_near_you"] = cuisines_here
    if removed and not groups:
        reasons = ", ".join(f"{n} {_REASONS[k].format(**facts)}" for k, n in sorted(removed.items(), key=lambda x: -x[1]))
        notes.append(f"Nothing left: of {sum(removed.values())} matching dishes, {reasons}. "
                     "Say this to the user and suggest something else.")
    if rules.unknown:
        notes.append(f"Restaurants do not declare {', '.join(rules.unknown)}, so it cannot be checked. Warn the user.")
    if removed:
        result["left_out"] = removed
    if notes:
        result["note"] = " ".join(notes)
    return result


def get_menu(db: Session, user: User, restaurant_id: str) -> dict:
    """The full menu. Dishes this person must not have stay visible, but are marked with the reason."""
    restaurant = db.get(Restaurant, str(restaurant_id).strip().upper(), options=[selectinload(Restaurant.dishes)])
    if restaurant is None:
        raise Refusal("NOT_FOUND", f"No restaurant with id '{restaurant_id}'. Ids look like R001; use search_restaurants.")
    rules = rules_for(user, db.get(Cart, user.id))
    km = distance_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    in_range = km <= get_settings().max_delivery_km
    dishes = []
    for dish in restaurant.dishes:
        view = dish_view(dish, dish.prep_minutes + travel_minutes(km))
        reasons = [p["message"] for p in rules.problems(dish)]
        view["can_order"] = restaurant.is_open and in_range and not reasons
        if reasons:
            view["why_not"] = "; ".join(reasons)
        dishes.append(view)
    result = {**restaurant_view(restaurant, km), "delivers_to_you": in_range, "dishes": dishes}
    if not restaurant.is_open:
        result["note"] = "This restaurant is closed and cannot take orders."
    elif not in_range:
        result["note"] = f"This restaurant is in {restaurant.city}, too far from your address to deliver."
    return result


def alternatives(db: Session, user: User, wanted: Dish, rules: Rules, limit: int = 3) -> list[dict]:
    """Safe, orderable dishes closest to one we had to refuse: similar name first, then similar price."""
    words = set(words_in(wanted.name))
    options = [
        (-len(words & set(words_in(d.name))), r.id != wanted.restaurant_id, abs(d.price - wanted.price), d.id, d, r, km)
        for r, km in nearby_restaurants(db, user) if r.is_open for d in r.dishes if not rules.problems(d)
    ]
    picked, seen = [], set()
    for *_, dish, restaurant, km in sorted(options, key=lambda o: o[:4]):
        base = dish.name.split(" (")[0]
        if base not in seen:
            seen.add(base)
            picked.append({**dish_view(dish, dish.prep_minutes + travel_minutes(km)),
                           "restaurant_id": restaurant.id, "restaurant": restaurant.name})
        if len(picked) == limit:
            break
    return picked
