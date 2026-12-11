# Compliance Planner: write-up

Sourav Yadav, AI Engineer Intern assignment, December 2026. Code: github.com/sourav-ydv/compliance-planner. This is an engineering exercise, not legal advice.

## 1. Pipeline steps and why

A request runs five steps. Three call a model, two are plain code.

1. **Analyse (model).** Reads the scenario, today's date and a 690-token outline of the 16 documents (title, date, status and a few phrases copied word for word from each one; a test checks every phrase is really in its document). Returns up to 6 topics with 1 or 2 search queries each. I added it because one search on the scenario text could not cover a broad scenario: my first baseline found only 0.36 of the key points.
2. **Retrieve (code).** One BM25 search per topic, 5 excerpts each, and no excerpt is given to two topics.
3. **Draft (model, once per topic).** Writes plan steps, not-allowed items and open questions as JSON, each with document, page and a short quote. The prompt has the date, each document's status, and a rule: if two documents disagree and neither is clearly newer, put it in open questions and name both. Topic answers are merged and repeats dropped.
4. **Verify (code).** `check_quote` looks for every quote on its cited page. A quote on the wrong page gets the right page, a quote that is not in the documents is dropped and counted. This gives a hallucination rate that does not depend on a model.
5. **Check (model).** Sees only claims and their verified quotes and removes quotes that do not support their claim. A claim left with no quote is marked unsupported, never given an invented one.

Search and quote checking are code because code is exact and free. The model steps are separate so the optimizer can pick a different model for each one. Every call goes through a per-model limiter, retries, a fallback model and a budget ledger. 745 tests run with no key against a fake model server that speaks both API formats.

## 2. How documents are prepared and found

`scripts/ingest.py` reads the 16 PDF and Word files page by page (598 pages). On 97 pages some text is pasted in as images, so the text layer misses it (one page lost the word "wouldn't" and the model read the rule backwards). I stored OCR text for those pages in `data/page_fixes.json`. Chunks are 800 characters with 150 overlap, cut from the repaired text: 2,146 chunks, each with its document and page.

`data/registry.json` records each document's date, status and links (amends, replaces, clarifies). Search is BM25 that I wrote by hand. The score is multiplied by the status (in force 1.0, partly amended 0.9, superseded 0.3), so old rules sink but can still be found, and each hit lists the newer documents that change it. At most 5 hits come from one document. Several queries are merged by taking turns. I first used reciprocal rank fusion, but it pushed general pages above the specific ones.

I measure retrieval on its own: `eval/point_pages.json` maps each key point to the pages it needs, and `scripts/retrieval_recall.py` checks if those pages reach the prompt, with no model call. Recall over 20 scenarios went from 0.44 (old chunks, 8 excerpts) to 0.50 (new chunks, 12 excerpts), and to 0.71 with good queries. That told me the misses came from queries, not from a lack of embeddings, so I did not add a vector database.

## 3. How the model search works

`optimize --eval eval/scenarios.jsonl --min-quality 0.8 --budget-usd 5` picks a model per step. Trying all combinations is too costly (6 models and 3 steps is 216 combinations, each on 20 scenarios), so it goes in stages:

1. Skip models with no key (free).
2. Screen: each model runs all steps on a small set, one scenario per category. Drop errors and quality below the bar minus 0.15.
3. Mix: each kept model that beat the cheapest one gets the draft step, with the cheapest model on analyse and check.
4. Full run on at most 3 finalists, cheapest first, and stop at the first that meets the bar.
5. If none does, pick the best quality and write `met_min_quality: false`.

Quality = accuracy x (1 - hallucination rate). A key point counts if its keywords appear, and on a miss a judge model decides. One budget ledger covers every call, judge calls included. Each call reserves its worst-case cost first, so the search cannot overspend, and a full run is skipped if its estimate does not fit. Results from my Groq free key (only gpt-oss-120b and 20b, budget $1, full run on 6 scenarios):

| Candidate (all three steps) | Stage | Accuracy | Hallucination | Quality | Cost per answer | Outcome |
|---|---|---|---|---|---|---|
| gpt-oss-20b | screen, 2 scenarios | 0.27 | 0.04 | 0.26 | $0.0047 | dropped |
| gpt-oss-120b | screen, 2 scenarios | 0.59 | 0.06 | 0.55 | $0.0106 | kept |
| gpt-oss-120b | full, 6 scenarios | 0.81 | 0.08 | 0.74 | $0.0096 | chosen |

