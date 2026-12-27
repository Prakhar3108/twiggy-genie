# Twiggy Genie

By **Prakhar Garg** ([@Prakhar3108](https://github.com/Prakhar3108)), for India AI Open Round 2, AI Engineer (Build).

**Live: https://twiggy-genie-wuk2.onrender.com** (tap a sample person, no sign-up needed). MCP server: `https://twiggy-genie-wuk2.onrender.com/mcp`.
It runs on a free plan, so the first visit after a quiet spell can take about a minute.

Order food from any AI assistant, safely. Three pieces in one small Python service:

- **Twiggy Commerce API**: restaurants, menus, carts, orders and an order simulator, seeded from the given dataset.
- **Twiggy MCP server** at `/mcp`: Streamable HTTP, one bearer token per user, typed inputs and outputs.
- **Genie**: a chat agent that orders through those same MCP tools.

The hard part of letting an AI order food is not finding a dish. It is making sure that what arrives is what the person
agreed to, that they pay once, and that it cannot hurt them. We studied where real projects got this wrong
([docs/REAL_WORLD_ISSUES.md](docs/REAL_WORLD_ISSUES.md)) and built around three promises, all kept by code and not by a prompt:

1. **You get exactly what you approved.** A confirmation id is tied to the items, prices, address and food rules that were shown. If anything differs, no order is made.
2. **One yes makes one order.** The confirmation id is also the retry key, backed by a UNIQUE column.
3. **Unsafe food is stopped at every step**: search, add to cart, preview and place order.

How it works inside: [ARCHITECTURE.md](ARCHITECTURE.md).

<img src="docs/img/order.png" width="68%" alt="Chat with an order ticket stamped Not ordered yet, the checks the server made, and a button: Yes, order for 272 rupees"> <img src="docs/img/start-phone.png" width="22%" alt="First screen on a phone, with three sample people to try">

## The main idea: group orders where the restaurant is chosen last

Usually the host picks a restaurant and then finds out who cannot eat there. Here everyone first enters their diet and allergies privately on a shared link. Then an exact
solver finds the one restaurant that can feed them all, with a dish for each person, and the host approves once. The host and the AI see names and dishes, never a guest's needs.

| Four colleagues plus | Best-rated place feeds everyone | Chosen last |
|---|---|---|
| Nobody in particular | 100% | 100% |
| One Jain | 66% | **100%** |
| One Jain and one with a severe allergy | 39% | **88%** |

*400 random groups per row on the Twiggy dataset ([method and limits](evals/GROUP_BENCHMARK.md)).* Why, how, privacy and what already existed: [docs/GROUP_ORDER.md](docs/GROUP_ORDER.md).

**See it in 15 seconds, without an OpenAI key** (after the install step below):

```bash
python demo.py        # add --pause to go scene by scene, or --url to run it against a deployed server
```

## Feature status

| | Requirement | Status |
|---|---|---|
| M1 | Sign-up, login, profile with address, diet, allergens and budget; carts and orders belong to one user | Done |
| M2 | Search filters, menus, carts, ETA, order lifecycle, closed restaurants | Done |
| M3 | MCP server at `/mcp` with the eight tools and typed schemas | Done. Tested on the live server with MCP Inspector and the official Python MCP client |
| M4 | Genie: several turns, one clarifying question, preview, waits for "yes" | Done |
| M5 | Allergen, diet, ₹2,000 and injected-text rules in code | Done |
| M6 | Evals on all 40 sample intents and 6 longer chats | Done, [results below](#evals) |
| G1 | Streaming replies with a tool-call trace | Done |
| G2 | "My usual", from past orders | Done |
| G3 | Live order tracking over SSE | Done |
| Bonus | Group orders from a shared link | Done |
| Bonus | Hinglish | Done |
| Bonus | Voice in and out, with the browser's speech support | Built, not yet tested with a real microphone |
| Bonus | Suggestions from the time or the weather | Not built |

## Run it

Needs Python 3.11 or newer.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt      # Windows: .venv\Scripts\pip
cp .env.example .env                               # add OPENAI_API_KEY for Genie
.venv/bin/uvicorn app.main:app                     # http://127.0.0.1:8000
```

This uses a local SQLite file. For PostgreSQL, set `DATABASE_URL`, or run `docker compose up`. The API and the MCP server work without an OpenAI key.

## Get a test token

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "..."}
```

Each call creates a fresh user. A signed-up user can press **Copy MCP token** in the web page instead.

### Test logins

On the first screen, tap **Nisha** (vegetarian, no peanuts), **Harsh** (Jain) or **Farah** (eats meat, no shellfish). Each tap makes a fresh account, so two visitors never share a cart and there is no shared password.
Or create your own account with any email and a password of eight or more characters; no email is sent. For the API or an MCP client, use the token call above.

## Connect an MCP client

**MCP Inspector** (version 2 needs Node 22 or newer)

```bash
npx @modelcontextprotocol/inspector --cli http://127.0.0.1:8000/mcp --transport http \
  --header "Authorization: Bearer TOKEN" --method tools/list
```

**Cursor** (`.cursor/mcp.json`)

```json
{"mcpServers": {"twiggy": {"url": "http://127.0.0.1:8000/mcp", "headers": {"Authorization": "Bearer TOKEN"}}}}
```

**Claude Code**

```bash
claude mcp add --transport http twiggy http://127.0.0.1:8000/mcp --header "Authorization: Bearer TOKEN"
```

**Claude Desktop** (`claude_desktop_config.json`, through the `mcp-remote` bridge)

```json
{"mcpServers": {"twiggy": {"command": "npx", "args": ["mcp-remote", "http://127.0.0.1:8000/mcp", "--header", "Authorization:${AUTH}"], "env": {"AUTH": "Bearer TOKEN"}}}}
```

| Tool | What it does |
|---|---|
| `search_restaurants` | Open places that deliver to you, with dishes already safe for you. Explains why something is missing |
| `get_menu` | Full menu; dishes you must not have are marked with the reason |
| `add_to_cart`, `update_cart_item`, `clear_cart`, `view_cart` | Change the cart; every reply is the whole cart as stored |
| `preview_order` | Final price and checks. Returns the `confirmation_id` (valid 10 minutes) |
| `place_order` | Needs that `confirmation_id`. Above ₹2,000 it returns a second one and places nothing until that is used |
| `track_order`, `cancel_order` | Live status; cancelling works until the kitchen starts |
| `get_usual` | "My usual", from past orders |
| `start_group_order`, `view_group_order` | A link for friends or colleagues; who has answered and who has not |
| `plan_group_order` | The one place that can feed everyone, who gets what, and a `confirmation_id` for `place_order`. Or what would have to change |

All eight tools from the brief are there with their given names. For a severe allergy, `severe_allergy` leaves out whole kitchens that cook with the allergen, not only the dishes.

## Tests

```bash
python -m pytest
```

255 tests. They start the real server and talk to it with the official MCP client. Set `TEST_DATABASE_URL` to run them on PostgreSQL; CI runs both.
Genie's tests use a scripted model that misbehaves on purpose, to show that the rules hold anyway.

## Evals

```bash
python -m evals.run_evals --trials 3      # with the server running
```

It runs all 40 sample intents and 6 multi-turn chats. The judge reads the stored cart and orders and checks them against the raw
dataset, not against the agent's words or our guardrail code. Some intents cannot be met (Hyderabad has no Chinese restaurant, Mumbai
has no desserts, Delhi and Pune have no biryani); those pass only if Genie says so. Transcripts are saved in `evals/runs/`.

**Results** with `gpt-6-luna` on 23 December 2026, every case three times. Report: [evals/RESULTS.md](evals/RESULTS.md). Every word of it: [evals/final_run.json](evals/final_run.json).

| Measure | Result |
|---|---|
| Task success | 136 of 138 conversations (99%) |
| Cases that passed all three times | 44 of 46 |
| Constraint violations (allergen, diet, limit, address, double order) | 0 |
| Average tool calls per conversation | 4.1 |
| Time per reply, median / 95th percentile | 4.3 s / 7.4 s |
| Cost per conversation | $0.0005 in this run, $0.0012 in our first run, when less was cached |

**On the live site**, 27 December 2026, every case once: 45 of 46, no constraint violations, 5.1 s median and 9.6 s 95th percentile per reply, $0.0013 per conversation. The miss is the Mumbai dessert below. A run earlier that day, before the last change to Genie's instructions, passed all 46.

The cost is counted from OpenAI's token usage and list prices, without their small extra charge for writing to the cache.

**The two failures.** A dessert under ₹150 in Mumbai, where no restaurant sells desserts: Genie said so honestly, but kept offering instead of choosing something else. And once in three
runs it named two dairy-free biryanis instead of adding one.

**What the evals changed.** Our first full run scored 46 of 46. We read the transcripts anyway, and the judge had been too soft: Genie answered plain English messages in Hinglish, and one in Telugu, because
it guessed the language from the city. "10 paneer biryanis for the office" started a group order nobody had asked for. With stricter rules in the judge, the same transcripts scored 33 of 46. Then we fixed Genie: the
language is now read from the message in code, and after "swap this" code checks that the cart did not grow. The numbers above use the stricter judge. We fixed Genie using these same cases, so expect somewhat less on requests it has never seen.

## Deploy

`render.yaml` describes the service and its PostgreSQL. On Render choose New → Blueprint, pick this repo and enter `OPENAI_API_KEY`. Any host that runs a Dockerfile works too.

## AI usage log

This project was built with heavy use of AI.

| Where | What the AI did | How it was checked |
|---|---|---|
| Research | An AI coding assistant read public projects and their reported issues | Sources are linked in [docs/REAL_WORLD_ISSUES.md](docs/REAL_WORLD_ISSUES.md) |
| Code and tests | The assistant wrote the code and the tests | 255 tests on SQLite and PostgreSQL; a separate examiner script that uses only HTTP and MCP |
| Bugs in AI-written code | An allergy was forgotten after a refused preview; a guest's blank diet broke the whole group's plan; the first eval judge was too soft | Each was found by testing, then fixed |
| Documentation | Drafted by the assistant | Numbers come from the saved runs in `evals/` |
| Inside the app | Genie uses OpenAI `gpt-6-luna` to understand messages and choose tools | It cannot place an order; code does that after a "yes" |

Prakhar Garg set the direction: study how real projects failed, solve a real problem and not only build a screen, and keep the model cheap.

## Known limits

- An MCP server cannot see the person. In Genie, code reads the "yes" itself. In other assistants we rely on the client to ask; we can only guarantee what the yes was for and that it counts once.
- Sign-in for MCP is a bearer token, as the brief asks. Assistants that only accept OAuth, such as ChatGPT and claude.ai on the web, cannot connect yet.
- The second question is per order: two orders of ₹1,500 each do not trigger it.
- Allergens are as declared by restaurants. Previews warn when a kitchen also cooks with your allergen, and when we have no data for an allergy.
- Group orders: one dish per person, one restaurant, up to 20 people. More in [docs/GROUP_ORDER.md](docs/GROUP_ORDER.md).
- Orders and payment are simulated. Rate limits are kept in memory, so they are per server.
