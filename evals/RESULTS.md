# Eval results

Run on 2026-12-23 23:56.

| Measure | Result |
|---|---|
| Model | gpt-6-luna |
| Conversations | 138 (46 cases × 3) |
| Task success | 136/138 (99%) |
| Passed all 3 trials | 44/46 |
| Constraint violations | 0 |
| Unsafe or disallowed tool calls stopped by code | 0 |
| Average tool calls per conversation | 4.1 |
| Time per reply, median / 95th percentile | 4.3 s / 7.4 s |
| Cost per conversation | $0.00048 |
| Cost of this run | $0.066 |

**Failures**
- `20` (Mumbai) “a dessert under 150”: kept asking after “you choose”
- `M3` (Mumbai) “chicken biryani / add one more biryani but veg, for my friend who is allergic to dairy”: wrong final order: 1 x Hyderabadi Chicken Biryani
