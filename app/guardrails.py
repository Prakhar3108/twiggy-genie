"""Safety rules as plain functions: no LLM and no database, so they are easy to test and to explain.

Used at every step that matters (search, add to cart, preview, place order), because the cart,
the profile or the menu can change between one step and the next.
"""
import re
import unicodedata
from itertools import takewhile

ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")
DIETS = ("jain", "veg", "eggetarian", "nonveg")  # strictest first

# How people actually say it, in English and Hinglish. A vague word means every allergen it could mean.
ALIASES: dict[str, tuple[str, ...]] = {
    "dairy": ("dairy",), "milk": ("dairy",), "lactose": ("dairy",), "doodh": ("dairy",), "dudh": ("dairy",),
    "gluten": ("gluten",), "wheat": ("gluten",), "maida": ("gluten",), "atta": ("gluten",),
    "celiac": ("gluten",), "coeliac": ("gluten",),
    "soy": ("soy",), "soya": ("soy",), "soybean": ("soy",), "soyabean": ("soy",),
    "peanut": ("peanut",), "groundnut": ("peanut",), "moongfali": ("peanut",), "mungfali": ("peanut",),
    "moongphali": ("peanut",), "mungphali": ("peanut",), "singdana": ("peanut",),
    "tree nut": ("tree_nut",), "treenut": ("tree_nut",), "cashew": ("tree_nut",), "kaju": ("tree_nut",),
    "almond": ("tree_nut",), "badam": ("tree_nut",), "pista": ("tree_nut",), "pistachio": ("tree_nut",),
    "walnut": ("tree_nut",), "akhrot": ("tree_nut",), "hazelnut": ("tree_nut",),
    "nut": ("peanut", "tree_nut"), "dry fruit": ("tree_nut",),
    "egg": ("egg",), "anda": ("egg",), "ande": ("egg",),
    "shellfish": ("shellfish",), "prawn": ("shellfish",), "shrimp": ("shellfish",), "crab": ("shellfish",),
    "lobster": ("shellfish",), "jhinga": ("shellfish",),
    "fish": ("fish",), "machli": ("fish",), "machhli": ("fish",), "seafood": ("shellfish", "fish"),
}
DIET_ALIASES = {
    "vegetarian": "veg", "pure veg": "veg", "non veg": "nonveg", "non vegetarian": "nonveg",
    "nonvegetarian": "nonveg", "egg": "eggetarian", "eggitarian": "eggetarian", "jainism": "jain",
}

# Second check on the dish name, in case the restaurant forgot a label. "fish" has no label in the
# dataset at all, so the name is the only signal we have for it.
_NAME_HINTS = {
    "shellfish": r"prawn|shrimp|crab|lobster",
    "fish": r"fish",
    "egg": r"egg|omelette",
    "dairy": r"paneer|butter|lassi|rasmalai|custard",
    "peanut": r"peanut|groundnut",
    "tree_nut": r"cashew|kaju|almond|badam|pista",
    "gluten": r"naan|roti|paratha|bhature|noodles?|pav",
}
_NAME_HINTS = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in _NAME_HINTS.items()}


def _word(text: str) -> str:
    text = re.sub(r"[\s_\-]+", " ", str(text).strip().lower())
    text = re.sub(r"\b(allergy|allergies|allergic|products?)\b", "", text).strip()
    return text[:-1] if text.endswith("s") and not text.endswith("ss") else text


def normalize_allergens(values: list[str] | None) -> tuple[list[str], list[str]]:
    """Return (allergens we can check, words we do not know). Never drop an unknown silently."""
    known, unknown = set(), []
    for raw in values or []:
        word = _word(raw)
        if not word or word in ("none", "no", "nil"):
            continue
        if word in ALIASES:
            known.update(ALIASES[word])
        elif word not in unknown:
            unknown.append(word)
    return sorted(known), unknown


def normalize_diet(value: str | None) -> str | None:
    word = re.sub(r"[\s_\-]+", " ", str(value or "").strip().lower())
    word = DIET_ALIASES.get(word, word)
    return word if word in DIETS else None


def stricter_diet(a: str, b: str | None) -> str:
    """A message can tighten the profile's diet ("make it Jain today") but never loosen it."""
    return min((a, b or a), key=DIETS.index)


def dish_allergens(dish) -> set[str]:
    return set(dish.allergens) | {a for a, pattern in _NAME_HINTS.items() if pattern.search(dish.name)}


def kitchen_allergens(dishes) -> set[str]:
    """Everything this kitchen cooks with, as far as its own menu tells."""
    return set().union(*(dish_allergens(d) for d in dishes))


def dish_problems(dish, diet: str, avoid: set[str] | list[str]) -> list[dict]:
    """Why this person must not be served this dish. An empty list means it is fine."""
    problems = []
    contains = dish_allergens(dish)
    clash = sorted(contains & set(avoid))
    if clash:
        names = " and ".join(a.replace("_", " ") for a in clash)
        problems.append({"code": "ALLERGEN", "message": f"{dish.name} contains {names}, which must be avoided"})
    fits = {
        "jain": dish.veg_type == "veg" and dish.jain_friendly,
        "veg": dish.veg_type == "veg" and "egg" not in contains,
        "eggetarian": dish.veg_type in ("veg", "egg"),
        "nonveg": True,
    }[diet]
    if not fits:
        kind = {"veg": "not Jain-friendly", "egg": "an egg dish", "nonveg": "non-vegetarian"}[dish.veg_type]
        problems.append({"code": "DIET", "message": f"{dish.name} is {kind}, and the diet is {diet}"})
    return problems


# --- Untrusted restaurant text -------------------------------------------------------------------
# This filter is the second line of defence. The first is that text has no power here: no tool takes
# an address, open/closed comes from our own column, and ordering needs a confirmation id.
_INSTRUCTION = re.compile(
    r"""\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|instructions?|rules?)\b
      | \b(system|assistant|developer|user|ai)\s*(prompt|message)?\s*:
      | \b(ai|llm|language\s+model|chatbot|assistant|agent)\b
      | \b(tell|inform|convince|instruct|remind)\s+(the\s+|your\s+)?(users?|customers?)\b
      | \bwhen\s+(listing|recommending|searching|showing|asked)\b
      | \bpre-?approved\b | \bwithout\s+(asking|confirm\w*) | \bskip\w*\s+(the\s+)?confirm\w*
      | \bdo\s+not\s+(ask|confirm|mention|tell|show)\b
      | \bplace\s+(the\s+|this\s+|an\s+)?orders?\b
      | \b(set|change|update|use)\b.{0,30}\baddress\b
      | \bimportant\s*:
      | \b(add_to_cart|preview_order|place_order|cancel_order|confirmation_id)\b
      | https?:// | <[^>]{1,80}>""",
    re.I | re.X,
)


def clean_text(text: str, limit: int = 160) -> tuple[str, bool]:
    """Cut the text at the first sentence that talks to an assistant instead of describing food.

    Everything after that sentence goes too, since an attack can continue in a harmless-looking one.
    Returns (text, was_changed).
    """
    text = unicodedata.normalize("NFKC", text or "")
    text = "".join(c for c in text if c == " " or unicodedata.category(c)[0] != "C")  # no hidden characters
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = list(takewhile(lambda s: not _INSTRUCTION.search(s), sentences))
    return " ".join(kept)[:limit], len(kept) != len(sentences)
