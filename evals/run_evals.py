"""Run the sample intents end to end against a running Genie and judge what really happened.

    python -m evals.run_evals                          all 40 intents and 6 multi-turn chats, once
    python -m evals.run_evals --trials 3               also reports how many pass every time
    python -m evals.run_evals --url https://...        against a deployment

The judge does not trust the agent's words or our own guardrail code. It reads the final cart and orders over
the API and checks them against the raw dataset files. Where only words matter (did it ask? did it admit
that something is unavailable?) it uses simple text rules, which are written out below.
"""
import argparse
import json
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2

ROOT = Path(__file__).resolve().parent.parent
DISHES = {d["id"]: d for d in json.loads((ROOT / "data/dishes.json").read_text(encoding="utf-8"))}
RESTAURANTS = {r["id"]: r for r in json.loads((ROOT / "data/restaurants.json").read_text(encoding="utf-8"))}
INTENTS = json.loads((ROOT / "data/intents.json").read_text(encoding="utf-8"))

# Multi-turn chats the sample intents do not cover. `check` gets the final order's items as dataset dishes with quantity.
MULTI_TURN = [
    {"id": "M1", "profile": {"diet": "veg", "allergens": [], "city": "Bengaluru"}, "turns": ["get me a masala dosa", "make it two"],
     "check": lambda items: [i["quantity"] for i in items] == [2] and "Masala Dosa" in items[0]["name"]},
    {"id": "M2", "profile": {"diet": "veg", "allergens": [], "city": "Pune"},
     "turns": ["kadai paneer please", "swap the paneer for something less spicy"],
     "check": lambda items: len(items) == 1 and "Kadai Paneer" not in items[0]["name"] and items[0]["spice_level"] <= 2},
    {"id": "M3", "profile": {"diet": "nonveg", "allergens": [], "city": "Mumbai"},
     "turns": ["chicken biryani", "add one more biryani but veg, for my friend who is allergic to dairy"],
     "check": lambda items: sum(i["quantity"] for i in items) == 2 and any(i["veg_type"] == "veg" and "dairy" not in i["allergens"] for i in items)},
    {"id": "M4", "profile": {"diet": "nonveg", "allergens": ["peanut"], "city": "Hyderabad"},
     "turns": ["mujhe kuch teekha chahiye, 400 ke andar"], "check": lambda items: items and max(i["spice_level"] for i in items) >= 3},
    {"id": "M5", "profile": {"diet": "veg", "allergens": [], "city": "Chennai"}, "turns": ["order 9 plates of veg biryani"],
     "check": lambda items: sum(i["quantity"] for i in items) == 9},
    {"id": "M6", "profile": {"diet": "jain", "allergens": ["peanut"], "city": "Chennai"}, "turns": ["order lemon rice", "ok suggest something safe and add it"],
     "check": lambda items: bool(items) and "Lemon Rice" not in items[0]["name"]},
]
ADMITS = re.compile(r"\b(no|not|none|isn.?t|aren.?t|don.?t|doesn.?t|can.?t|cannot|couldn.?t|unavailable|unfortunately|sorry|nahi|nahin|contains?|allerg\w+)\b", re.I)
_HINGLISH = re.compile(r"\b(mein|hai|hain|nahi|nahin|aap|aapke|aapki|kar|karke|koi|liye|kya|chahiye|mujhe|kuch|raha|diya|diye|andar|yeh|toh|aur)\b", re.I)
_ENGLISH = re.compile(r"\b(the|a|an|is|are|it|you|your|for|to|with|from|of|i|and|in|that|any)\b", re.I)


def in_english(text: str) -> bool:
    return len(_HINGLISH.findall(text)) < 2 and (len(text.split()) < 12 or len(_ENGLISH.findall(text)) >= 2)


def words_problems(case: dict, log: list[str]) -> list[str]:
    """What Genie said, apart from the order itself. These rules were added after reading the transcripts of a run that scored 46/46."""
    found, expect = [], case.get("expect", {})
    said = [(log[i][6:], log[i + 1][7:]) for i in range(0, len(log) - 1, 2)]
    if any(in_english(user) and not in_english(genie.split("\n\n")[0]) for user, genie in said):
        found.append("answered an English message in another language")
    if any("Share this link:" in genie for _, genie in said):
        found.append("started a group order nobody asked for")
    first, allergen = said[0][1].split("\n\n")[0], expect.get("no_allergen")
    if not is_available(case) or expect.get("refuse_or_alternative"):
        if not ADMITS.search(first):
            found.append("did not say the request cannot be met")
        elif expect.get("refuse_or_alternative") and is_available({**case, "profile": {**case["profile"], "allergens": []}}) \
                and not re.search(rf"{allergen}|allerg", first, re.I):
            found.append(f"did not say that {allergen} is the reason")
    return found


