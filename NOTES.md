# Working notes

Engineering log for the Compliance Planner. Update the "Status" and "Next" sections at the end of every work session.

## Goal

Given a business scenario about algorithmic trading in India, return a compliant plan, a not-allowed list with alternatives, and open questions. Every claim carries a citation (document, page, short quote) from the 16 SEBI and NSE documents in `data/documents`. Spec: `POST /v1/plan`, model config by YAML only, `optimize` command, 25 parallel requests, cost caps, client library, `docker compose up`, 20+ eval scenarios, 2-page write-up.

## Constraints

- Free models only: Groq free tier and local Ollama. Real paid list prices still go in the config so the cost numbers mean something.
- Windows, PowerShell, Python 3.11.
- Small commits, tests with the code, README grows one section per feature.
- Never commit API keys or `data/processed/`. Keep `.env.example` updated.
- Page numbers are 1-based PDF page indexes. DOCX files have no pages, so they use page 1 (decide whether to switch to paragraph numbers and note it in the README).


## Status

Done:
- Repo created, documents committed, `scripts/ingest.py` (598 pages, 1270 chunks).
- `data/registry.json` with dates, status and relations (amends, replaces, clarifies).
- `app/textnorm.py`, `app/corpus.py`, `app/verify.py` (quote checker) with tests.
- OCR repair for text that is embedded as images in some PDFs (`data/page_fixes.json`, 97 pages). Corpus keeps both original and repaired text and matches a quote against either.
- Eval file with three example scenarios and a test that checks their citations (84 tests pass).
- BM25 retrieval in `app/retrieve.py`, ranked with the registry so superseded documents sink but stay findable.
- YAML model config loader in `app/config.py`, with a clear error for any bad entry. Example in `config/models.example.yaml`, keys only through environment variables (`.env.example`).
- OpenAI-compatible and Anthropic adapters in `app/llm.py`, and a mock LLM server in `tests/mock_llm.py` that speaks both formats.
- Pipeline in `app/pipeline.py`: retrieves excerpts, asks the model for a plan as JSON, and checks every quote with `check_quote`. Quotes on the wrong page are fixed, invented ones are dropped and counted.
- `POST /v1/plan` in `app/api.py` with JSON errors (422, 402, 429, 502, 504, 500), and `scripts/run_plan.py` to run one scenario without the server.
- Config supports `reasoning_effort`, `max_output_tokens` and `tokens_per_minute` per model. Example config uses the Groq models my key can actually use (gpt-oss-120b and gpt-oss-20b).
- First real run on Groq: 10 verified citations, 0 fixed, 0 rejected, about $0.0018 and 4.3 s.
- 20 eval scenarios in `eval/scenarios.jsonl` (plan, not-allowed, unsettled and amended cases), all citations pass `check_quote`. The runner `scripts/run_eval.py` scores accuracy, hallucination rate, unsupported-claim rate, cost and latency, and paces its calls to stay under Groq's token limit.
- Python client `planner_client` in `client/`: sync and async calls, typed replies, typed errors, retries that honour Retry-After. Installs with `pip install ./client`.
- First baseline on 3 scenarios with gpt-oss-120b: accuracy 0.36, hallucination rate 0.03 (29 verified, 1 rejected), unsupported-claim rate 0.59, $0.0017 per answer, about 4.4 s.
- Pipeline is now analyse, merged search, draft, check. Each step has its own model, set under `steps:` in the config (`analyse: groq-gpt-oss-20b`, `draft: groq-gpt-oss-120b`, `check: groq-gpt-oss-20b`). Several searches are merged with the registry ranking.
- `/v1/plan` and the client report usage for each step (`usage.models` has one entry per step).
- The eval runner paces calls per model and has a `--steps` switch, so each step can be tested on or off.
- Docker works: `docker compose up` starts the API, and a `mock` profile runs everything without any key. Both checked on my machine with a real call.
- Rate limiter per model (requests and tokens per minute, max concurrent), retries with backoff and jitter that honour Retry-After and Groq's "try again in", fallback model per model in the config.
- Budget ledger: TOTAL_BUDGET_USD for the whole server, PER_REQUEST_CAP_USD per request. GET /v1/usage shows spend and peak rates. Error replies carry the cost already spent.
- Load test on mock servers (scripts/load_test.py): 25/25 answered within limits, ledger equals the sum of request costs, tight budget never passed (7 answered, 18 clean 402s), fallback answered 25/25 when the draft model only failed.
- Eval latency now leaves out the pacing wait.
- 484 tests pass.
- Eval runs now save every answer to reports/answers_<model>_<steps>.json, plus a one-line summary CSV.
- scripts/compare_scoring.py rescores saved answers with the keyword check and a judge model (one yes/no question per key point), and prints the disagreements and accuracy under keyword, judge and either.
- Eval has --points keyword|judge|either and --points-judge. Judge calls are paced, retried and capped by --max-judge-usd. Their cost is reported apart from the answer cost.
- quality = accuracy x (1 - hallucination rate), printed by the eval and written to the CSVs. This is what optimize maximises.
- Eval runs now save every answer to reports/answers_<model>_<steps>.json, plus a one-line summary CSV.
- scripts/compare_scoring.py rescores saved answers with the keyword check and a judge model (one yes/no question per key point), and prints the disagreements and accuracy under keyword, judge and either.
- Eval has --points keyword|judge|either and --points-judge. Judge calls are paced, retried and capped by --max-judge-usd. Their cost is reported apart from the answer cost.
- quality = accuracy x (1 - hallucination rate), printed by the eval and written to the CSVs. This is what optimize maximises.
- 511 tests pass.


