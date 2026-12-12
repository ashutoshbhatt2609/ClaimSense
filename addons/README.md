# ClaimSense add-ons

Everything here is separate from the core app. Nothing in `claimsense/`, `web/`, `eval/`, `tests/` or the original pitch deck is changed. Delete this folder and ClaimSense is exactly as it was.

| What | Command | Output |
|---|---|---|
| Extended evaluation (offline) | `python -m addons.eval_plus` | `addons/results/mock/` |
| Extended evaluation with the real model | `python -m addons.eval_plus --real` | `addons/results/gemini/` |
| Load test on a throwaway server | `python -m addons.loadtest_plus` | `addons/results/<mode>/loadtest.*` |
| Load test with the real model | `python -m addons.loadtest_plus --real --steps 25,50,100` | same |
| Updated pitch deck (new copy) | `python -m addons.build_pitch` | `../claimsense-pitch/index-v2.html` |
| App with the HR pilot page | `python -m uvicorn addons.app:app --port 8000` | `http://localhost:8000/addons/pilot` |
| SIE search (embeddings + reranking) | set `SIE_URL` (and `SIE_API_KEY`) in `.env`; see `addons/sie.py` | used by `addons.app` and `eval_plus --sie` |
| Built-in search vs SIE | `python -m addons.sie_compare` | `addons/results/sie-compare.md` |
| Stand-in SIE server (tests the wiring only) | `python -m addons.fake_sie --port 8080` | |
| SIE on a free Hugging Face Space | upload `addons/deploy/sie-space/` | see its README |
| Free Render deploy with add-ons | `addons/deploy/Dockerfile`, `addons/deploy/render-free.yaml` | see docs/DEPLOY.md |
| Pitch deck folder for static hosting | `python -m addons.deploy.build_pitch_site` | `../claimsense-pitch/site/` |
| Add-on tests | `python -m pytest addons/tests` | |

`--real` needs `GEMINI_API_KEY=...` in `.env`. It makes paid model calls (a few rupees for the eval; the load test makes many more).

## What each part answers

**Test sets** (`addons/data/`)
- `golden_extra.jsonl`: 16 more conversations. With `eval/golden.jsonl` the core set is 60 conversations and 72 questions, with more follow-ups, refusals and clarifying questions.
- `golden_hard.jsonl`: prompt injection, personal data (PAN, phone, bank details), trick questions, typos, Hinglish, off-topic.
- `golden_heldout.jsonl`: the same policies asked in new words. The system was never tuned on these, so the score shows how it does on wording it has not seen.
- `public_policy/`: a published Government of India travel-allowance policy (DoE OM 19030/1/2017-E.IV, 13 July 2017, base rates), written as plain prose with no ClaimSense tags, plus 11 questions.

**Extended evaluation** (`eval_plus.py`, `report.py`)
- Accuracy for every set, response time (median and slowest 5%).
- Full cost per conversation: the core receipt plus electricity and HR support time, with the infra share split into hosting, database, backups and monitoring.
- Saving against HR answering every question by hand.
- Cache safety: wrong answers served from cache, leaks across grade or city, stale answers after a policy change.
- Routing: cheap vs strong model share, accuracy per model, escalations.
- Exports: `report.md`, `report.html` (open it and print to PDF), `results.json`, `summary.csv`, `turns.csv`.

**Full cost** (`costs_plus.py`). Assumptions are environment variables, printed next to every number:

| Setting | Default | Meaning |
|---|---|---|
| `ADDON_CPU_WATTS` | 15 | power of one busy processor core |
| `ADDON_SERVER_WATTS` | 0 | always-on self-hosted server; 0 on cloud, where power is in the price |
| `ADDON_TARIFF_INR_PER_KWH` | 8 | electricity price |
| `ADDON_HR_INR_PER_HOUR` | 500 | cost of an hour of HR time |
| `ADDON_ESCALATION_RATE` | 0.5 | share of unanswered questions that go on to HR |
| `ADDON_MINUTES_PER_ESCALATION` | 6 | HR minutes per escalated question (eval estimate) |
| `ADDON_MINUTES_PER_HR_REPLY` | 4 | HR minutes per HR desk reply (pilot page, measured replies) |
| `ADDON_MINUTES_PER_MANUAL_ANSWER` | 8 | HR minutes to answer one question by hand (the baseline) |
| `ADDON_INFRA_SPLIT` | `hosting:0.6,database:0.25,backups:0.1,monitoring:0.05` | split of `INFRA_INR_PER_MONTH` |

**Pilot page** (`pilot.py`, `web/`, `app.py`). Run the app through `addons.app:app` and sign in as HR. `/addons/pilot` shows, for the last 7, 30 or 90 days:
- share of questions answered without HR, refused, fell back;
- questions sent to HR from the assistant, HR replies, median time to reply, threads open and resolved;
- thumbs up and down;
- announcement read and acknowledgement rates;
- full cost, including HR time measured from HR desk replies, and HR hours and money saved.

It can export CSV or print to PDF. It only reads data the core app already stores.

## Findings so far (offline model)

- The core set scores far higher than the held-out set. Most held-out misses are synonyms the search does not connect ("room" for hotel, "scooter" for two-wheeler, "work remotely" for work from home). Fixing the search for these is the next quality job.
- As uploaded, the government policy is read badly: "Pay Level 14" has no letter prefix, so no grade scheme is found, and "Pay Level 9 to 11" is read as level 9 only. The add-on normaliser works around it. The proper fix belongs in `claimsense/kb/params.py`.
- HR time is the largest part of the full cost per conversation, far more than the model. Deflecting more questions matters more than making the model cheaper.
