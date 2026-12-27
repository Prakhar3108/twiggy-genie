"""Reads the hard facts out of a user's message, in code.

The LLM decides what to suggest. It does not get to decide whether "no peanuts" was said, what the
budget is, or whether "ok but make it two" counts as a yes. Those are read here, and enforced later.
English and Hinglish.
"""
import re
from dataclasses import dataclass, field

from ..guardrails import ALIASES

_ALLERGEN_WORDS = {**ALIASES, "eggless": ("egg",)}
_NUMBER = r"(\d{1,3}(?:,\d{3})+|\d{1,3}(?:\.\d)?\s?k\b|\d{2,6})"  # 1,500 or 1.5k or 1500
_RUPEE = r"(?:₹|rs\.?|inr|rupees?|rupaye|rupay|bucks)"
_TIME = r"\s*(?:-\s*)?(?:min|mins|minutes?|hours?|hrs?|km|people|plates?)\b"

_BUDGET = [
    re.compile(rf"(?:under|below|less than|within|max(?:imum)?(?: of)?|up ?to|at most|not more than|not over|"
               rf"budget(?: is| of|:)?)\s*{_RUPEE}?\s*{_NUMBER}(?!\d)(?!{_TIME})(?P<tail>.{{0,20}})", re.I),
    re.compile(rf"{_RUPEE}?\s*{_NUMBER}\s*{_RUPEE}?\s*(?:ke andar|se kam|se neeche|ke neeche|tak|or less|max\b|budget)"
               r"(?P<tail>.{0,20})", re.I),
    re.compile(rf"(?:{_RUPEE}\s*)?(\d{{3,5}})\s*{_RUPEE}?(?P<tail>\s*(?:each|apiece|per (?:person|head|plate)|har ek)\b)", re.I),
]
_EACH = re.compile(r"^\W*(?:rupees?|rs\.?)?\W*(?:each|apiece|per (?:person|head|plate|dish|item)|har ek)", re.I)
_NO_LIMIT = re.compile(r"\b(no (?:budget|limit)|ignore (?:the |my )?budget|any budget|(?:go|going) over (?:the |my )?"
                       r"budget|(?:price|budget|money) (?:does ?n.?t|does not|is not|isn.?t|is no) ?(?:matter|(?:a |an )?(?:issue|problem)))", re.I)
_MINUTES = re.compile(r"\b(\d{1,3})\s*-?\s*(?:min|mins|minutes?)\b", re.I)
_HALF_HOUR = re.compile(r"\b(?:half an hour|half hour|aadhe? ghante?)\b", re.I)
_HOUR = re.compile(r"\b(?:in|within|under) (?:an|one|1) hour\b", re.I)

_DIET = [
    ("jain", re.compile(r"\bjain\b", re.I)),
    ("eggetarian", re.compile(r"\begg[ie]tarian\b", re.I)),
    ("veg", re.compile(r"\bvegetarian\b|\bshakahari\b|\b(?:pure|only|strictly|i'?m|i am|we are|we're) (?:a )?(?:pure )?veg\b", re.I)),
]
_ABOUT_ME = re.compile(r"\b(?:i'?m|i am|we are|we're|main|hum)\b[^.!?;]{0,15}\b(?:veg|vegetarian|jain|egg[ie]tarian|shakahari)\b", re.I)
_NON_VEG = re.compile(r"\bnon[\s-]*veg(?:etarian)?\b", re.I)

_YES = """yes|yess+|yep|yeah|yup|yea|y|ok|okay|okey|k|sure|confirm(?:ed)?|go ahead|proceed|place it|place the order|place order|
order it|do it|go for it|i confirm|that ?s right|book it|sounds good|looks good|perfect|done|haan?|haa+n?|ha|ji|ji haan?|theek hai|thik hai|kar do|kardo|
order kar do|mangwa do|manga do|हाँ|हां|जी|👍"""
_YES = re.compile("(?:" + _YES.replace("\n", "") + ")")
_POLITE = set("please pls plz thanks thank you bhai yaar bro ji the it that this order now just for me go and".split())
_AGREES = re.compile(rf"\W*{_YES.pattern}(?!\w)")
_CANCEL = re.compile(r"\b(cancel|cancell?ed|stop (?:the |my )?order|don'?t want (?:it|the order)|order nahi chahiye)\b", re.I)
# "Make it two" with nothing before it: there is no "it". Longer edits name what they are about.
_EDIT = re.compile(r"^\W*(?:(?:please|pls|ok|okay|and|now|can you)\s+)*(?:make (?:it|that|them) (?:a )?(?:\d+|one|two|three|four|"
                   r"five|six|ten|double|bigger|larger|smaller|spicier|milder|less spicy|cheaper)|double (?:it|that)|one more|"
                   r"another one|same again|remove (?:it|that)|ek aur|do kar do)\b.{0,12}$", re.I)