## Document findings

Verified by reading: docs 01, 02, 03, 04, 06, 07, 08, 09, 12. Docs 05 skimmed. Docs 10, 11, 13, 14, 15, 16 only partly read, so treat claims about them as unverified until checked.

- Timeline moved twice. Doc 01: applies from 1 Aug 2025. Doc 02: ready brokers go live 1 Oct 2025, milestones to 3 Jan 2026, applies to all brokers from 1 Apr 2026.
- Doc 08 amends doc 05 and Annexure 2 items 6 and 13 (ISO 27001:2022 becomes provisional empanelment, certification within 3 months). Doc 06 is the older Annexure 2. Citing 06 for ISO or VAPT is wrong.
- Doc 11 replaces doc 10 (it says so explicitly). Doc 09 (FAQ) still cites the old paragraph number 8.1.1.12; in doc 11 it is 8.1.12. The FAQ says circulars prevail over it.
- Static IP conflict: doc 03 para A.5 says static IP is mandatory for API access. FAQ Q3 and Q6 say a client static IP is needed only for tech-savvy investors. FAQ Q10 says a vendor platform on the broker's infrastructure uses the broker's static IP. Doc 12 (20 Nov 2026, newest) forbids giving static IPs to non-tech-savvy clients and requires a signed undertaking, penalty Rs 5,000 per client, capped at Rs 1 lakh, first instance. Newest document wins.
- Black-box scenario: doc 01 says the algo provider must register as a Research Analyst. Doc 05 para 7.1.3.1.2 needs the RA certificate and undertakings. FAQ Q4 says an RA must become an algo provider, and one provider hosting black-box algos of several third-party RAs is not possible. Doc 05 para 14 says strategies run on the broker's servers. Whether one hidden-logic strategy can run across several brokers without exposing its logic is an open question.
- Shared API key: doc 01 requires a unique vendor-client-specific API key and an empanelled provider. The broker is the principal and the provider is its agent.
- Date trap: doc 14 is titled "as of 2026-10-10" but a footnote says "w.e.f. 09-11-2026". Pass the current date into the prompt.
- Doc 03 Part B.3 is partly dropped by the PDF text layer. The repaired text says algos below the threshold need no registration, so this is not a real contradiction. Check that retrieval shows the repaired version.
- Some phrases in the PDFs are images, not text (for example doc 03 page 6, "on brokers' cloud"). OCR output is in `page_fixes.json`; it has some noise on docs 09 and 10.
- Doc 14 supersedes doc 13 for the research analyst scenario.

## Design decisions

