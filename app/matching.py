"""Finds the one restaurant that can feed a whole group, and a dish for each person.

Plain functions, no database and no LLM. The answer is exact, not a guess, so "no place works" is a fact.

What matters, in this order:
  1. Safety. A dish that is wrong for someone is removed before anything is compared. It is never traded for price or taste.
  2. The least happy person is as happy as possible (max-min fairness), so nobody is left with the leftover option.
  3. Then the group as a whole is as happy as possible.
  4. Then the order costs less.

With a shared budget, steps 2 to 4 are a multiple-choice knapsack: pick one dish per person, total price within the budget.
"""
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from math import inf

from .guardrails import dish_problems, kitchen_allergens


@dataclass(frozen=True)
class Need:
    """What one person told us, privately."""

    diet: str
    avoid: tuple[str, ...] = ()
    severe: bool = False  # also avoid kitchens that cook other dishes with the allergen
    craving: frozenset[str] = frozenset()
    min_spice: int | None = None
    max_spice: int | None = None


@dataclass(frozen=True, eq=False)  # compared by identity, so it can be a dictionary key
class Kitchen:
    id: str
    travel_minutes: int
    cuisine: frozenset[str]
    dishes: tuple
    names: dict  # dish id -> words in its name

    @cached_property
    def allergens(self) -> set[str]:
        return kitchen_allergens(self.dishes)


@dataclass(frozen=True)
class Choice:
    dish_id: str
    price: int
    prep_minutes: int
    liking: int  # 0 to 100


@dataclass(frozen=True)
class Plan:
    kitchen: Kitchen
    picks: tuple[Choice, ...]  # one per person, in the order the needs were given

    @property
    def total(self) -> int:
        return sum(p.price for p in self.picks)

    @property
    def minutes(self) -> int:
        return self.kitchen.travel_minutes + max(p.prep_minutes for p in self.picks)

    @property
    def rank(self) -> tuple:
        likings = [p.liking for p in self.picks]
        return min(likings), sum(likings), -self.total, -self.minutes, self.kitchen.id


@dataclass(frozen=True)
class Limits:
    per_person: float = inf
    total: float = inf
    minutes: float = inf


@dataclass
class Answer:
    plans: list[Plan]               # best first
    ruled_out: Counter              # why other kitchens failed: needs, budget, time
    help: dict                      # if nothing works: the smallest single change that would
    most_fed: tuple[str, int] | None  # if nothing can work: the kitchen that can feed the most people


def liking(need: Need, dish, kitchen: Kitchen) -> int:
    """How well a safe dish fits someone's wishes: craving 50, spice 20, rating 30. No craving counts as satisfied."""
    words = kitchen.names[dish.id] | kitchen.cuisine
    craving = 50 if not need.craving else round(50 * len(need.craving & words) / len(need.craving))
    too_hot = max(0, dish.spice_level - need.max_spice) if need.max_spice is not None else 0
    too_mild = max(0, need.min_spice - dish.spice_level) if need.min_spice is not None else 0
    rating = min(max((dish.rating - 2.5) / 2.5, 0), 1)
    return craving + max(0, 20 - 10 * (too_hot + too_mild)) + round(30 * rating)


def safe_choices(need: Need, kitchen: Kitchen) -> list[Choice]:
    if need.severe and kitchen.allergens & set(need.avoid):
        return []
    return [Choice(d.id, d.price, d.prep_minutes, liking(need, d, kitchen))
            for d in kitchen.dishes if not dish_problems(d, need.diet, need.avoid)]


def _cheapest_sum(options: Sequence[Sequence[Choice]]) -> float:
    return sum(min((c.price for c in o), default=inf) for o in options)


def _affordable(options: Sequence[Sequence[Choice]], budget: float) -> bool:
    """Can everyone get something? Someone without a choice makes it impossible, also when the budget has no limit."""
    return all(options) and _cheapest_sum(options) <= budget


def _useful(choices: Iterable[Choice]) -> list[Choice]:
    """Drop every choice that costs at least as much as another one without being liked more."""
    kept: list[Choice] = []
    for choice in sorted(choices, key=lambda c: (c.price, -c.liking, c.dish_id)):
        if not kept or choice.liking > kept[-1].liking:
            kept.append(choice)
    return kept