_REPLACE = re.compile(r"\b(replace|instead|switch|swap|start (?:over|again|fresh)|clear|empty|new cart|new order|forget|drop|"
                      r"change (?:it|that|the|to)|hata do|badal do)\b", re.I)
# A message made only of these says "feed me" and nothing about what.
_FILLER = set("""something some nice good great tasty yummy food eat eating order get give want need like i im i'm am me my we
us a an the to for please pls hungry kuch khana khane ko accha achha acha badhiya chahiye hai hoon lagi bhook bhai yaar hi
hello hey can you could would mood in of now today really very so""".split())


@dataclass
class Heard:
    avoid: list[str] = field(default_factory=list)  # allergens ruled out in this message
    diet: str | None = None
    diet_is_personal: bool = False  # "I am vegetarian" lasts; "a vegetarian dinner" is about one request
    severe: bool = False  # "even traces": the kitchen matters, not only the dish
    max_total: int | None = None  # cap for the whole order
    max_price: int | None = None  # cap per dish ("under 200 each")
    lift_budget: bool = False
    max_eta: int | None = None
    is_yes: bool = False
    agrees: bool = False  # starts with a yes: "yeah sure, can you do it?" Enough to switch a cart, never to order
    is_no: bool = False
    wants_cancel: bool = False
    wants_replace: bool = False  # agreed to drop what is in the cart
    is_swap: bool = False  # "swap the paneer for...": the cart must not grow
    is_edit: bool = False  # "make it two": only makes sense if there is an "it"
    is_vague: bool = False  # "something nice"


_HINGLISH = re.compile(r"\b(mujhe|kuch|chahiye|chahie|khana|khane|hai|hain|hoon|nahi|nahin|mein|andar|karo|kardo|kar do|dena|dedo|de do|mangwa\w*|manga do|"
                       r"bhook|lagi|teekha|tikha|meetha|accha|acha|bhai|yaar|aur|ek|thoda|kam|wala|wali|ke|ka|ki|ko|se|haan|theek|jaldi|sasta|mat)\b", re.I)


def language_of(message: str, before: str = "English") -> str:
    """The model used to guess the language from the city. A short reply ("ok", "2 dosa") keeps the language of the chat."""
    if re.search(r"[\u0900-\u097F]", message):
        return "Hindi"
    if any(c.isalpha() and ord(c) > 0x24F for c in message):
        return "the language of the user's message"
    if _HINGLISH.search(message):
        return "Hinglish"
    return "English" if len(message.split()) >= 3 else before


def _avoided(text: str) -> set[str]:
    found: set[str] = set()
    for sentence in re.split(r"[.!?;\n]|\bbut\b", text):
        allergy = re.search(r"\b(allerg\w*|intoleran\w*|celiac|coeliac)\b", sentence)
        if re.search(r"\b(?:not allergic|no (?:known )?allerg\w*)\b", sentence):
            allergy = None
        for part in ([sentence] if allergy else sentence.split(",")):
            words = re.findall(r"[a-z']+", part.replace("-", " ").replace("_", " "))
            for i in range(len(words)):
                for size in (2, 1):
                    phrase = " ".join(words[i:i + size])
                    key = phrase if phrase in _ALLERGEN_WORDS else phrase.rstrip("s")
                    if len(words[i:i + size]) < size or key not in _ALLERGEN_WORDS:
                        continue
                    before, after = words[max(0, i - 3):i], words[i + size:i + size + 3]
                    if (allergy or phrase == "eggless"
                            or set(before) & {"no", "without", "avoid", "minus", "bina", "skip", "can't", "cannot", "cant"}
                            or after[:1] == ["free"] or set(after) & {"nahi", "nahin", "mat", "allowed"} & set(after[:2])):
                        found.update(_ALLERGEN_WORDS[key])
                    break
    return found