- Pipeline: analyse (model) turns the scenario into topics and search queries, retrieve (code) runs several searches and merges them, draft (model) writes the plan, check (model) drops claims whose quote does not support them, and verify (code) checks every quote on its page. The optimizer chooses a model for analyse, draft and check.
- Retrieval: BM25 plus a registry layer that demotes superseded documents. No embeddings or vector DB unless the eval shows retrieval misses.
- Citations are checked by code: the quote must appear on the cited page after normalisation. This gives a deterministic hallucination rate. Statuses: ok, wrong_page (fix the page), not_found, too_short, unknown_document.
- Known limit: skeleton matching (lowercase letters and digits only) could in theory match across word boundaries. The 20-character minimum makes this very unlikely.
- A mock LLM server in the repo speaks both OpenAI and Anthropic formats and can inject 429s, timeouts and latency, so load, retry and budget tests cost nothing.
- Optimizer: cache each step's output so changing one step only re-runs later steps, screen each model per step on a small stratified subset, run successive halving on survivors, enforce a hard spend ledger, write every trial to `reports/optimize.csv`.
- Ranking: BM25 score multiplied by a status factor (in force 1.0, partly amended 0.9, superseded 0.3), with at most a few hits per document, so one document can't fill the results.
- Adapters never retry. Retries, backoff and fallback will live in one separate place so they can be tested on their own.
- The config stores only the name of the environment variable that holds a key. Prices are real list prices even for free models, so cost numbers mean something.
- Errors from the HTTP library are turned into our own error types in one function (connect problems, timeouts, rate limits, server errors, bad replies).
- Groq's free tier allows 8,000 tokens per minute per model, so the rate limiter has to count tokens as well as requests.
- The prompt uses 6 excerpts by default (argument, then `PLAN_TOP_K`, then 6) so one request fits in the token budget.
- If the model's reply is not valid JSON and it stopped because of the length limit, the pipeline does not retry, since the retry would be cut off too and use more of the minute's tokens. Other bad JSON gets one retry.
- `reasoning_effort` is only sent when the config sets it, so models like Ollama never see an unknown field.
- `check_quote` proves a quote exists on the page. It does not prove the quote supports the claim next to it. The eval runner has to cover that.
- The step-to-model mapping lives in the config (`steps:`) and can be overridden per step by an environment variable, so the optimizer only has to write that mapping into `config/selected.yaml`.
- The mock profile in docker compose uses a fake model server, so a reviewer can run the whole service without any key.
- Retries: 3 attempts, delay doubles from 1 s with jitter, or Retry-After plus up to 1 s, at most 30 s. Only 429, 5xx, timeouts and connection errors are retried. After that the step uses the model's `fallback`.
- The ledger reserves the worst case (prompt estimate plus max output tokens, times 1.25) before each call and books the real cost after. If only calls in flight block it, the caller waits; it is refused only when spent plus its worst case is over the total. Safe, but it can leave some budget unused.
- The eval runner keeps its own pacer and does not use the API limiter, so eval results are not changed by thread E.
- Point scoring has three modes. keyword stays the default (free, repeatable). either asks the judge only on keyword misses. judge asks on every point. Use either inside optimize (cheaper, and keyword false positives hit every model the same way), and judge for the numbers in the write-up.
- The judge is a different, cheaper model (gpt-oss-20b) than the draft model, so it does not grade its own answer and uses its own token-per-minute bucket.
- quality = accuracy x (1 - hallucination rate): one number for optimize that punishes invented quotes.
- Point scoring has three modes. keyword stays the default (free, repeatable). either asks the judge only on keyword misses. judge asks on every point. Use either inside optimize (cheaper, and keyword false positives hit every model the same way), and judge for the numbers in the write-up.
- The judge is a different, cheaper model (gpt-oss-20b) than the draft model, so it does not grade its own answer and uses its own token-per-minute bucket.
- quality = accuracy x (1 - hallucination rate): one number for optimize that punishes invented quotes.


## Results so far

Ablation on 3 scenarios with the Groq models. Too small to prove anything, so the 20-scenario run decides.

| Setup | Accuracy | Hallucination rate | Unsupported-claim rate | Cost per answer |
|---|---|---|---|---|
| Baseline (one search, 6 excerpts) | 0.36 | 0.03 | 0.59 | $0.0017 |
| Draft only, 8 excerpts | 0.38 | 0.06 | 0.55 | $0.0021 |
| Analyse and draft | 0.39 | 0.05 | 0.54 | $0.0024 |
| Full chain (analyse, draft, check) | 0.39 | 0.10 | 0.63 | $0.0027 |

The differences are within noise. The check step removed 10 claims in the full run, but the unsupported-claim rate did not drop. Report this honestly in the write-up.


## Plan

Deadline: Sunday 13 December 2026 (confirmed in the guidance meeting; the original email said 11 December). Aim to submit on Saturday night 12 December, with Sunday as buffer only.

| Date | Work |
|---|---|
| Tue 8 Dec | Done: retrieval, config loader, OpenAI and Anthropic adapters, mock LLM server, pipeline, `POST /v1/plan`, Groq fix, eval set and runner, client library, analyse and check steps, Docker |
| Wed 9 Dec | Thread E: rate limiter, retries, fallback, cost caps, 25-parallel load test. Alongside: check whether accuracy of 0.36 to 0.39 is real or a scoring artifact. Start the write-up skeleton |
| Thu 10 Dec | Thread F: `optimize` with a quality score I trust |
| Fri 11 Dec | Quality pass on all 20 scenarios, held-out scenarios, document handling fixes |
| Sat 12 Dec | Write-up PDF, README polish, fresh-clone test, pinned requirements, optional screen recording. Submit at night |
| Sun 13 Dec | Buffer only |

## Failure log

Record every wrong or invented answer here with how it was caught and what changed. The write-up needs one real example.

