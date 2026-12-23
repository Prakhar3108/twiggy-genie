# Group orders: choose the restaurant last

## The problem

Someone orders lunch for the team. They pick a restaurant, share a link, and then find out that the Jain colleague can eat nothing there, or that the
person with a peanut allergy has to explain a medical condition in the office chat. The restaurant was chosen before anyone knew what it had to serve.

This is common in India: [39% of adults call themselves vegetarian](https://www.pewresearch.org/short-reads/2021/07/08/eight-in-ten-indians-limit-meat-in-their-diets-and-four-in-ten-consider-themselves-vegetarian/),
and Jain food rules out many vegetarian dishes too. An office catering company calls picking the restaurant first
[the usual mistake](https://www.waiter.com/blog/special-diets/how-to-handle-dietary-restrictions-for-office-catering). (They sell catering, so weigh that accordingly.)

Ordering tools for AI agents have the same shape. In DoorDash's command-line tool the host must
[choose a store and add an item before a group link exists](https://github.com/doordash-oss/doordash-cli/issues/68). That issue was open, without a reply from the maintainers, when we read it in December 2026.

## What we built

1. The host starts a group in chat, over MCP or on the page, and shares the link. There is no restaurant yet.
2. Everyone opens the link and privately enters diet, allergies and wishes. No account needed.
3. Code finds the one open restaurant that can feed all of them within budget and time, and a dish for each person.
4. Each person sees their own dish on their own page and can confirm or swap it. The host sees names and dishes, and approves once.
5. One order is placed. Everyone's diet and allergy answers are erased.

If no place works, it says the smallest change that would: "It would work with waiting up to 25 minutes instead of 20, or ₹409 per person instead of ₹400."
It never suggests that someone gives up a diet or an allergy, and it does not say whose need is in the way.

## See it

```bash
python demo.py --pause
```

Seven scenes over real HTTP and MCP, without an OpenAI key. The demo checks each claim it prints and stops if one is false. It also runs as a test.

## Does it help?

400 random groups per row on the Twiggy dataset, ₹400 each, within 60 minutes. Share of groups in which **everyone** gets something they can eat:

| Four colleagues plus | Best-rated place | Host's own favourite | Chosen last |
|---|---|---|---|
| Nobody in particular | 100% | 98% | 100% |
| One Jain | 66% | 62% | **100%** |
| One person with a severe allergy | 65% | 57% | **93%** |
| One Jain and one with a severe allergy | 39% | 38% | **88%** |

When nobody has a strict need it makes no difference, and the first row says so. The menus are synthetic, so this shows that the method works and when it matters, not how often
real orders fail. Full table and method: [evals/GROUP_BENCHMARK.md](../evals/GROUP_BENCHMARK.md).

## How the place is chosen

`app/matching.py`: plain functions, no LLM and no database. The order of importance is fixed:

1. **Safety.** Dishes that are wrong for a person are removed before anything is compared. For a severe allergy the whole kitchen is removed if it cooks with the allergen; in this dataset 44% of the peanut-free dishes come from such a kitchen.
2. **The least happy person** should be as happy as possible, so nobody is left with the plain rice while the others get what they wanted. (Max-min fairness.)
3. **Then the group's total liking, then the lower price.**

With a shared budget this is a multiple-choice knapsack. It is solved exactly, by dropping combinations that cost more without being liked more. So "no place works" is a fact and not a failed
search. The median is about 20 ms. An LLM is the wrong tool for this step: it would have to be told everybody's allergies, and it cannot prove that nothing was missed.

## Privacy

- The host, the AI model, and our refusal log never receive a guest's diet, allergy or wishes. `test_host_ai_and_logs_never_see_anyones_needs` checks all three.
- Refusals about the group name no needs. With only one guest the reason is left out completely, because "someone" would be that guest.
- The link lets anyone answer, but changing an answer takes a key that stays in that person's browser. The server stores only its hash.
- Answers are erased when the order is placed or the link expires after six hours.

## What the host sees

<img src="img/friends.png" width="80%" alt="The host sees three friends who have answered, one restaurant that works for all three, and who gets which dish. No diet or allergy is shown.">

## Approval works as for a single cart

The confirmation id covers who gets what. If anyone joins, leaves or swaps after the host has seen the plan, the old yes no longer fits: nothing is ordered, and the host is told what changed. One group can
order only once, enforced by a UNIQUE column. Above ₹2,000 the host is asked twice.

## What is new here, and what is not

The parts exist. A [2026 paper](https://www.mdpi.com/2078-2489/17/11/1150) simulates choosing restaurants for groups with fairness. [pile-in](https://github.com/getyak/pile-in/pull/112) collects private budgets and diets to pick
a place to meet. [Forkable](https://forkable.com/office-lunch) arranges office lunches from saved preferences. Before building, we did not find one product or project that does the whole chain: private needs, an exact choice of one kitchen, one
delivery order with one approval that breaks if anything changes, and an explanation when nothing works.

We searched again on 24 December 2026, after building this. Other entries for the same brief had reached similar ideas on their own, and at least one also collects needs first and lets a solver choose the restaurant for the
least happy person. So the idea is not ours alone. What we add is the measurement of [how much choosing last helps](../evals/GROUP_BENCHMARK.md), and that guests' needs are erased afterwards.

## Limits

- A dish can still give something away. If Asha gets a Jain dish every Friday, people may guess. A host who tries one restaurant after another also learns something.
- Allergens are as declared by restaurants, plus a check of dish names. Each person is told to call the restaurant if their allergy is serious.
- One dish per person, one restaurant per order. Nobody pays their share here; the page only shows it.
- The largest group is 20.