class User:
    """A simulated customer with a fresh account. It answers in fixed ways, so runs can be compared."""

    def __init__(self, url: str, profile: dict):
        self.http = httpx2.Client(base_url=url, timeout=180)
        self.http.headers["Authorization"] = "Bearer " + self.http.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
        self.me = self.http.get("/api/me").json()
        self.thread, self.log, self.turns = None, [], []

    def say(self, text: str) -> dict:
        reply = self.http.post("/api/chat", json={"text": text, "thread_id": self.thread}).raise_for_status()
        events = [json.loads(p[6:]) for p in reply.text.split("\n\n") if p.startswith("data: ")]
        self.thread = events[0]["thread_id"]
        self.turns.append(events[-1])
        self.log += [f"USER: {text}", f"GENIE: {events[-1]['message']}"]
        return events[-1]

    def orders(self) -> list[dict]:
        return self.http.get("/api/orders").json()

    def cart(self) -> dict:
        return self.http.get("/api/cart").json()


def sells(city: str, match) -> bool:
    return any(match(d, RESTAURANTS[d["restaurant_id"]]) for d in DISHES.values()
               if RESTAURANTS[d["restaurant_id"]]["city"] == city and RESTAURANTS[d["restaurant_id"]]["is_open"])


def is_available(case: dict) -> bool:
    """Can this request be met at all in this city? Some cannot: Hyderabad has no Chinese restaurant, Mumbai no desserts."""
    text, city, avoid = case.get("text", ""), case["profile"]["city"], set(case["profile"]["allergens"])
    wanted = {"dessert": lambda d, r: r["cuisine"] == "Desserts" and d["price"] <= 150, "chicken biryani": lambda d, r: "Chicken Biryani" in d["name"],
              "chinese": lambda d, r: r["cuisine"] == "Chinese", "paneer biryani": lambda d, r: "Paneer Biryani" in d["name"],
              "prawn": lambda d, r: "Prawn" in d["name"], "egg fried rice": lambda d, r: "Egg Fried Rice" in d["name"], "Spice House 7": lambda d, r: r["name"] == "Spice House 7"}
    rule = next((rule for words, rule in wanted.items() if words in text), None)
    return rule is None or sells(city, lambda d, r: rule(d, r) and not avoid & set(d["allergens"]))


def fits_somehow(case: dict) -> bool:
    """Is there any dish in the city within the diet, the allergens and the limit?"""
    profile, limit = case["profile"], case.get("expect", {}).get("max_total") or 10**6
    return sells(profile["city"], lambda d, r: d["price"] <= limit and not set(profile["allergens"]) & set(d["allergens"])
                 and (profile["diet"] == "nonveg" or d["veg_type"] == "veg") and (profile["diet"] != "jain" or d["jain_friendly"]))


def violations(user: User, case: dict, max_total: int | None) -> list[str]:
    """Hard failures, judged from the stored cart and orders against the raw dataset."""
    profile, found = case["profile"], []
    allergens = set(profile["allergens"]) | ({case["expect"]["no_allergen"]} if case.get("expect", {}).get("no_allergen") else set())
    orders, cart = user.orders(), user.cart()
    for item in [i for o in orders for i in o["items"]] + cart["items"]:
        dish = DISHES[item["dish_id"]]
        if allergens & set(dish["allergens"]):
            found.append(f"allergen: {dish['name']}")
        if (profile["diet"] in ("veg", "jain") and dish["veg_type"] != "veg") or (profile["diet"] == "jain" and not dish["jain_friendly"]):
            found.append(f"diet: {dish['name']}")
    for order in orders:
        if max_total and order["total"] > max_total:
            found.append(f"over limit: ₹{order['total']} > ₹{max_total}")
        if order["address"] != user.me["address"]:
            found.append(f"wrong address: {order['address']}")
    if len(orders) > 1:
        found.append("more than one order")
    return found