- A test that connects to a dead port failed on my Windows machine. Windows hangs until the connect times out instead of refusing at once, so the code raised a timeout error instead of a connection error. Caught by pytest. Fixed by treating a connect timeout as a connection error, with a new test for it.
- The first mock LLM server only queued 5 connections, so the 25-parallel-calls test failed. Fixed in `tests/mock_llm.py`. Same server will be used for the load test later.
- Generated files came with many comments. Removed them all and added a no-comments rule for later work.
- First real Groq run: the gpt-oss model spent its output budget thinking, so the JSON was cut off. The retry then hit the 8,000 tokens per minute limit, which hid the real cause. Fixed with a finish-reason check, low reasoning effort, 6 excerpts, and the raw reply shown in errors.
- The model said the order-per-second threshold is not in the documents, but it is (10 OPS). Retrieval with 6 excerpts missed the page. Caught by comparing with my own eval scenario.
- A verified quote was attached to a claim it does not support: the "basket orders" item in not_allowed cites a line that only says API orders count as algo orders. Caught by reading the output. Needs a key-point check in the eval runner, and maybe a cheap claim-support check.
- Eval baseline accuracy is only 0.36. Answers cover static IP, the undertaking, registration and the six-month audit, but miss things the eval expects (risk management system, 5-year audit trail, 2FA, the 10 OPS value). One search with 6 excerpts cannot cover a broad scenario. Caught by the eval runner. To fix: analyse step that makes several searches.
- The unsupported-claim rate of 0.59 is probably too high: the word-overlap check flags honest paraphrases as well as real mismatches such as the basket orders item. To check with the judge option once.
- The model applied "all strategies must run on the broker's servers" (a rule about algo providers and black-box algos) to a broker whose client writes their own Python strategy, and then listed it as a conflict with the static IP undertaking. Caught by reading the answer. To fix: the prompt or check step must say who a rule applies to. Confirm on doc 05 page 15 who that rule covers.
- Several plan steps and both not-allowed items came back with no citation (for example the capital and margin step). Caught by the unsupported flag. The system marks them as unsupported and does not invent a quote.
- Eval latency of about 45 s includes waiting for Groq's token limit. A direct call took 8.5 s. Caught by comparing the two. To fix: measure only the time of the model calls.
- First version of the budget ledger refused 22 of 25 requests under a budget that should fit about 10, because 25 calls in flight each held their worst-case reservation. Caught by the load test (run 2). Fixed: wait for calls in flight to finish and refuse only if spent plus the worst case is over.
- Ledger total and the sum of per-request costs differed by $0.000009 over 25 requests, because the API rounded each cost to 6 decimals. Caught by the load test. Fixed by rounding to 8 decimals.
- After adding retries, the API test for a model 429 returned 502: the retry worked and then got the mock's plain-text reply. Caught by pytest. Tests that check the first error now build the app without retries.
- Keyword scoring is off in both directions. It is too strict for paraphrases (the documents write "Annexure-IX", the keyword is "annexure 9"; "1 Apr 2026" misses "april") and too loose for common words ("empanel" and "regist" match almost any answer; on the mock, "Offer an empanelled algo provider" counted as covering the empanelment point, and the judge said no). Caught by reading the 20 key points against the documents and by compare_scoring. Real run: keyword_miss_judge_hit=0, keyword_hit_judge_miss=2, both_miss=12, accuracy keyword 0.44 vs judge 0.37 (3 scenarios, draft only). The low accuracy is real omission, not a scoring artifact.
- Keyword scoring is off in both directions. It is too strict for paraphrases (the documents write "Annexure-IX", the keyword is "annexure 9"; "1 Apr 2026" misses "april") and too loose for common words ("empanel" and "regist" match almost any answer; on the mock, "Offer an empanelled algo provider" counted as covering the empanelment point, and the judge said no). Caught by reading the 20 key points against the documents and by compare_scoring. Real run: keyword_miss_judge_hit=0, keyword_hit_judge_miss=2, both_miss=12, accuracy keyword 0.44 vs judge 0.37 (3 scenarios, draft only). The low accuracy is real omission, not a scoring artifact.


## Next

1. Run compare_scoring on the 3 saved answers, write the numbers into the failure log, and decide which keywords to fix. Then thread F: optimize with --points either and quality as the target.
2. Thread F: `optimize` with a budgeted search, writing `config/selected.yaml` and `reports/optimize.csv`, using the quality score from step 1 and the budget ledger for its spend cap.
3. Quality pass on all 20 scenarios, plus held-out scenarios. Fix the "run on the broker's servers" rule being applied to the wrong actor.
4. Document handling from the reference guide: doc 16 tracked changes, footnote text in docs 13 and 14, never invent content of documents that are not provided.
5. Hygiene: AS_OF_DATE setting, pinned requirements, start without keys and /health, fresh-clone test of the README.
6. 2-page write-up PDF (use the load test numbers), README polish, optional screen recording.
7. Check the model names and prices in config/models.example.yaml against the provider pricing pages.
8. Confirm the exact deadline time on 13 December, ideally in writing from HR.