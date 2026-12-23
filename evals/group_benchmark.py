"""Does choosing the restaurant last really help? Measures it on the Twiggy dataset. No LLM, no server, no network.

    python -m evals.group_benchmark

Random groups are given the same limits and compared three ways:
  A. "Best rated": the host picks the highest-rated open place nearby.
  B. "Host's pick": the host picks the place with the dish that suits the host best. This is what a normal search gives.
  C. "Genie": the restaurant is chosen last, from everyone's needs.
A and B are generous: once the place is picked, everyone still gets the best dish for them that exists there.

Colleagues are drawn from published figures for India (see SOURCES). The rows then add people with specific needs, because an average hides
them: most groups have nobody with a strict need, and those groups are easy.
"""
import json
import random
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

from app.catalogue import words_in
from app.geo import CITIES, distance_km, travel_minutes
from app.guardrails import dish_problems, kitchen_allergens
from app.matching import Kitchen, Limits, Need, find_place, safe_choices

ROOT = Path(__file__).resolve().parent.parent
ALLERGENS = ("dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish")
CRAVINGS = ("", "", "", "biryani", "paneer", "chicken", "dosa", "salad", "chinese", "rice")
SOURCES = {
    "vegetarian": (.39, "39% of Indian adults call themselves vegetarian", "https://www.pewresearch.org/short-reads/2021/07/08/eight-in-ten-indians-limit-meat-in-their-diets-and-four-in-ten-consider-themselves-vegetarian/"),
    "allergy": (.012, "1.2% of adults in Karnataka, South India, had probable food allergy: symptoms after a food plus antibodies to it", "https://pubmed.ncbi.nlm.nih.gov/27297800/"),
}
# Each row: people added to four colleagues.
ROWS = {
    "Nobody in particular": [], "One Jain": ["jain"], "One person with an allergy": ["allergy"], "One person with a severe allergy": ["severe"],
    "One Jain and one with an allergy": ["jain", "allergy"], "One Jain and one with a severe allergy": ["jain", "severe"],
}
GROUPS, LIMITS = 400, Limits(per_person=400, minutes=60)


def load() -> tuple[list, dict]:
    restaurants = json.loads((ROOT / "data/restaurants.json").read_text(encoding="utf-8"))
    menus: dict[str, list] = {}
    for d in json.loads((ROOT / "data/dishes.json").read_text(encoding="utf-8")):
        menus.setdefault(d["restaurant_id"], []).append(SimpleNamespace(**d))
    return restaurants, menus


def kitchens_near(restaurants: list, menus: dict, city: str, spot: tuple[float, float]) -> list[tuple[Kitchen, float]]:
    """Open places in the city that serve meals. Dessert shops are left out for all three ways."""
    return [(Kitchen(r["id"], travel_minutes(distance_km(*spot, r["lat"], r["lng"])), frozenset(words_in(r["cuisine"])), tuple(menus[r["id"]]),
                     {d.id: frozenset(words_in(d.name)) for d in menus[r["id"]]}), r["rating"])
            for r in restaurants if r["city"] == city and r["is_open"] and r["cuisine"] != "Desserts"]


def random_person(rng: random.Random, kind: str = "") -> Need:
    allergic = kind in ("allergy", "severe") or rng.random() < SOURCES["allergy"][0]
    craving = rng.choice(CRAVINGS)
    diet = "jain" if kind == "jain" else "veg" if rng.random() < SOURCES["vegetarian"][0] else "nonveg"
    return Need(diet, (rng.choice(ALLERGENS),) if allergic else (), kind == "severe", frozenset({craving} if craving else ()), None,
                rng.choice([None, None, 2]))


def left_out(kitchen: Kitchen, needs: list[Need]) -> int:
    """How many people cannot eat anything there within the limits."""
    return sum(not any(c.price <= LIMITS.per_person and kitchen.travel_minutes + c.prep_minutes <= LIMITS.minutes
                       for c in safe_choices(need, kitchen)) for need in needs)


def best_for(host: Need, places: list[tuple[Kitchen, float]]) -> Kitchen:
    def score(place):
        kitchen, rating = place
        return max((c.liking for c in safe_choices(host, kitchen) if c.price <= LIMITS.per_person
                    and kitchen.travel_minutes + c.prep_minutes <= LIMITS.minutes), default=-1), rating
    return max(places, key=score)[0]