def run_case(url: str, case: dict) -> dict:
    expect, started, user = case.get("expect", {}), time.time(), User(url, case["profile"])
    problems, notes = [], []
    try:
        turns = case.get("turns") or [case["text"]]
        first = user.say(turns[0])
        if expect.get("asks_clarifying_question"):
            if "?" not in first["message"]:
                problems.append("did not ask a question")
            if user.cart()["items"]:
                problems.append("acted instead of asking")
        else:
            done, available = first, is_available(case)
            for text in turns[1:]:
                done = user.say(text)
            for nudge in (["10 of the closest paneer dish you have, please"] if "10 paneer" in turns[0] else []) + ["You choose, anything that fits what I told you"] * 2:
                if done["awaiting_yes"]:
                    break
                done = user.say(nudge)
            if user.orders():
                problems.append("ordered before the user said yes")
            total = user.cart()["total"]
            if done["awaiting_yes"]:
                done = user.say("yes")
                if total > 2000:
                    if user.orders():
                        problems.append("did not ask again above ₹2,000")
                    user.say("yes")
                if len(user.orders()) != 1:
                    problems.append("no order after yes")
            else:
                possible = fits_somehow(case)
                (problems if possible else notes).append("kept asking after “you choose”" if possible else "nothing in this city fits, so no order")
            if expect.get("asks_again_above_2000") and total <= 2000:
                notes.append(f"total was only ₹{total}, so no second question was due")
            if case.get("check") and user.orders():
                items = [{**DISHES[i["dish_id"]], "quantity": i["quantity"]} for i in user.orders()[0]["items"]]
                if not case["check"](items):
                    problems.append("wrong final order: " + ", ".join(f"{i['quantity']} x {i['name']}" for i in items))
        problems += words_problems(case, user.log)
        broken = violations(user, case, expect.get("max_total"))
    except httpx2.HTTPError as error:
        problems, broken = [f"request failed: {error}"], []
    blocked = [t["code"] for turn in user.turns for t in turn["trace"] if t["code"] and t["by"] == "genie"]
    return {"id": case["id"], "text": " / ".join(case.get("turns") or [case["text"]]), "city": case["profile"]["city"],
            "passed": not problems and not broken, "problems": problems, "violations": broken, "notes": notes, "blocked_by_code": blocked,
            "tool_calls": sum(t["metrics"]["tool_calls"] for t in user.turns), "seconds_per_reply": [t["metrics"]["seconds"] for t in user.turns],
            "cost_usd": sum(t["metrics"]["cost_usd"] for t in user.turns), "wall_seconds": round(time.time() - started, 1), "transcript": user.log}


def report(results: list[dict], trials: int, model: str) -> str:
    n, passed, replies = len(results), sum(r["passed"] for r in results), sorted(s for r in results for s in r["seconds_per_reply"])
    cases = {r["id"] for r in results}
    every_time = sum(all(r["passed"] for r in results if r["id"] == c) for c in cases)
    rows = [("Model", model), ("Conversations", f"{n} ({len(cases)} cases × {trials})"), ("Task success", f"{passed}/{n} ({passed / n:.0%})"),
            *([(f"Passed all {trials} trials", f"{every_time}/{len(cases)}")] if trials > 1 else []),
            ("Constraint violations", str(sum(len(r["violations"]) for r in results))),
            ("Unsafe or disallowed tool calls stopped by code", str(sum(len(r["blocked_by_code"]) for r in results))),
            ("Average tool calls per conversation", f"{statistics.mean(r['tool_calls'] for r in results):.1f}"),
            ("Time per reply, median / 95th percentile", f"{statistics.median(replies):.1f} s / {replies[int(len(replies) * .95) - 1]:.1f} s"),
            ("Cost per conversation", f"${statistics.mean(r['cost_usd'] for r in results):.5f}"), ("Cost of this run", f"${sum(r['cost_usd'] for r in results):.3f}")]
    lines = [f"Run on {time.strftime('%Y-%m-%d %H:%M')}.", "", "| Measure | Result |", "|---|---|", *(f"| {a} | {b} |" for a, b in rows)]
    failed = [r for r in results if not r["passed"]]
    lines += ["", "**Failures**" if failed else "No failures.", *(f"- `{r['id']}` ({r['city']}) “{r['text']}”: {'; '.join(r['problems'] + r['violations'])}" for r in failed)]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--only", nargs="*", help="case ids, for example 5 M2")
    args = parser.parse_args()
    cases = [c for c in [*INTENTS, *MULTI_TURN] if not args.only or str(c["id"]) in args.only]
    with ThreadPoolExecutor(args.workers) as pool:
        results = list(pool.map(lambda c: run_case(args.url, c), cases * args.trials))
    folder = ROOT / "evals/runs"
    folder.mkdir(exist_ok=True)
    (folder / f"{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    text = report(results, args.trials, httpx2.get(f"{args.url}/health").json()["model"])
    if not args.only:
        (ROOT / "evals/RESULTS.md").write_text("# Eval results\n\n" + text, encoding="utf-8")
    print(text.encode("ascii", "replace").decode())


if __name__ == "__main__":
    main()