Spent $0.0785 of the $1 cap (10 Dec). The bar of 0.8 was not reached, and `config/selected.yaml` says so. Six scenarios is a small sample. A rerun on 11 Dec with quote repair was cut short by Groq's free limit of 200,000 tokens a day for the 120b: scenario 6 failed with a 429, and the 5 that finished averaged about 0.69 (0.60 to 0.83). That is noise, not a gain, so the 10 Dec result stands, and a run with errors never overwrites a valid `selected.yaml`.

## 4. Cost per answer before and after

| | Setup | Cost per answer | Result |
|---|---|---|---|
| Before | one search, 6 excerpts, one draft call (120b) | $0.0017 | keyword accuracy 0.36, hallucination 0.03 (3 scenarios) |
| After | analyse, draft per topic, check, all on 120b | $0.0096 | accuracy 0.81, hallucination 0.08 (6 scenarios) |

Cost went up about 5.6 times. The two accuracy numbers use different scoring and scenarios, so the fair comparison is the same 3 scenarios with the same 120b judge: 0.37 before, 0.50 after. What drove the cost: topics mode makes about 8 model calls per answer instead of 1 and uses about 19,000 tokens, and the check step adds one more call. The optimizer was willing to pick the cheaper 20b ($0.0047), but it scored quality 0.26, far under the bar. On this task, saving money meant losing most of the answer, so the search chose quality. Prices are the real list prices in the config, even though my key is free.

## 5. One wrong answer and how I caught it

I added the analyse step and expected accuracy to go up. On the same 3 scenarios it went down: judge accuracy 0.37 to 0.26, hallucination 0.00 to 0.12, unsupported claims 0.46 to 0.74. The keyword score (0.41) looked fine, so I would have missed it without `compare_scoring.py`, which scores the same saved answers with keywords and a judge side by side. Then `retrieval_recall.py` showed why: the analyse model (20b) wrote generic queries like "penalties for non-compliance SEBI NSE", and recall fell to 0.05, worse than the scenario text alone (0.15). With nothing useful in the prompt, the model filled gaps with quotes that were not on the page. What I changed: the analyse prompt got the document outline so queries use the documents' own words, analyse moved to 120b, and each topic got its own search and draft. Same 3 scenarios after: judge accuracy 0.50, hallucination 0.02. Every such case is in the failure log in NOTES.md.

## 6. What broke under parallel load or provider failure

- **Budget ledger refused too much.** Under a budget that fits about 10 requests it refused 22 of 25, because 25 calls in flight each held a worst-case reservation. Now a call waits for calls in flight to finish and is refused only if spent plus its worst case is over the total. On 10 Dec: budget $0.009079, spent $0.007941, 8 answered, 17 clean 402s, never over.
- **Totals did not add up.** The ledger and the sum of per-request costs differed by $0.000009 because each cost was rounded to 6 decimals. Now 8 decimals, and the 25-parallel run matches exactly ($0.022698 over 100 calls).
- **Real Groq.** gpt-oss spent its output tokens thinking, the JSON was cut off, and the retry then hit the 8,000 tokens-per-minute limit, hiding the real cause. Fixed with a finish-reason check (no retry when cut off), `reasoning_effort: low`, and a limiter that counts prompt plus max output tokens, the same way Groq does.
- **Daily token limit.** One topics answer on the 120b uses about 20,000 tokens, so the free 200,000 a day is about 10 answers. A second optimize run on 10 Dec hit it and 3 of 6 scenarios failed after useless retries. Now a "per day" 429 is not retried and stops the search.
- **Provider failure.** A draft model that only returns 429s, timeouts and 500s: retries with backoff and jitter (honouring Retry-After), then the fallback model answered 25 of 25. Peaks stayed under every limit (for example 22 of 30 requests per minute).

## 7. What I would do with another week

- Bring hallucination from 0.08 down to reach quality 0.8: look at each rejected quote and tighten the draft and check prompts.
- Run all 20 scenarios and the 10 held-out ones (`eval/heldout.jsonl`, written after the pipeline and never tuned on) with the 120b judge, spread over several days because of the daily limit.
- Make the check step say who a rule applies to (the model applied an algo-provider rule to a broker).
- Handle tracked changes in doc 16 and footnotes in docs 13 and 14.
- Try more providers through config only (for example Claude Haiku on the check step).
