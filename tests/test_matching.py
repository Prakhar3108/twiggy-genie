"""The group solver, checked against trying every single combination."""
import random
from itertools import product
from math import inf
from types import SimpleNamespace

import pytest

from app.guardrails import dish_problems
from app.matching import Choice, Kitchen, Limits, Need, fairest, find_place

DIETS = ("jain", "veg", "eggetarian", "nonveg")
ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")


def value(picks):
    return min(p.liking for p in picks), sum(p.liking for p in picks), -sum(p.price for p in picks)


def test_fairest_equals_trying_everything():
    rng = random.Random(7)
    impossible = 0
    for _ in range(1500):
        options = [[Choice(f"D{i}{j}", rng.randint(5, 40), 10, rng.randint(0, 12)) for j in range(rng.randint(1, 6))]
                   for i in range(rng.randint(1, 5))]
        budget = rng.choice([inf, rng.randint(20, 130)])
        every = [c for c in product(*options) if sum(p.price for p in c) <= budget]
        found = fairest(options, budget)
        if not every:
            impossible += 1
            assert found is None
        else:
            assert value(found) == max(map(value, every))
    assert impossible > 50  # the test really covered the "cannot be done" side


def kitchen(rng, n):
    dishes = tuple(SimpleNamespace(
        id=f"K{n}D{i}", name=f"Dish {i}", veg_type=rng.choice(["veg", "veg", "egg", "nonveg"]), jain_friendly=rng.random() < .5,
        allergens=rng.sample(ALLERGENS, rng.choice([0, 0, 1, 2])), price=rng.randint(100, 400), prep_minutes=rng.randint(10, 30),
        spice_level=rng.randint(0, 5), rating=rng.choice([3.0, 3.7, 4.4, 5.0])) for i in range(4))
    return Kitchen(f"K{n}", rng.randint(5, 30), frozenset({rng.choice(["chinese", "healthy"])}), dishes, {d.id: frozenset({"dish"}) for d in dishes})


def random_case(rng):
    needs = [Need(rng.choice(DIETS), tuple(rng.sample(ALLERGENS, rng.choice([0, 0, 1]))), rng.random() < .2,
                  frozenset(rng.choice([[], ["chinese"], ["healthy"]])), None, rng.choice([None, 2])) for _ in range(rng.randint(1, 3))]
    limits = Limits(rng.choice([inf, 250, 180]), rng.choice([inf, 600, 350]), rng.choice([inf, 45, 25]))
    return [kitchen(rng, n) for n in range(4)], needs, limits


def every_plan(kitchens, needs, limits):
    """Brute force, written separately from the solver's own filters."""
    for k in kitchens:
        cooks = {a for d in k.dishes for a in d.allergens}
        if any(n.severe and cooks & set(n.avoid) for n in needs):
            continue
        for dishes in product(k.dishes, repeat=len(needs)):
            if (all(not dish_problems(d, n.diet, n.avoid) for d, n in zip(dishes, needs, strict=True))
                    and max(d.price for d in dishes) <= limits.per_person and sum(d.price for d in dishes) <= limits.total
                    and k.travel_minutes + max(d.prep_minutes for d in dishes) <= limits.minutes):
                yield k, dishes


def test_a_place_is_found_exactly_when_one_exists():
    rng, found, not_found = random.Random(11), 0, 0
    for _ in range(600):
        kitchens, needs, limits = random_case(rng)
        exists = any(True for _ in every_plan(kitchens, needs, limits))
        answer = find_place(kitchens, needs, limits)
        assert bool(answer.plans) == exists
        found, not_found = found + exists, not_found + (not exists)
        for plan in answer.plans:
            assert any(k is plan.kitchen and [d.id for d in dishes] == [p.dish_id for p in plan.picks]
                       for k, dishes in every_plan([plan.kitchen], needs, limits))
        assert len(answer.plans) + sum(answer.ruled_out.values()) == len(kitchens) or len(answer.plans) == 3
    assert min(found, not_found) > 100


def test_suggested_change_is_enough_and_the_smallest():
    rng, checked = random.Random(3), 0
    fields = {"minutes": "minutes", "total_budget": "total", "budget_per_person": "per_person"}
    for _ in range(900):
        kitchens, needs, limits = random_case(rng)
        for name, new in find_place(kitchens, needs, limits).help.items():
            def works(value, name=name):
                changed = {**vars(limits), fields[name]: value}
                return any(True for _ in every_plan(kitchens, needs, Limits(**changed)))
            assert works(new) and not works(new - 1)
            checked += 1
    assert checked > 100


def test_fair_before_popular():
    """Two people love A and one hates it; everyone is fine with B. B wins, although A has the higher total."""
    options = [[Choice("A", 100, 10, 100), Choice("B", 100, 10, 60)]] * 2 + [[Choice("A2", 100, 10, 5)]]
    assert min(p.liking for p in fairest(options)) == 5  # inside one kitchen nothing better exists
    def place(name, ratings):
        dishes = tuple(SimpleNamespace(id=f"{name}{i}", name=name, veg_type=v, jain_friendly=v == "veg", allergens=[], price=100,
                                       prep_minutes=10, spice_level=s, rating=r) for i, (v, s, r) in enumerate(ratings))
        return Kitchen(name, 10, frozenset(), dishes, {d.id: frozenset() for d in dishes})
    popular = place("popular", [("nonveg", 1, 5.0), ("veg", 5, 2.5)])
    decent = place("decent", [("nonveg", 1, 4.0), ("veg", 1, 4.0)])
    needs = [Need("nonveg"), Need("nonveg"), Need("jain", max_spice=1)]
    assert find_place([popular, decent], needs).plans[0].kitchen is decent


@pytest.mark.parametrize("severe, expected", [(False, True), (True, False)])
def test_severe_allergy_rules_out_the_whole_kitchen(severe, expected):
    def dish(i, allergens):
        return SimpleNamespace(id=i, name="x", veg_type="veg", jain_friendly=True, allergens=allergens, price=100, prep_minutes=10, spice_level=1, rating=4)
    place = Kitchen("K", 10, frozenset(), (dish("safe", []), dish("peanuts", ["peanut"])), {"safe": frozenset(), "peanuts": frozenset()})
    assert bool(find_place([place], [Need("veg", ("peanut",), severe)]).plans) == expected


def test_dish_someone_chose_is_kept():
    rng = random.Random(5)
    place = kitchen(rng, 0)
    needs = [Need("nonveg"), Need("nonveg")]
    for dish in place.dishes:
        assert find_place([place], needs, fixed={("K0", 1): dish.id}).plans[0].picks[1].dish_id == dish.id
