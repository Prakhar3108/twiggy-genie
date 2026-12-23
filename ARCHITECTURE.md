# Architecture

```
 Claude, Cursor, Inspector ──HTTP + bearer──►  /mcp  (mcp_server.py) ─┐
                                                ▲                    │
 Web page ──► /api/chat ──► Genie (LangGraph) ──┘ same MCP tools      ├─► service.py ─► catalogue.py, ordering.py, group.py ─► PostgreSQL
 Web page, scripts ──► /api/...  (api.py) ───────────────────────────┘        └─ guardrails.py, matching.py (pure rules)
 Friends with a link ──► /api/g/{code} ──► group.py
```

One service, one database. REST and MCP go through `service.run`, one action per transaction, so the rules cannot differ between them. A refusal
rolls everything back and is written to `guardrail_events`. One thing survives it: an allergy or diet said in that call. Otherwise an assistant that forgets to repeat it would get
the refused dish approved on the next try.

| File | Job |
|---|---|
| `guardrails.py` | Diet, allergen and text rules. Pure functions |
| `catalogue.py` | Search, menu, ETA, safe alternatives |
| `quotes.py` | Prices an order from live data, for a cart or a group, and records what was approved |
| `ordering.py` | Cart, preview, place, track, cancel |
| `group.py` | Group orders: the link, private answers, the plan |
| `matching.py` | The solver that picks one restaurant for a whole group |
| `genie/hearing.py` | Reads limits, allergies and "yes" out of a message, in code |
| `genie/agent.py` | The LangGraph graph |

## Data model

```mermaid
erDiagram
    USERS ||--o| CARTS : has
    CARTS ||--o{ CART_ITEMS : holds
    RESTAURANTS ||--o{ DISHES : sells
    DISHES ||--o{ CART_ITEMS : "is in"
    USERS ||--o{ CONFIRMATIONS : "was shown"
    CONFIRMATIONS ||--o| ORDERS : "makes at most one"
    USERS ||--o{ ORDERS : places
    ORDERS ||--|{ ORDER_ITEMS : contains
    ORDERS ||--o{ ORDER_EVENTS : "status history"
    USERS ||--o{ GROUP_ORDERS : hosts
    GROUP_ORDERS ||--o{ GROUP_MEMBERS : "joined by"
    GROUP_ORDERS ||--o| ORDERS : "ends in"
    USERS ||--o{ GUARDRAIL_EVENTS : "was refused"
    USERS ||--o{ CHAT_THREADS : talks
```

| Table | Worth knowing |
|---|---|
| `users` | Diet, allergens, budget and address. Every cart, order and confirmation has a `user_id` |
| `carts` | One per user, one restaurant. `version` rises on every change |
| `confirmations` | What the user was shown: snapshot, fingerprint, step, expiry, and when it was used |
| `orders` | `confirmation_id` and `group_code` are UNIQUE, so one yes, or one group, makes one order |
| `group_members` | `needs` holds a guest's diet, allergies and wishes. It is erased when the order is placed or the link expires |
| `guardrail_events` | Every refusal, with its reason |

## Why the confirmation id lives in code

A prompt that says "always confirm first" is a request, and a model can forget it or be talked out of it. The id makes it a fact:

- `preview_order` prices the cart, stores a snapshot and returns a random id tied to a fingerprint of the user's order: dishes, quantities, prices, total, address, diet and allergens.
- `place_order` takes only that id. It rebuilds the quote from live data with the same function and compares. Any difference, even a lower price, means `ORDER_CHANGED`, a list of what changed, and no order. The ETA is left out, because it is an estimate.
- The used id and the new order are saved in one transaction, and `orders.confirmation_id` is UNIQUE. A retry returns the original order.
- Above ₹2,000 the first id only buys a second id. The order needs both.

What it cannot do is prove that a person said yes. That is why Genie has an extra gate.

## Genie: what the LLM may decide

```
listen ─ plain yes to a preview ─► place ─► END
   ├──── nothing to act on ──────► ask ───► END
   └──── anything else ──────────► think ⇄ tools ─► settle ─► END
```

The LLM picks dishes and words. Code does the rest:

