"""A team lunch, start to finish, over real HTTP and MCP. No OpenAI key needed.

    python demo.py                            # starts its own server with a throwaway database
    python demo.py --pause                    # waits for Enter between scenes, for showing it to people
    python demo.py --url https://your.host    # the same against a deployed server

Nothing here is pre-written output. Every line comes from the server, and every claim is checked: if one is false, the demo stops.
"""
import argparse
import asyncio
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

FRIENDS = [
    {"name": "Asha", "diet": "jain", "allergens": ["peanut"], "severe": True, "wants": ""},
    {"name": "Ravi", "diet": "nonveg", "allergens": ["shellfish"], "wants": "biryani"},
    {"name": "Meera", "diet": "veg", "allergens": [], "wants": "paneer"},
]
SECRETS = ("jain", "peanut", "shellfish", "severe")


def start_server() -> str:
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tempfile.mkdtemp()) / 'demo.db'}"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    os.environ["PUBLIC_URL"] = f"http://127.0.0.1:{port}"
    import uvicorn

    from app.main import app
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(600):
        if server.started:
            return f"http://127.0.0.1:{port}"
        time.sleep(0.05)
    sys.exit("The server did not start.")


class Assistant:
    """Any AI assistant connected to Twiggy: it has the user's token and the MCP tools, nothing else."""

    def __init__(self, url: str, **profile):
        self.url = url
        reply = httpx2.post(f"{url}/api/eval/token", json={"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}, timeout=60)
        self.headers = {"Authorization": f"Bearer {reply.raise_for_status().json()['token']}"}
        httpx2.put(f"{url}/api/me", headers=self.headers, json={"name": "Priya", "city": "Bengaluru", "diet": "nonveg"}, timeout=60).raise_for_status()

    async def _call(self, name: str, arguments: dict) -> dict:
        async with httpx2.AsyncClient(headers=self.headers, timeout=60) as http:
            async with Client(streamable_http_client(f"{self.url}/mcp", http_client=http)) as client:
                return (await client.call_tool(name, arguments)).structured_content

    def call(self, name: str, **arguments) -> dict:
        shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
        print(f"  > {name}({shown})")
        return asyncio.run(self._call(name, arguments))


class Friend:
    """Someone who opened the link in a browser."""

    def __init__(self, url: str, link: str, answer: dict):
        self.page, self.name = f"{url}/api/g/{link.rsplit('/', 1)[1]}", answer["name"]
        reply = httpx2.post(self.page + "/join", json=answer, timeout=60)
        self.headers = {"X-Guest-Key": reply.raise_for_status().json()["key"]}

    def see(self) -> dict:
        return httpx2.get(self.page, headers=self.headers, timeout=60).json()

    def swap(self, dish_id: str) -> None:
        httpx2.post(self.page + "/swap", headers=self.headers, json={"dish_id": dish_id}, timeout=60).raise_for_status()


def check(claim: str, true: object) -> None:
    if not true:
        sys.exit(f"  FALSE: {claim}")
    print(f"  [checked] {claim}")


def show(plan: dict) -> None:
    print(f"    {plan['restaurant']}, ₹{plan['total']}, about {plan['eta_minutes']} min")
    for person in plan["people"]:
        print(f"      {person['name']:<10} {person['dish']}, ₹{person['price']}")


def lunch(url: str, scene) -> None:
    host = Assistant(url)

    scene("1. The host starts a lunch. No restaurant yet. Everyone answers privately on the link")
    group = host.call("start_group_order", title="Friday lunch", budget_per_person=400, max_eta_minutes=60, people=[f["name"] for f in FRIENDS])
    print(f"    link: {group['link']}")
    friends = [Friend(url, group["link"], f) for f in FRIENDS]
    print("    Asha: Jain, severe peanut allergy.  Ravi: no shellfish.  Meera: vegetarian.  (Only they and the solver know.)")

    scene("2. The usual way: the host picks a well-rated place first")
    best = host.call("search_restaurants", query="lunch", sort="rating", max_eta_minutes=60)["restaurants"][:3]
    failed = 0
    for place in best:
        result = host.call("plan_group_order", restaurant_id=place["restaurant_id"])
        failed += result.get("error", {}).get("code") == "NO_PLACE_FOR_EVERYONE"
        print(f"    rated {place['rating']}: {result['error']['message'] if 'error' in result else place['name'] + ' works'}")
    check(f"{failed} of the {len(best)} best-rated places leave someone without food", failed)

    scene("3. Our way: the restaurant is chosen last, from everyone's needs")
    plan = host.call("plan_group_order", start_over=True)
    show(plan)
    print(f"    {plan['why']}")
    view = host.call("view_group_order")
    check("the host's assistant was never told who is Jain or allergic, or to what",
          not any(word in str([group, plan, view]).lower() for word in SECRETS))

    scene("4. Asha changes the dish after the host has seen the plan. The host's yes is now out of date")
    asha = friends[0]
    other = asha.see()["swaps"][0]
    asha.swap(other["dish_id"])
    print(f"    Asha picks: {other['name']}")
    refused = host.call("place_order", confirmation_id=plan["confirmation_id"])
    print(f"    {refused['error']['code']}: {'; '.join(refused['error']['changes'])}")
    check("nothing was ordered", "error" in host.call("track_order"))

    scene("5. The host approves the new version. The reply gets lost, so the assistant sends it again, twice")
    plan = host.call("plan_group_order")
    orders = [host.call("place_order", confirmation_id=plan["confirmation_id"]) for _ in range(3)]
    print(f"    {orders[0]['order_id']}: {orders[0]['restaurant']}, ₹{orders[0]['total']}")
    check("three calls made one order", len({o["order_id"] for o in orders}) == 1 and orders[2]["already_placed"])
    check("everyone's diet and allergies are erased now", all(f.see()["me"]["needs"] is None for f in friends))

    scene("6. When no place works, it says what would")
    tight = host.call("start_group_order", title="Quick lunch", budget_per_person=400, max_eta_minutes=20)
    for friend in FRIENDS:
        Friend(url, tight["link"], friend)
    error = host.call("plan_group_order")["error"]
    print(f"    {error['message']}")
    minutes = error["smallest_changes"]["minutes"]
    wider = host.call("start_group_order", title="Quick lunch", budget_per_person=400, max_eta_minutes=minutes)
    for friend in FRIENDS:
        Friend(url, wider["link"], friend)
    plan = host.call("plan_group_order")
    show(plan)
    check(f"{minutes} minutes really is enough", plan["eta_minutes"] <= minutes)

    scene("7. One person, one forgetful assistant")
    diner = Assistant(url)
    dish = next(d for r in diner.call("search_restaurants", query="kung pao")["restaurants"] for d in r["matching_dishes"] if "peanut" in d["allergens"])
    diner.call("add_to_cart", dish_id=dish["dish_id"])
    print(f"    In the cart: {dish['name']}. Then the user says: wait, I am allergic to peanuts")
    first = diner.call("preview_order", avoid_allergens=["peanut"])
    print(f"    {first['error']['message']}")
    print("    The assistant tries again and forgets to mention the allergy:")
    second = diner.call("preview_order")
    check("still refused: the server remembered", second.get("error", {}).get("code") == "BLOCKED_ALLERGEN")


def main() -> None:
    options = argparse.ArgumentParser(description="A team lunch over real HTTP and MCP")
    options.add_argument("--url", help="use a running server")
    options.add_argument("--pause", action="store_true", help="wait for Enter between scenes")
    chosen = options.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    logging.disable(logging.INFO)  # only our own story on the screen

    def scene(title: str) -> None:
        if chosen.pause:
            input("\n  (Enter) ")
        print(f"\n{title}")

    lunch((chosen.url or start_server()).rstrip("/"), scene)
    print("\nAll claims checked.")


if __name__ == "__main__":
    main()