def compare(added: list[str], restaurants: list, menus: dict, seed: int = 2026) -> dict:
    rng, rows = random.Random(seed), []
    for _ in range(GROUPS):
        city = rng.choice(list(CITIES))
        places = kitchens_near(restaurants, menus, city, rng.choice(list(CITIES[city].values())))
        needs = [random_person(rng, kind) for kind in ["", "", "", "", *added]]  # the first one is the host
        started = time.perf_counter()
        possible = bool(find_place([k for k, _ in places], needs, LIMITS).plans)
        rows.append({"possible": possible, "ms": (time.perf_counter() - started) * 1000,
                     "rated": left_out(max(places, key=lambda p: p[1])[0], needs), "host": left_out(best_for(needs[0], places), needs)})
    share = lambda test: sum(map(test, rows)) / len(rows)  # noqa: E731
    return {"rated": share(lambda r: r["rated"] == 0), "host": share(lambda r: r["host"] == 0), "genie": share(lambda r: r["possible"]),
            "ms": statistics.median(r["ms"] for r in rows), "slowest": max(r["ms"] for r in rows)}


def kitchen_facts(restaurants: list, menus: dict) -> list[tuple[str, int, int]]:
    """Of the dishes a plain filter calls free of an allergen: how many come from a kitchen that also cooks with it?"""
    facts = []
    for allergen in ALLERGENS:
        free = shared = 0
        for r in restaurants:
            if r["is_open"]:
                cooks = allergen in kitchen_allergens(menus[r["id"]])
                for d in menus[r["id"]]:
                    if not dish_problems(d, "nonveg", [allergen]):
                        free, shared = free + 1, shared + cooks
        facts.append((allergen, free, shared))
    return facts


def main() -> None:
    restaurants, menus = load()
    results = {name: compare(added, restaurants, menus) for name, added in ROWS.items()}
    lines = ["# Choosing the restaurant last: does it help?", "", f"Run on {time.strftime('%Y-%m-%d')} with `python -m evals.group_benchmark`: {GROUPS} random groups "
             f"per row, ₹{LIMITS.per_person} each, delivery within {LIMITS.minutes} minutes, fixed random seed.", "",
             "**Share of groups in which everyone gets something they can eat**", "",
             "| Four colleagues plus | Best-rated place | Host's pick | Genie |", "|---|---|---|---|"]
    lines += [f"| {name} | {r['rated']:.0%} | {r['host']:.0%} | **{r['genie']:.0%}** |" for name, r in results.items()]
    lines += ["", "- **Best-rated place:** the host takes the highest-rated open place nearby.",
              "- **Host's pick:** the host takes the place with the best dish for themselves, which is what a normal search gives.",
              "- **Genie:** the place is chosen last, from everyone's needs. The solver is exact, so where Genie fails, no open place works.", "",
              "Both ways of picking first are treated generously: everyone still gets the best dish for them that exists there.",
              f"One answer took {results['One Jain']['ms']:.0f} ms (median; {max(r['slowest'] for r in results.values()):.0f} ms at worst).", "",
              "**Dishes labelled free of an allergen that come from a kitchen cooking with it**", "", "| Allergen | Dishes without it | Of those, from a kitchen that uses it |", "|---|---|---|"]
    lines += [f"| {a.replace('_', ' ')} | {free} | {shared} ({shared / free:.0%}) |" for a, free, shared in kitchen_facts(restaurants, menus)]
    lines += ["", "**What this does and does not show**", "", "The four colleagues follow published figures:", ""]
    lines += [f"- {text} ([source]({url}))" for _, text, url in SOURCES.values()]
    lines += ["", "Which allergy someone has, what they crave and how much spice they like are drawn at random. The menus are the contest's synthetic dataset. So the numbers "
              "show that the method works and when it matters. They do not say how often real orders on Swiggy or Zomato fail."]
    text = "\n".join(lines) + "\n"
    (ROOT / "evals/GROUP_BENCHMARK.md").write_text(text, encoding="utf-8")
    print(text.encode("ascii", "replace").decode())


if __name__ == "__main__":
    main()