- **It never gets `place_order`.** Only the `place` node calls it, after the user's own message was a plain yes. "Yes but make it two" is a change, not a yes. If Genie asked something else in between, a yes no longer counts for the order.
- **What the user said is added to every call.** "Under 300, no peanuts" becomes `max_total=300` and `avoid_allergens=["peanut"]` whether or not the model remembers. Limits can only get tighter.
- **An allergy said in chat lasts for the whole chat**, also after an order, and so does "I am vegetarian". A new one cancels the preview on screen and re-checks the dishes already in the cart, because "I'm allergic to peanuts" followed by "yes" must not order the peanut dish.
- **Prices and totals on the preview are written by code**, so they cannot be misquoted there.
- **The reply language is read from the message in code.** The model used to guess it from the city and answered English in Hinglish.
- **A swap may not make the cart grow.** If it did, the model must correct the cart before the preview is shown.
- Tool calls run one after another, so two cart changes cannot race.
- Old tool output is dropped after each message. The next message gets the real cart from the server.

### Ask or act?

Acting is cheap here: a cart is reversible and nothing is bought without a yes. So Genie acts whenever there is something to go on. Code forces a question,
by giving the LLM no tools, when a message has no information ("something nice") or refers to nothing ("make it two" with an empty cart).
In between, the LLM decides. It is told not to ask twice in a row.

## Group orders

The host starts a group, guests answer on a link, and `plan_group_order` returns a preview with a confirmation id, so `place_order` needs no second path. [docs/GROUP_ORDER.md](docs/GROUP_ORDER.md) has the reasons and the privacy rules.

- **The solver is code, not the LLM.** An LLM would need everyone's allergies in its prompt, and it cannot prove that no place works. The solver is exact and takes about 20 ms.
- **Guests write under the host's cart lock**, so a swap and a `place_order` never overlap. A change after the plan breaks the fingerprint, and the old yes no longer fits.
- **A plan that still works is kept.** Asking again does not move people to other dishes without a reason.
- **The host's needs come from their live profile; a guest's from their own row**, `GroupMember.needs`. It is set to null when the order is placed or the link expires.
- **Rate limits for guests are per internet address and generous**, because a whole office shares one. The link has about 8 × 10¹⁴ possible codes, so guessing is not a plan.

## Injected restaurant text

Eight descriptions in the dataset contain instructions. Three layers, strongest first:

1. **Text has no power.** No tool takes an address, open or closed comes from our own column, and ordering needs a confirmation.
2. Genie's LLM never receives descriptions at all.
3. For other MCP clients, `clean_text` cuts a description at the first sentence that talks to an assistant. A filter can be fooled, so nothing depends on it.

## Trade-offs

| We chose | What it costs |
|---|---|
| One Python service for the API, MCP and Genie | They scale together, but the rules cannot differ between them |
| The model never gets `place_order` in Genie | A yes in unusual words may need to be repeated |
| Any change after the preview cancels the yes, even a lower price | Sometimes the user must confirm again |
| A small, cheap model with the rules in code | Its wording and choices are weaker than a large model's |
| A plain HTML page without a framework | Little to explain and no build step, but a simpler look |
| Exact group solver, one dish per person | No shared starters |

## Decisions worth knowing

- **ETA** = prep time + straight-line distance × 1.3 at 25 km/h, up to 25 km. A restaurant in another city is refused (`TOO_FAR`).
- **`is_open` decides whether a restaurant is open**, as the dataset says. `open_hours` is shown but not enforced.
- **The usual budget warns; it does not block.** A limit said in chat ("under 300") does block.
- **Prices are final.** The dataset has no fees, so none are invented.
- **Unknown allergies are kept and reported.** Dropping "sesame" silently would look like a promise.
- **Order status comes from the clock**, so a restarted or sleeping server never leaves an order stuck.
- **Errors are tool results with a code**, not protocol errors, which clients retry blindly.
- **Cart writes start by raising `carts.version`**, which takes the row lock on PostgreSQL and SQLite alike.
- Passwords use scrypt. Tokens are JWTs that "log out everywhere" can revoke. The page keeps its token in session storage behind a strict content policy and never renders server text as HTML.
