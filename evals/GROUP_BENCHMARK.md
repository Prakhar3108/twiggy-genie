# Choosing the restaurant last: does it help?

Run on 2026-12-23 with `python -m evals.group_benchmark`: 400 random groups per row, ₹400 each, delivery within 60 minutes, fixed random seed.

**Share of groups in which everyone gets something they can eat**

| Four colleagues plus | Best-rated place | Host's pick | Genie |
|---|---|---|---|
| Nobody in particular | 100% | 98% | **100%** |
| One Jain | 66% | 62% | **100%** |
| One person with an allergy | 97% | 93% | **100%** |
| One person with a severe allergy | 65% | 57% | **93%** |
| One Jain and one with an allergy | 66% | 63% | **100%** |
| One Jain and one with a severe allergy | 39% | 38% | **88%** |

- **Best-rated place:** the host takes the highest-rated open place nearby.
- **Host's pick:** the host takes the place with the best dish for themselves, which is what a normal search gives.
- **Genie:** the place is chosen last, from everyone's needs. The solver is exact, so where Genie fails, no open place works.

Both ways of picking first are treated generously: everyone still gets the best dish for them that exists there.
One answer took 25 ms (median; 102 ms at worst).

**Dishes labelled free of an allergen that come from a kitchen cooking with it**

| Allergen | Dishes without it | Of those, from a kitchen that uses it |
|---|---|---|
| dairy | 1987 | 1562 (79%) |
| gluten | 2119 | 1069 (50%) |
| soy | 2425 | 0 (0%) |
| peanut | 2442 | 1067 (44%) |
| tree nut | 2446 | 1096 (45%) |
| egg | 2541 | 1066 (42%) |
| shellfish | 2598 | 173 (7%) |

**What this does and does not show**

The four colleagues follow published figures:

- 39% of Indian adults call themselves vegetarian ([source](https://www.pewresearch.org/short-reads/2021/07/08/eight-in-ten-indians-limit-meat-in-their-diets-and-four-in-ten-consider-themselves-vegetarian/))
- 1.2% of adults in Karnataka, South India, had probable food allergy: symptoms after a food plus antibodies to it ([source](https://pubmed.ncbi.nlm.nih.gov/27297800/))

Which allergy someone has, what they crave and how much spice they like are drawn at random. The menus are the contest's synthetic dataset. So the numbers show that the method works and when it matters. They do not say how often real orders on Swiggy or Zomato fail.
