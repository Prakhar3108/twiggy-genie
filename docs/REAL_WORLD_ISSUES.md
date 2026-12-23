# What went wrong in real projects, and what we built because of it

We studied three projects closely: **Swiggy's MCP server** (the same product, with real users), **GlycoCart** (an open-source agent that orders through
Swiggy for people with glucose limits) and the **Agentic Commerce Protocol** (checkout for AI agents, from OpenAI and Stripe). We took lessons, not code. Status as of 23 December 2026.

## The four we solve

### 1. You approve one thing and get another

- **Issue.** [Swiggy #151](https://github.com/Swiggy/swiggy-mcp-server-manifest/issues/151): the cart said ₹175 and the payment asked for ₹244. [Swiggy #141](https://github.com/Swiggy/swiggy-mcp-server-manifest/issues/141): items added by an agent vanished when the phone app opened. [ACP #325](https://github.com/agentic-commerce-protocol/agentic-commerce-protocol/issues/325): checkout charges the session as it is when the call arrives, not as the buyer approved it.
- **How they dealt with it.** Swiggy promised matching totals and a flag; #151 is still open. ACP has an open proposal: recompute the approved state and refuse if it differs.
- **Our task.** Tie the confirmation to items, prices, address and food rules. Refuse on any difference and say what changed.
- **Proof.** `test_price_change_after_approval_stops_the_order` (higher and lower), `test_cart_edited_elsewhere...`, `test_address_change...`, `test_restaurant_closing...`

### 2. A retry can order twice, and there is no way back

- **Issue.** [Swiggy #156](https://github.com/Swiggy/swiggy-mcp-server-manifest/issues/156): no protection against a repeated order call, while the error page advised up to five retries after a timeout. [Swiggy #65](https://github.com/Swiggy/swiggy-mcp-server-manifest/issues/65): orders cannot be cancelled over MCP. [AP2 #346](https://github.com/google-agentic-commerce/AP2/issues/346): in sample code, one consent could pay for two checkouts.
- **How they dealt with it.** Swiggy corrected its docs and tells builders to turn retries off. ACP's spec returns the original result for a repeated key.
- **Our task.** Make the confirmation id the retry key, enforce it in the database, and make cancelling work.
- **Proof.** `test_retry_returns_the_same_order`, `test_parallel_calls_make_one_order`, `test_cancel_before_cooking_but_not_after`

### 3. Allergy and diet answers are saved, then ignored

- **Issue.** GlycoCart [PR 2](https://github.com/DeepanIsCool/glycocart-swiggy-mcp/pull/2): a vegetarian was shown non-veg dishes with an Add button. [Swiggy #70](https://github.com/Swiggy/swiggy-mcp-server-manifest/issues/70): no way to pass on an allergy.
- **How they dealt with it.** GlycoCart filtered search results. Its cart tool still has no diet check.
- **Our task.** One rule function, called at search, add, preview and place. Add "no peanuts" from chat to every later call. Say so when an allergy cannot be checked.
- **Proof.** `test_allergy_is_remembered_even_when_that_call_was_refused`, `test_allergen_never_enters_the_cart`, `test_diet_is_never_broken`, `test_new_allergy_after_approval_stops_the_order`, `test_allergen_we_cannot_check_is_said_out_loud`

### 4. A group picks the restaurant before knowing who can eat there

- **Issue.** [DoorDash CLI #68](https://github.com/doordash-oss/doordash-cli/issues/68): an agent cannot start a group order until the host has chosen a store and added an item. By then it is too late to ask who can eat there. Allergies then get discussed in the group chat.
- **How they dealt with it.** The issue was open, without a reply from the maintainers, when we read it.
- **Our task.** Turn it around: private answers first, then the one restaurant that can feed everyone, then one approval. If nothing works, say what would. Details in [GROUP_ORDER.md](GROUP_ORDER.md).
- **Proof.** `python demo.py`, `tests/test_group.py`, and [the benchmark](../evals/GROUP_BENCHMARK.md): with one Jain and one severely allergic colleague, the best-rated place feeds everyone in 39% of groups, and choosing last in 88%.

## Problems we found in our own build

Testing it like a real lunch showed mistakes that unit tests had missed:

| What went wrong | Now |
|---|---|
| "I'm allergic to peanuts" was refused correctly, then forgotten. The same call without the allergy went through | What was said survives the refusal |
| Someone said "yes" right after naming an allergy, and the peanut dish was ordered | A new allergy cancels the preview on screen and checks the cart again |
| An office of nine shares one internet address, and its open pages used up the rate limit | Limits sized for 20 people behind one address |
| Our evals scored 46 of 46 while Genie answered English messages in Hinglish | We read the transcripts, made the judge stricter (33 of 46), then fixed the cause |
| The solver sent a team lunch to a dessert shop: safe for everyone, well rated, not lunch | Dessert shops are left out unless everyone asks for dessert |

## Smaller lessons we also used

| Issue | What we do |
|---|---|
| Adding from a second restaurant silently emptied the cart (GlycoCart `3a64c09`, Swiggy #169) | Refuse, show the current cart, and require `replace_cart` |
| Adding one dish dropped another (GlycoCart `2a42ab9`) | One locked transaction per change; the reply is the stored cart |
| A search returned 148 restaurants, most of them closed (Swiggy #25) | Open places only, five per page |
| Clients had to parse ids out of sentences (Swiggy #102) | Everything is in `structuredContent` with a schema |
| Agents told users an order failed when it had gone through (ACP #344) | Retry with the same id; `track_order` settles any doubt |

## Not solved here

Real payments, coupons, item notes to the kitchen ("no onion"), and editing the same cart from another Twiggy app.