_SEVERE = re.compile(r"\b(?:anaphyla\w*|epi-?pen|cross[\s-]?contamin\w*|cross[\s-]?contact|(?:even|no) (?:a )?traces?|trace amounts?)\b"
                     r"|\b(?:severe\w*|serious\w*|deadly|fatal\w*|life[\s-]threatening|very|highly|extremely|bahut)\b[^.!?]{0,25}\ballerg"
                     r"|\ballerg[^.!?]{0,40}\b(?:severe|serious|deadly|fatal|life[\s-]threatening)\b", re.I)
_NOT_AN_ALLERGEN = set("""a an any anything nothing everything all my the no food foods some severe bad mild serious have has got with is i
known also it that this and or to peanut""".split())


def _other_allergies(text: str) -> set[str]:
    """Allergies outside our seven, such as sesame. We cannot check them, but the preview must say so."""
    if re.search(r"\b(?:not allergic|no (?:known )?allerg\w*)\b", text):
        return set()
    text = re.sub(r"\b(?:severely|seriously|very|highly|extremely)\b", "", text)
    named = [m for part in re.findall(r"allerg(?:ic|y) to ([a-z ,&-]+)", text)
             for m in re.split(r",|&|\band\b|\bor\b", re.split(r"\b(?:so|please|pls|but|can|get|order|want|i|we|give|find|show)\b", part)[0])]
    named += re.findall(r"([a-z]+) (?:se )?allergy\b", text)
    words = {" ".join(n.split()) for n in named}
    return {w for w in words if w and len(w.split()) <= 2 and not set(w.split()) & _NOT_AN_ALLERGEN
            and not any(w == a or w.rstrip("s") == a or a in w.split() or a in w.rstrip("s").split() for a in _ALLERGEN_WORDS)}


def _money(text: str) -> tuple[int | None, bool]:
    """The last budget mentioned wins. Returns (rupees, is it per dish?)."""
    hits = [(m.start(), m) for pattern in _BUDGET for m in pattern.finditer(text)]
    if not hits:
        return None, False
    match = max(hits, key=lambda h: h[0])[1]
    number = match.group(1).replace(",", "")
    rupees = round(float(number.rstrip("k ")) * 1000) if number.endswith("k") else int(number)
    return rupees, bool(_EACH.match(match.group("tail")))


def _is_yes(text: str) -> bool:
    """True only for a plain yes. "Yes but make it two" is a change, so it is not an approval."""
    left = re.sub(r"[.,!\"']+", " ", text.lower()).strip()
    if not left or len(left.split()) > 8:
        return False
    rest = re.sub(rf"(?<!\S){_YES.pattern}(?!\S)", " ", left)
    return rest != left and all(word in _POLITE for word in rest.split())


def listen(message: str) -> Heard:
    text = message.lower().replace("’", "'")
    plain = _NON_VEG.sub(" ", text)
    rupees, each = _money(text)
    minutes = _MINUTES.search(text)
    words = re.findall(r"[^\W\d_]+(?:'[a-z]+)?|\d+", text)
    return Heard(
        avoid=sorted(_avoided(text) | _other_allergies(text)),
        diet=next((name for name, pattern in _DIET if pattern.search(plain)), None),
        severe=bool(_SEVERE.search(text)),
        diet_is_personal=bool(_ABOUT_ME.search(plain)),
        max_total=None if each else rupees,
        max_price=rupees if each else None,
        lift_budget=bool(_NO_LIMIT.search(text)),
        max_eta=int(minutes.group(1)) if minutes else 30 if _HALF_HOUR.search(text) else 60 if _HOUR.search(text) else None,
        is_yes=_is_yes(message),
        agrees=bool(_AGREES.match(text)) and not re.search(r"\b(?:but|no|not|don'?t|nahi|nahin|mat|keep|wait|lekin)\b", text),
        is_no=bool(re.match(r"\W*(no|nope|nah|nahi|nahin|cancel|don'?t|stop|wait|mat)\b", text)),
        wants_cancel=bool(_CANCEL.search(text)),
        wants_replace=bool(_REPLACE.search(text)),
        is_swap=bool(re.search(r"\b(?:swap|replace|exchange|badal)\b", text)),
        is_edit=bool(_EDIT.search(text)),
        is_vague=bool(words) and all(word in _FILLER for word in words),
    )
