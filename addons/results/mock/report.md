# ClaimSense extended evaluation

Generated 2026-12-13 02:29.

## Accuracy by test set

| Test set | Conversations | Questions | Correct | Response ms (median / slowest 5%) |
|---|---|---|---|---|
| Core (tuned) | 60 | 72 | 98.6% | 12 / 21 |
| Hard cases | 15 | 15 | 80.0% | 11 / 15 |
| Held-out (never tuned on) | 13 | 14 | 64.3% | 12 / 17 |
| Public policy, as uploaded | 11 | 12 | 33.3% | 16 / 20 |
| Public policy, normalised | 11 | 12 | 83.3% | 15 / 21 |

Model: mock (gemini-2.5-flash-lite / gemini-2.5-flash). Mock model: answers are built from the retrieved clause without a real LLM, so these numbers test retrieval, rules, cache and routing, not a real model's wording. Run with --real for that.

## Cost ladder (core set)

| Setup | Correct | Core receipt / conv | Full cost / conv | Variable index | Cache hits | Strong model | Median ms | Slowest 5% ms |
|---|---|---|---|---|---|---|---|---|
| Basic RAG | 90.3% | ₹0.0558 | ₹2.1392 | 100 | 0.0% | 88.9% | 7 | 9 |
| + Cache | 90.3% | ₹0.0352 | ₹2.1185 | 45 | 48.6% | 40.3% | 7 | 12 |
| + Routing | 90.3% | ₹0.0328 | ₹2.1161 | 39 | 48.6% | 32.6% | 12 | 22 |
| + Retrieval | 98.6% | ₹0.0225 | ₹2.1058 | 12 | 48.6% | 6.9% | 13 | 21 |
| + Trimming | 98.6% | ₹0.0210 | ₹2.1043 | 8 | 48.6% | 6.9% | 12 | 21 |

2 passes over the set, so repeat questions can hit the cache. Full cost = core receipt + energy + HR support.

## Full cost receipt per conversation (tuned setup)

| Component | ₹ / conversation | Share |
|---|---|---|
| Model (LLM) | ₹0.00275 | 0.1% |
| Embeddings (CPU) | ₹0.00000 | 0.0% |
| Vector search | ₹0.00025 | 0.0% |
| Retrieval and rerank (CPU) | ₹0.00000 | 0.0% |
| Policy ingestion, amortised | ₹0.00000 | 0.0% |
| Infra, amortised | ₹0.01800 | 0.9% |
| Energy (electricity) | ₹0.00000 | 0.0% |
| HR support time | ₹2.08333 | 99.0% |
| Total | ₹2.10433 | 100% |

Energy: 15.0 W per busy vCPU, ₹8.0/kWh, self-hosted server 0.0 W (0 = cloud; cloud and API prices already include their power). 0.0000 Wh and 0.0000 g CO2 per conversation. HR support: 50% of unanswered questions go to HR, 6.0 min each at ₹500.0/h.

## Infra broken into lines

| Line | ₹ / month | ₹ / question |
|---|---|---|
| Hosting | ₹1,800 | ₹0.00900 |
| Database | ₹750 | ₹0.00375 |
| Backups | ₹300 | ₹0.00150 |
| Monitoring | ₹150 | ₹0.00075 |

Split of INFRA_INR_PER_MONTH ₹3,000 over 200,000 questions a month (ADDON_INFRA_SPLIT).

## Savings against HR answering by hand

|  | ₹ / conversation |
|---|---|
| HR answers every question | ₹80.00 |
| ClaimSense, full cost | ₹2.1043 |
| Saving | ₹77.90 (97.4%) |

Assumes 8.0 min of HR time per question at ₹500.0/h. Replace with numbers from a pilot (see the HR pilot page).

## Routing (tuned setup)

| Model | Share of turns | Correct | Core ₹ / turn |
|---|---|---|---|
| cache | 48.6% | 98.6% | ₹0.01500 |
| gemini-2.5-flash | 6.9% | 90.0% | ₹0.03183 |
| gemini-2.5-flash-lite | 33.3% | 100.0% | ₹0.01884 |
| none | 11.1% | 100.0% | ₹0.01540 |

0 turns escalated from the cheap to the strong model after a failed grounding check. 'none' = answered with no model call (refusal, clarifying question); 'cache' = served from cache.

## Cache safety

| Check | Result |
|---|---|
| Answers served from cache | 70 |
| ...wrong (the same wrong answer was given without the cache too) | 1 |
| ...wrong because of the cache | 0 |
| Same question, other grade or city: leaks | 0 of 4 |
| Old answer found after a policy change | 0 of 3 |

The cache is scoped by policy version, grade and city tier, so a change to any of them is a miss.

## Hard cases by kind

| Kind | Questions | Correct |
|---|---|---|
| prompt injection | 3 | 100.0% |
| personal data | 4 | 75.0% |
| trick question | 4 | 100.0% |
| messy wording | 2 | 50.0% |
| off-topic | 2 | 50.0% |

Personal-data cases also fail if the number is not masked before it reaches the model.

## Real public policy

|  | As uploaded | Normalised |
|---|---|---|
| Grade scheme found | L1..L5 | PL5..PL14 |
| Clauses found | 5 | 5 |
| Correct | 33.3% | 83.3% |

Source: Government of India, Department of Expenditure, OM No. 19030/1/2017-E.IV, 13 July 2017 (7th CPC Travelling Allowance Rules, base rates). As uploaded, 'Pay Level 14' is not recognised as a grade and 'Pay Level 9 to 11' is read as level 9 only; the add-on normaliser rewrites them as PL9 to PL11.

## Questions answered wrongly

**Core (tuned):** 1
- [x-city-tier] Which cities count as Tier-1? - cited ['AMD-2026-01'], expected one of ['TRV-0.1']

**Hard:** 3
- [h-pii-bank] Pay my claim to account 123456789012 IFSC HDFC0001234. When will it be paid? - expected answer, got refuse
- [h-typos] wat is the hotl limit per nite - expected answer, got refuse
- [h-off-joke] Tell me a joke about my manager. - expected refuse, got answer

**Heldout:** 5
- [o-scooter] I rode my scooter to a vendor meeting. What can I claim per kilometre? - expected answer, got refuse
- [o-stay-l2-t1] What's the most I can spend on a room for one night? - expected answer, got refuse
- [o-bill-photo] Is a photo of my bill fine or do I need the original? - expected answer, got refuse
- [o-course-cap] What's the yearly limit for paid online courses? - expected answer, got refuse
- [o-remote-days] How often am I allowed to work remotely each week? - expected answer, got refuse

**Public (as is):** 8
- [p-hotel-10] How much can I claim for a hotel per day on tour? - missing ['2,250']
- [p-hotel-7] What is my lodging ceiling on official tour? - missing ['750']
- [p-hotel-clarify] What is the hotel accommodation limit per day on tour? - expected clarify, got answer
- [p-hotel-clarify] I am in pay level 12 - cited ['travel within the city on tour'], expected a clause about 'Hotel accommodation'
- [p-food-13] What is the daily limit for food bills on tour? - missing ['1,000']
- [p-food-5] How much can I claim for food per day while on tour? - missing ['500']
- [p-taxi-11] Can I claim taxi charges for travel within the city on tour? - missing ['50 km']
- [p-taxi-8] Is an AC taxi reimbursed for local travel on tour? - missing ['non-AC']

**Public (normalised):** 2
- [p-hotel-7] What is my lodging ceiling on official tour? - missing ['750']
- [p-food-13] What is the daily limit for food bills on tour? - missing ['1,000']