def fairest(options: Sequence[Sequence[Choice]], budget: float = inf) -> tuple[Choice, ...] | None:
    """One choice per person within the budget: best worst-off person, then best total, then cheapest. Exact."""
    if not options or any(not o for o in options):
        return None
    options = [_useful(o) for o in options]

    def at_least(floor: int) -> list[list[Choice]]:
        return [[c for c in o if c.liking >= floor] for o in options]

    # Lowering the floor only adds choices, so "affordable" flips once: binary search for the highest floor.
    floors = sorted({c.liking for o in options for c in o}, reverse=True)
    low, high = 0, len(floors)
    while low < high:
        middle = (low + high) // 2
        if _affordable(at_least(floors[middle]), budget):
            high = middle
        else:
            low = middle + 1
    if low == len(floors):
        return None
    options = at_least(floors[low])

    # Add people one at a time, keeping only the useful (price, liking) totals. Totals stay below 100 per person,
    # so the list stays short and the search is exact without trying every combination.
    rest = [sum(o[0].price for o in options[i + 1:]) for i in range(len(options))]
    totals: list[tuple[int, int, tuple[Choice, ...]]] = [(0, 0, ())]
    for choices, still_needed in zip(options, rest, strict=True):
        grown = sorted(((price + c.price, liked + c.liking, (*picks, c)) for price, liked, picks in totals for c in choices
                        if price + c.price + still_needed <= budget), key=lambda t: (t[0], -t[1]))
        totals = []
        for state in grown:
            if not totals or state[1] > totals[-1][1]:
                totals.append(state)
    return totals[-1][2]


def _within(choices: Iterable[Choice], kitchen: Kitchen, limits: Limits) -> list[Choice]:
    return [c for c in choices if c.price <= limits.per_person and kitchen.travel_minutes + c.prep_minutes <= limits.minutes]


def _smallest_changes(safe: dict, limits: Limits) -> dict:
    """For each limit on its own: the smallest new value that makes some kitchen work, with the others unchanged.

    Diets and allergies are not in this list on purpose. They are never the thing to give up.
    """
    more_minutes = more_total = more_each = inf
    for kitchen, options in safe.items():
        cheap = [[c for c in o if c.price <= limits.per_person] for o in options]
        for prep in sorted({c.prep_minutes for o in cheap for c in o}):
            if _affordable([[c for c in o if c.prep_minutes <= prep] for o in cheap], limits.total):
                more_minutes = min(more_minutes, kitchen.travel_minutes + prep)
                break
        more_total = min(more_total, _cheapest_sum([_within(o, kitchen, limits) for o in options]))
        in_time = [_within(o, kitchen, Limits(minutes=limits.minutes)) for o in options]
        if _affordable(in_time, limits.total):
            more_each = min(more_each, max(min(c.price for c in o) for o in in_time))
    found = {"minutes": (more_minutes, limits.minutes), "total_budget": (more_total, limits.total),
             "budget_per_person": (more_each, limits.per_person)}
    return {name: int(new) for name, (new, old) in found.items() if old < new < inf}


def find_place(kitchens: Sequence[Kitchen], needs: Sequence[Need], limits: Limits = Limits(),
               fixed: dict[tuple[str, int], str] | None = None, keep: int = 3) -> Answer:
    """Compare every kitchen. `fixed` holds dishes people chose themselves: {(kitchen id, person index): dish id}."""
    fixed, safe, plans, ruled_out, fed = fixed or {}, {}, [], Counter(), {}
    for kitchen in kitchens:
        options = []
        for i, need in enumerate(needs):
            choices = safe_choices(need, kitchen)
            own = [c for c in choices if c.dish_id == fixed.get((kitchen.id, i))]
            options.append(own if _within(own, kitchen, limits) else choices)
        fed[kitchen.id] = sum(bool(o) for o in options)
        if not all(options):
            ruled_out["needs"] += 1
            continue
        safe[kitchen] = options
        in_price = [_within(o, kitchen, Limits(limits.per_person)) for o in options]
        picks = fairest([_within(o, kitchen, limits) for o in options], limits.total)
        if picks:
            plans.append(Plan(kitchen, picks))
        else:
            ruled_out["time" if _affordable(in_price, limits.total) else "budget"] += 1
    plans.sort(key=lambda p: p.rank, reverse=True)
    best_fed = max(fed.items(), key=lambda f: f[1], default=None)
    return Answer(plans[:keep], ruled_out, {} if plans else _smallest_changes(safe, limits), None if safe else best_fed)
