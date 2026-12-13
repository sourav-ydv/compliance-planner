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
- Repo created, documents committed, `scripts/ingest.py`.
- `data/registry.json` with dates, status and relations (amends, replaces, clarifies).
- `app/textnorm.py`, `app/corpus.py`, `app/verify.py` (quote checker) with tests.
- OCR repair for text that is embedded as images in some PDFs (`data/page_fixes.json`, 97 pages). Corpus keeps both original and repaired text and matches a quote against either.
- BM25 retrieval in `app/retrieve.py`, ranked with the registry so superseded documents sink but stay findable.
- YAML model config loader in `app/config.py`, with a clear error for any bad entry. Example in `config/models.example.yaml`, keys only through environment variables (`.env.example`).
- OpenAI-compatible and Anthropic adapters in `app/llm.py`, and a mock LLM server in `tests/mock_llm.py` that speaks both formats.
- Pipeline in `app/pipeline.py`: analyse, merged search, draft, check. Each step has its own model, set under `steps:` in the config. Every quote is checked with `check_quote`: wrong-page quotes are fixed, invented ones are dropped and counted.
- `POST /v1/plan` in `app/api.py` with JSON errors (422, 402, 429, 502, 504, 500), and `scripts/run_plan.py` to run one scenario without the server. `/v1/plan` and the client report usage for each step.
- Config supports `reasoning_effort`, `max_output_tokens` and `tokens_per_minute` per model. Example config uses the Groq models my key can use (gpt-oss-120b and gpt-oss-20b).
- 20 eval scenarios in `eval/scenarios.jsonl` (plan, not-allowed, unsettled and amended cases), all citations pass `check_quote`. The runner `scripts/run_eval.py` scores accuracy, hallucination rate, unsupported-claim rate, cost and latency, and has a `--steps` switch.
- Python client `planner_client` in `client/`: sync and async calls, typed replies, typed errors, retries that honour Retry-After. Installs with `pip install ./client`.
- Docker works: `docker compose up` starts the API, and a `mock` profile runs everything without any key.
- Rate limiter per model (requests and tokens per minute, max concurrent), retries with backoff and jitter that honour Retry-After and Groq's "try again in", fallback model per model in the config.
- Budget ledger: TOTAL_BUDGET_USD for the whole server, PER_REQUEST_CAP_USD per request. `GET /v1/usage` shows spend and peak rates. Error replies carry the cost already spent.
- Load test on mock servers (`scripts/load_test.py`): 25/25 answered within limits, ledger equals the sum of request costs, tight budget never passed (7 answered, 18 clean 402s), fallback answered 25/25 when the draft model only failed.
- Eval latency leaves out the pacing wait (about 5 s per answer instead of 45 s).
- Eval runs save every answer to `reports/answers_<model>_<steps>.json`, plus a one-line summary CSV.
- `scripts/compare_scoring.py` rescores saved answers with the keyword check and a judge model (one yes/no question per key point), and prints the disagreements and accuracy under keyword, judge and either.
- Eval has `--points keyword|judge|either` and `--points-judge`. Judge calls are paced, retried and capped by `--max-judge-usd`. Their cost is reported apart from the answer cost.
- quality = accuracy x (1 - hallucination rate), printed by the eval and written to the CSVs. This is what optimize maximises.
- `scripts/retrieval_recall.py` and `app/recall.py` measure, without any model, whether the pages a key point needs reach the prompt (`eval/point_pages.json` maps each key point to its pages).
- Chunks are cut from the OCR-repaired text, 800 characters with 150 overlap (2146 chunks). Several searches are merged by taking turns between queries. Prompt has 12 excerpts, analyse may write up to 8 queries, `AS_OF_DATE` sets the date in prompts.
- Draft prompt asks for one rule per plan item, grouped by who must act, exact numbers, and which document won a conflict. Saved answers keep the analyse queries and the pages sent to the model.
- Analyse step gets a document outline (`data/outline.json` plus the registry, about 736 tokens after the 12 Dec additions, under the 750 limit in the test, every phrase checked against its document by a test) and returns up to 6 topics with 1 or 2 queries each. Analyse runs on gpt-oss-120b in the example config.
- `PLAN_MODE=topics` (or `--mode topics`): one search and one small draft call per topic, results merged, repeated items dropped. A budget cap mid-way skips the remaining topics and returns what was drafted. `single` was the default until 10 Dec, now `topics` is.
- Eval runner retries connection errors, timeouts, 429 and 5xx (3 attempts). Scoring unchanged.
- `retrieval_recall.py --queries FILE --mode single|topics` measures recall for hand-written query sets.
- First real topics-mode run (3 scenarios): judge accuracy 0.50 (120b judge) against 0.37 for draft only, hallucination 0.02. See Results.
- Topics mode is now the default (`PLAN_MODE` unset means topics; `PLAN_MODE=single` for the old one-call draft). `.env.example`, README and 7 tests updated. The load test now makes 4 calls per request (100 in run 1 instead of 75).
- `scripts/optimize.py` (logic in `app/optimize.py`): staged model search that writes `config/selected.yaml` and `reports/optimize.csv`. Skips models without a key, screens each model on all steps on a small set (one scenario per category), tries mixes (better model on draft, cheapest kept model on analyse and check), runs the full set on at most 3 finalists cheapest first and stops at the first that meets min quality. Falls back to the best quality and says so. One budget ledger for the whole search, judge calls included, so it never spends more than `--budget-usd`. `--dry-run` runs it on a fake model server with real prices.
- `run_eval` takes a `ledger`, so eval calls can be capped by a budget.
- Quote repair (`app/quotefix.py`): when a citation fails `check_quote`, the pipeline looks for the quote in the excerpts the model saw (85% of words in order, same negation words, not much longer). If found, the citation gets the real document text, document and page, and is checked again. Counted as `repaired`. Page numbers written as text are read as numbers, and the same quote twice in one item is kept once. Draft prompt asks for quotes from one excerpt, 6 to 25 words, no "...". `scripts/quote_repair_demo.py` shows it on the fake model server.
- `requirements.txt` and `requirements-dev.txt` pin exact versions (direct dependencies only), tested on Python 3.11 in a fresh clone.
- `GET /health` returns `{"status": "ok"}` without loading the config. `/v1/usage` works with no key. A missing key gives a clean 503 `missing_api_key` instead of a 500.
- With no `config/models.yaml` and no `PLAN_MODELS_FILE`, the API and scripts use `config/models.example.yaml`. `.env.example` leaves `PLAN_MODELS_FILE` empty for that reason.
- docker compose healthcheck calls `/health` and passes `PLAN_SELECTED_FILE`, `PLAN_STEPS`, `PLAN_MODE`, `PLAN_TOP_K`, `AS_OF_DATE` through.
- Fresh-clone check (10 Dec, cloud, Python 3.11): clone, install, ingest (2146 chunks), tests pass, uvicorn with no key: `/health` 200, `/v1/usage` 200, `/v1/plan` 503 `missing_api_key`. Load test: 25/25 in all runs, ledger equals sum, tight budget never passed, fallback 25/25.
- Write-up in `docs/writeup.md` and `docs/writeup.pdf` (2 pages A4, final). Optimize numbers come from the 10 Dec run. Updated on 12 Dec with 842 tests, the citation fixes, the careful check step, the 12 Dec 3-scenario numbers, the new hallucination rate and a "Reviewer feedback" section (section 7, which replaced "what I would do with another week"). The PDF is built from the markdown with python-markdown (to HTML, 8.9pt A4 style) and printed with Playwright Chromium. Page 2 is full, so any new text must replace old text.
- Optimize shows the real error for every failed scenario: one progress line per scenario, `reports/optimize_errors.csv`, and `tokens` and `failed_scenarios` columns in `reports/optimize.csv`. A run with errors gets outcome `errors`, is never picked over a clean run, and never overwrites a valid `config/selected.yaml`. Failed scenarios are retried in the full stage.
- Retries skip a 429 that says "per day" and any 429 that asks to wait more than 30 s. A daily-limit error stops the topic loop and the optimize search.
- The eval pacer and the API rate limiter now book the tokens a call really used instead of prompt + max output. A 429 books nothing. Topic calls no longer queue at 2 per minute when they use about 2,500 tokens each.
- Web page at `GET /`: `app/static/index.html`, `style.css`, `app.js`, served by FastAPI (`StaticFiles` on `/static`, `FileResponse` for `/`). Shows plan, not allowed, open questions with quotes, usage per step, readable errors (402, 422, 429, 502, 503 missing key, 504, no connection), optional max cost, Copy as JSON, Ctrl+Enter. No framework, no CDN, model text only through `textContent`.
- Docker mock profile fixed: `api-mock` sets `PLAN_SELECTED_FILE: none`, because the committed `config/selected.yaml` names Groq models the mock config does not have.
- Held-out eval set `eval/heldout.jsonl`: 10 new scenarios (4 plan, 2 not-allowed, 2 unsettled, 2 amended), ids start with `hx_`, written from documents and topics the dev set barely uses (docs 07, 08, 11 sections 5 and 13, 14, 15, 16). Every quote passes `check_quote`. `eval/heldout_point_pages.json` maps each key point to its pages for `retrieval_recall.py`. `tests/test_heldout.py` checks schema, mix, ids, in-force documents and every quote.
- Web page restyled: top bar with name, note and API docs link, favicon, numbered plan steps, quotes with document and page tags and a Copy button, not-allowed box with a rust left border, model calls folded under "Model calls", input panel sticky on desktop.
- `requirements-dev.txt` (requirements.txt plus pytest). Test setup: `pip install -r requirements-dev.txt`, `pip install -e client`, `python scripts/ingest.py`, `pytest -q`.
- Doc handling: doc 16 is `uncertain` in `data/registry.json` (retrieval factor 0.6, "status: UNCERTAIN" plus a note in every excerpt header). Docs 13 and 14 carry a registry `note` about old-text footnotes. The draft prompt has three new rules: cite UNCERTAIN documents only with "status uncertain" and use open_questions when they are the only source; never cite a footnote with the old text of a rule; apply each rule only to the actor it names, with the hosting rule and its tech-savvy exception spelled out. `tests/test_doc_handling.py` (13 tests). Not yet checked on Groq.
- Optional `limits.output_tokens_per_minute` per model. The config loader lowers `max_output_tokens` to it, and the API limiter and eval pacer both reserve the requested output tokens in the 60-second window. Example config: Qwen has 1,000 per minute and `max_output_tokens: 900`. `tests/test_output_limit.py` (13 tests). Not yet checked against real Groq.
- Submitted to Nxtwave on 11 Dec 2026 (repo link and `docs/writeup.pdf`). Fixes pushed before the final deadline go to the same repo.
- `scripts/diagnose.py` (logic in `app/diagnose.py`): reads a saved answers file and lists every dropped quote with its reason, every kept claim with a weak backing (superseded or uncertain document, page not sent, few shared words) and every missed key point as retrieval miss, partly retrieved or draft miss. No model.
- Answers files keep the dropped quotes (`dropped`: claim, document, page, quote, status).
- Draft cites by excerpt number; code fills in document and page. An exact quote on another sent page counts as fixed.
- Quote repair refuses changed negation, modal and scope words and un-/non- prefix flips.
- Items with no valid quote move to open_questions ("Not confirmed"), counted as `moved`.
- Outline: added principal, subscription charges, fully responsible and liable, Annexure 9, terms and conditions, shall not be liable.
- README has a short section on the citation rules and the diagnose script.
- Check step made careful (12 Dec): it removes a quote only if it is off topic or contradicts the claim, and keeps it when unsure. Not-allowed claims are shown to it as "Not allowed: ...". The last quote of a not_allowed item is always kept. `tests/test_soft_check.py` (11 tests), 4 old tests changed to reject a plan quote instead.
- All of the above pushed on 12 Dec (head 56e4520) and checked on Groq on 3 dev scenarios (see Results).
- 12 Dec, Nxtwave review fixes (items 2, 4, 5): every model needs both `requests_per_minute` and `tokens_per_minute` in `limits` or the config does not load; plan replies carry `incomplete` and `incomplete_reasons` (API, client, eval, load test, web page; draft impossible is still 402); hallucination rate counts unbacked claims, the old number is kept as `quote_rejection_rate`; `scripts/rescore.py` rescores saved answers offline over several files. Pushed (head d19dc44).
- 12 Dec, review item 1: real answers, rescore and diagnose output for ex1 to ex3 committed in `examples/` (head 65ab530). All 90 citations shown in the answers pass `check_quote`.
- 13 Dec, report over all 20 scenarios on gpt-oss-120b, using two free Groq accounts because of the daily token limit. The same 9 scenarios were also run on qwen3.8-27b (3) and gpt-oss-20b (6) and are kept for comparison. Answers, eval CSVs, `examples/rescore_all.csv` and `examples/rescore_qwen_20b.csv` committed. No code change.
- 13 Dec, experiment: `--topic-top-k` / `PLAN_TOPIC_TOP_K` sets excerpts per topic (default 5, unchanged). `eval/queries/saved_120b_all20.json` keeps the topic queries of the 20 report answers. `tests/test_topic_top_k.py` (13 tests). Real run of 10 on 6 weak scenarios in `examples/` (see Results).
- 855 tests pass. A full run takes about 8 minutes on my laptop.


## Document findings

Verified by reading: docs 01, 02, 03, 04, 06, 07, 08, 09, 12. Docs 05 skimmed. Docs 10, 11, 13, 14, 15, 16 only partly read, so treat claims about them as unverified until checked.

- Timeline moved twice. Doc 01: applies from 1 Aug 2025. Doc 02: ready brokers go live 1 Oct 2025, milestones to 3 Jan 2026, applies to all brokers from 1 Apr 2026.
- Doc 08 amends doc 05 and Annexure 2 items 6 and 13 (ISO 27001:2022 becomes provisional empanelment, certification within 3 months). Doc 06 is the older Annexure 2. Citing 06 for ISO or VAPT is wrong.
- Doc 11 replaces doc 10 (it says so explicitly). Doc 09 (FAQ) still cites the old paragraph number 8.1.1.12; in doc 11 it is 8.1.12. The FAQ says circulars prevail over it.
- Static IP conflict: doc 03 para A.5 says static IP is mandatory for API access. FAQ Q3 and Q6 say a client static IP is needed only for tech-savvy investors. FAQ Q10 says a vendor platform on the broker's infrastructure uses the broker's static IP. Doc 12 (20 Nov 2026, newest) forbids giving static IPs to non-tech-savvy clients and requires a signed undertaking, penalty Rs 5,000 per client, capped at Rs 1 lakh, first instance. Newest document wins.
- Black-box scenario: doc 01 says the algo provider must register as a Research Analyst. Doc 05 para 7.1.3.1.2 needs the RA certificate and undertakings. FAQ Q4 says an RA must become an algo provider, and one provider hosting black-box algos of several third-party RAs is not possible. Doc 05 para 14 says strategies run on the broker's servers. Whether one hidden-logic strategy can run across several brokers without exposing its logic is an open question.
- Shared API key: doc 01 requires a unique vendor-client-specific API key and an empanelled provider. The broker is the principal and the provider is its agent.
- Date trap: doc 14 is titled "as of 2026-10-10" but a footnote says "w.e.f. 09-11-2026". Pass the current date into the prompt.
- Doc 03 Part B.3 is partly dropped by the PDF text layer. The repaired text says algos below the threshold need no registration, so this is not a real contradiction.
- Open question, not settled: doc 11 page 42 (in force), para 8.3.2.2(3) reads "would require registration" for orders below the threshold tagged as algos by the client with a generic algo ID. Para 8.3.2.2(2) of the same doc and the repaired doc 03 page 3 say "wouldn't". The text layer and the OCR both say "would", so it is not an extraction error. Neither is clearly newer, so the draft prompt puts this in open_questions and names both.
- Some phrases in the PDFs are images, not text (for example doc 03 page 6, "on brokers' cloud"). OCR output is in `page_fixes.json`; it has some noise on docs 09 and 10.
- Doc 14 supersedes doc 13 for the research analyst scenario.
- Doc 15 (RA master circular) contradicts itself on advance fees: para 1.9(f) on page 14 allows up to one year (from the April 2025 relaxation circular), while the MITC on page 60 says "presently it is one quarter". Used as held-out scenario hx_un_ra_advance_fee.
- Doc 11 (30 Apr 2026) para 13.6 requires empanelled ASPs to do an annual system, cyber and VAPT audit. Doc 10 (superseded) asked only for an annual system audit. Used as hx_am_asp_periodic_audit.
- Doc 08 also rewrites undertaking paras 8, 9, 13 and 41 (algo providers only reach NSE through broker APIs; interim payments capped at 3-year average algo revenue) and deletes the brokerage-display declaration from the auditor certificate. Used as hx_am_algo_provider_undertaking.
- Doc 16 is a tracked-changes (redline) copy: the contents page shows old and new page numbers run together ("1211", "1413") and clause numbers are jumbled ("1.3.3.10.1.2.3.7"). It is marked `uncertain`, not in force. It also says two-factor login for internet trading "may be implemented", so that part is advisory anyway.
- Hosting rule, checked by reading: doc 05 para 14 (page 15) and doc 11 para 8.9 (page 52) say "all the strategies shall be run on the brokers servers"; doc 03 I(h) (page 6) and doc 11 para 8.4.8.16 (page 46) say all retail algos, including those of empanelled algo providers, are hosted on brokers' cloud servers. FAQ Q5 (page 2) and doc 12 (page 1) add the exception: a tech-savvy client hosts their own algo at their end with a static IP.

## Design decisions

- Pipeline: analyse (model) turns the scenario into topics and search queries, retrieve (code) runs several searches and merges them, draft (model) writes the plan, check (model) drops claims whose quote does not support them, and verify (code) checks every quote on its page. The optimizer chooses a model for analyse, draft and check.
- Retrieval: BM25 plus a registry layer that demotes superseded documents (in force 1.0, partly amended 0.9, superseded 0.3), with at most a few hits per document. No embeddings or vector DB unless the eval shows retrieval misses.
- Citations are checked by code: the quote must appear on the cited page after normalisation. This gives a deterministic hallucination rate. Statuses: ok, wrong_page (fix the page), not_found, too_short, unknown_document.
- Known limit: skeleton matching (lowercase letters and digits only) could in theory match across word boundaries. The 20-character minimum makes this very unlikely.
- A mock LLM server in the repo speaks both OpenAI and Anthropic formats and can inject 429s, timeouts and latency, so load, retry and budget tests cost nothing.
- Adapters never retry. Retries, backoff and fallback live in one separate place so they can be tested on their own.
- The config stores only the name of the environment variable that holds a key. Prices are real list prices even for free models, so cost numbers mean something.
- Errors from the HTTP library are turned into our own error types in one function (connect problems, timeouts, rate limits, server errors, bad replies).
- Groq's free tier allows 8,000 tokens per minute per model, so the rate limiter counts tokens as well as requests.
- If the model's reply is not valid JSON and it stopped because of the length limit, the pipeline does not retry, since the retry would be cut off too. Other bad JSON gets one retry.
- `reasoning_effort` is only sent when the config sets it, so models like Ollama never see an unknown field.
- `check_quote` proves a quote exists on the page. It does not prove the quote supports the claim next to it. The eval runner has to cover that.
- The step-to-model mapping lives in the config (`steps:`). `config/selected.yaml` has the same shape and wins over it, so the optimizer only has to write that mapping.
- The mock profile in docker compose uses a fake model server, so a reviewer can run the whole service without any key.
- Retries: 3 attempts, delay doubles from 1 s with jitter, or Retry-After plus up to 1 s, at most 30 s. Only 429, 5xx, timeouts and connection errors are retried. After that the step uses the model's `fallback`.
- The ledger reserves the worst case (prompt estimate plus max output tokens, times 1.25) before each call and books the real cost after. If only calls in flight block it, the caller waits; it is refused only when spent plus its worst case is over the total. Safe, but it can leave some budget unused.
- The eval runner keeps its own pacer and does not use the API limiter.
- Point scoring has three modes. keyword stays the default (free, repeatable). either asks the judge only on keyword misses. judge asks on every point. Use either inside optimize (cheaper, and keyword false positives hit every model the same way), and judge for the numbers in the write-up.
- The judge was first a different, cheaper model (gpt-oss-20b), so it would not grade its own answer and would use its own token-per-minute bucket. It turned out too harsh (see below), so real numbers now use the 120b judge. It shares the draft model's token limits, so run the judge after the eval, not at the same time.
- quality = accuracy x (1 - hallucination rate): one number for optimize that punishes invented quotes.
- Retrieval chunks come from the OCR-repaired text and are small (800 characters), and several searches are merged by taking turns instead of RRF, because RRF pushed general pages above the specific ones. With ideal queries RRF reached recall 0.51, taking turns 0.71. The OCR repair is skipped when it is much longer than the original (doc 09's repair is doubled-word noise).
- The prompt uses 12 excerpts by default (argument, then `PLAN_TOP_K`, then 12). Worst case about 3,200 prompt tokens plus 4,096 output tokens, under Groq's 8,000 per minute.
- Recall is measured with the exact expected sentence, which may also appear in another document (doc 11 repeats docs 03 and 05). A page that says the same rule in other words counts as a miss, so recall is a lower bound.
- The outline is hand-picked phrases from headings and distinctive terms, not generated, because automatic phrase extraction from these PDFs was mostly noise ("limited page", "nse invg"). A test proves each phrase is in its document.
- Topics mode: 5 excerpts per topic, an excerpt is never given to two topics, at most 6 topics, 2,048 output tokens per topic call. Per call about 1,800 prompt tokens plus 2,048 reserved output, so two calls a minute fit in 8,000 TPM.
- Topics mode becomes the default (decided 9 Dec after the 3-scenario run: judge 0.50 vs 0.37, hallucination 0.02). It costs about 4 times as much ($0.008 per answer) and is slow on the free tier, but the gain is clear. Changed in the code on 10 Dec.
- When two documents or paragraphs disagree and neither is clearly newer, the draft prompt says to put the point in open_questions and name both.
- Real numbers use the 120b judge. The 20b judge was too harsh on the same answers (0.35 vs 0.50).
- Optimize searches in stages instead of every combination. 6 models and 3 steps would be 216 combinations, each run on 20 scenarios. Screening uses one scenario per category so a small set still covers plan, not-allowed, unsettled and amended cases. The floor for the screen is min quality minus 0.15 because 4 scenarios are noisy. Mixes only pair each better model with the cheapest kept model (my first version paired every two models and tried 15 mixes for 6 models; now at most 5). Full runs go cheapest first and stop at the first winner, so expensive models are only paid for when the cheap ones fail.
- Selection uses answer cost per scenario (from list prices). The budget check for a full run uses money spent per answer including judge calls, times 1.25.
- `selected.yaml` keeps only `steps:` for the code, plus an `optimize:` block for people (quality, cost, date, met_min_quality). The loader ignores the extra block.
- The eval inside optimize has no fallback model, so a failing model shows up as errors instead of being hidden by another model.
- A near-miss quote is repaired from the excerpts instead of being dropped. The answer only ever shows text that passes `check_quote`, so this does not loosen the check. The repair refuses if negation words differ ("must" vs "must not"), if less than 85% of the quote's words match, or if the quote's words are spread over a much longer span (two sentences joined). `repaired` is reported on its own so the write-up can say how many quotes the model got wrong at first. I did not change the normaliser in `app/verify.py`: a test on 6,429 random verbatim spans from the chunks passed every time except 4 OCR-spaced fragments in doc 16 under 20 letters, so matching was not the bug.
- Hallucination rate until 11 Dec = rejected / (verified + fixed + repaired + rejected). Since 12 Dec that number is `quote_rejection_rate`, and the hallucination rate is (rejected quotes + unbacked claims) / (all quotes + all claims).
- 12 Dec: both `requests_per_minute` and `tokens_per_minute` are required in `limits` for every model. A missing token limit used to mean "no token limit", so the limiter quietly let any amount through. Ollama gets 1,000,000 tokens per minute (local), Claude gets tier-1 style values.
- 12 Dec: `incomplete` comes from the step statuses the chain already records. Any step with status `skipped` or `failed` gives one reason; topic drafts in a row with the same cause are grouped ("topics 4-6 skipped: budget"). A flag and not an error, because the finished topics are real, checked content the caller paid for. If the draft cannot run at all it is still 402. An analyse step that falls back to plain search is not incomplete.
- 12 Dec: a claim whose only quote was rejected counts twice in the new hallucination rate (a bad quote and an unbacked claim). On purpose: it is two failures. Claims moved to open_questions count as unbacked, because the model still wrote them as rules.
- 12 Dec: the judge's answers are cached per (claim, quote), so the old judge check and the new claim check do not pay twice.
- 13 Dec plan changed from an optimize rerun to an eval on 6 new scenarios. Why: the review asks for a report over all 20 scenarios, and a 6-scenario optimize rerun would reuse ex1 to ex3 and only re-measure scenarios we already have. Both cost about one day of 120b tokens, so the new scenarios give more.
- Retrying only helps when the wait is short. Daily limits and waits over 30 s fail at once with the provider's message, so a run does not spend minutes on retries that cannot work.
- Before a call the pacer still checks prompt estimate + max output against the per-minute limit (Groq may count max_tokens when it admits a request). After the call it books what was really used.
- The held-out set is for an honest final number. It was written after the pipeline and prompts were done and it is not used for tuning or by optimize. If I change a prompt because of a held-out miss, that scenario stops being held out and I say so.
- Held-out topics were picked on purpose away from the dev set (no static IP, OPS or empanelment basics), so a good score cannot come from prompts shaped by the dev scenarios.
- A document that is neither clearly in force nor clearly replaced gets status `uncertain` (factor 0.6) instead of being dropped, so it can still be found but the prompt marks it and pushes single-source points to open questions.
- `output_tokens_per_minute` is optional. When it is set, `max_output_tokens` is clamped to it, because one call can never ask for more than the whole minute allows.
- `run_eval.py` already had `--scenarios`, so no code change was needed. Always pass `--out` for held-out runs, because the default report name does not include the scenario file and would overwrite the dev report.
- Citations use excerpt numbers, because one cause of rejected quotes on 10 Dec was a right sentence cited to the wrong document or page. Copying a number is easier for the model than copying a file name and page.
- An item without a valid quote is shown as an open question, not as a rule. The text stays visible, so the user is warned instead of misled.
- 12 Dec: check step made conservative. It removes a quote only if it is off topic or contradicts the claim, and keeps it when unsure. Not-allowed claims are labelled "Not allowed:" in the check prompt. The last quote of a not_allowed item is always kept (it already passed check_quote, and a missing prohibition is worse than an extra warning). Plan steps are not protected.
- Excerpts per topic stay at 5. With realistic topic queries recall was 0.50 at 5, 6, 7 and 8 excerpts; only key-point-text queries gained (0.79 to 0.86), and each extra excerpt costs about 220 tokens per topic call.


## Results so far

Early ablation on 3 scenarios with the Groq models (keyword scoring, old retrieval). Too small to prove anything.

| Setup | Accuracy | Hallucination rate | Unsupported-claim rate | Cost per answer |
|---|---|---|---|---|
| Baseline (one search, 6 excerpts) | 0.36 | 0.03 | 0.59 | $0.0017 |
| Draft only, 8 excerpts | 0.38 | 0.06 | 0.55 | $0.0021 |
| Analyse and draft | 0.39 | 0.05 | 0.54 | $0.0024 |
| Full chain (analyse, draft, check) | 0.39 | 0.10 | 0.63 | $0.0027 |

Scoring check (3 scenarios, gpt-oss-120b, draft only, 8 excerpts): keyword accuracy 0.44, judge accuracy 0.37, keyword_miss_judge_hit=0, keyword_hit_judge_miss=2, both_miss=12. The low accuracy is real omission, not a scoring artifact. Of the 14 points the judge missed, 10 were on pages the model never saw (retrieval miss), 2 were partly retrieved, 2 were draft misses.

After the retrieval and prompt changes (12 excerpts, repaired chunks, turn-taking merge), 3 scenarios, gpt-oss-120b:

| Setup | Keyword acc | Judge acc | Hallucination | Unsupported | Retrieval recall (all pages) |
|---|---|---|---|---|---|
| Draft only | 0.38 | 0.37 | 0.00 | 0.46 | 0.15 (scenario text only) |
| Analyse (20b) and draft | 0.41 | 0.26 | 0.12 | 0.74 | 0.05 |

The analyse step on the 20b model wrote generic queries ("penalties for non-compliance SEBI NSE") that do not use the documents' words, so it made things worse.

Retrieval recall without a model (share of key points whose pages are all in the prompt):

| Retrieval setup | Recall, 20 scenarios | Recall, ex1 to ex3 |
|---|---|---|
| Old: scenario only, 8 excerpts of 1400 chars | 0.44 | 0.10 |
| New: scenario only, 12 excerpts of 800 chars | 0.50 | 0.15 |
| Old: scenario + 5 ideal queries | 0.51 | 0.10 |
| New: scenario + 8 ideal queries | 0.71 | 0.40 |

Offline recall on ex1 to ex3 with query files (20 key points, top_k 12):

| Queries | Mode | recall_full | recall_some |
|---|---|---|---|
| Scenario only | single | 0.15 | 0.45 |
| Generic queries like the 20b analyse wrote | single | 0.05 | 0.30 |
| Outline-style queries (hand-written, upper bound) | single | 0.25 | 0.75 |
| Outline-style queries (hand-written, upper bound) | topics | 0.50 | 0.90 |

The outline-style queries were written after seeing the key points, so 0.50 is an upper bound, not a real run.

Topics mode, real run (3 scenarios ex1 to ex3, analyse and draft on gpt-oss-120b, 9 Dec):

| Scoring | Accuracy | Quality |
|---|---|---|
| keyword | 0.60 | |
| either | 0.65 | |
| judge 120b | 0.50 | 0.49 |
| judge 20b | 0.35 | |

Hallucination 0.02 (100 quotes verified, 2 rejected), unsupported-claim rate 0.51, $0.008 per answer, latency about 30 s per answer. Pacing waits of about 557 s per 3 scenarios are not counted in latency. Judge 120b against keyword on the 20 points: both_hit=7, keyword_miss_judge_hit=1, keyword_hit_judge_miss=4, both_miss=8.


Optimize run (Groq free, 10 Dec, models 120b and 20b, screen 2 scenarios, full run on 6, budget $1, points mode either):

| Candidate (all steps) | Stage | Accuracy | Hallucination | Quality | Cost per answer |
|---|---|---|---|---|---|
| groq-gpt-oss-20b | screen (2) | | | 0.26 | $0.0047 |
| groq-gpt-oss-120b | screen (2) | | | 0.55 | $0.0106 |
| groq-gpt-oss-120b | full (6) | 0.81 | 0.08 | 0.74 | $0.0096 |

Chosen: 120b on all steps. It does not meet min quality 0.8 (`met_min_quality: false` in `config/selected.yaml`). Spent $0.0785 of the $1 cap, no calls refused. The shortfall is hallucination, not accuracy: quality = 0.81 x 0.92. Six scenarios is a small sample.

Optimize rerun with quote repair (11 Dec, 120b only, 6 scenarios): cut short by Groq's limit of 200,000 tokens per day for the 120b. Scenario 6 failed with a 429. The 5 finished scenarios scored 0.71, 0.60, 0.65, 0.83 and 0.67 (mean about 0.69). Noisy and not better than 0.74, so the 10 Dec result stays official. `config/selected.yaml` was not overwritten, as designed for a run with errors.

Screen on 11 Dec (Groq free, 2 scenarios): gpt-oss-20b quality 0.33, Qwen (`qwen/qwen3.8-27b`) about 0.5. Some Qwen calls hit the output-tokens-per-minute limit, so the Qwen number is not clean. The 120b is still the only model near 0.8. The official result stays the 10 Dec run (quality 0.74, hallucination 0.08, 0.8 not reached).

12 Dec runs with the citation fixes (excerpt numbers, stricter quote repair, uncited items moved to open questions, outline phrases), same 3 hard dev scenarios ex1 to ex3, gpt-oss-120b, topics mode, keyword points:

| Run | Accuracy | Hallucination | Quality | Removed by check | Moved | Cost per answer |
|---|---|---|---|---|---|---|
| Three steps, old check | 0.38 | 0.01 | 0.38 | 9 | 7 | $0.0082 |
| Analyse and draft only | 0.42 | 0.01 | 0.42 | - | - | $0.0075 |
| Three steps, careful check | 0.47 | 0.02 | 0.46 | 1 | 3 | $0.0088 |

Careful check run: 88 quotes verified, 3 repaired, 2 rejected. Unsupported-claim rate 0.43, but that is the word-overlap flag, which also flags honest paraphrases, so it is too high. ex1 is unstable between runs (0.14, 0.43, 0.14) and ex3 too (0.50, 0.33, 0.67), so 3 scenarios is noisy. `diagnose.py` on the careful check run: 5 retrieval misses, 4 draft misses, 3 partly retrieved. Do not compare these with the 6-scenario optimize numbers, they are different sets.

Note: every hallucination number above this line is the old rate (rejected quotes only), including the official optimize result (0.74, hallucination 0.08).

12 Dec careful-check run rescored with the new hallucination rate (`scripts/rescore.py`, committed in `examples/`, 3 of 20 scenarios):

| Scenario | Accuracy | Quotes | Rejected | Claims | Unbacked | Hallucination (new) | Quality |
|---|---|---|---|---|---|---|---|
| ex1_broker_client_python | 0.14 | 33 | 0 | 22 | 0 | 0.00 | 0.14 |
| ex2_ra_black_box_multi_broker | 0.60 | 30 | 2 | 21 | 3 | 0.10 | 0.54 |
| ex3_unregistered_fintech_shared_key | 0.67 | 30 | 0 | 18 | 0 | 0.00 | 0.67 |
| All 3 | 0.47 | 93 | 2 | 61 | 3 | 0.03 | 0.45 |

Quote rejection rate 0.02, unbacked claim rate 0.05. No answer was incomplete.

Report over all 20 scenarios (13 Dec, gpt-oss-120b on every step, topics, careful check, keyword points, rescored with the new rate). The free key gives each model about 200,000 tokens a day and one answer uses about 20,000, so I used two free Groq accounts: account 1 for ex1 to ex3 (12 Dec) and the 3 not allowed, 3 unsettled and 2 amended scenarios (13 Dec), account 2 for the other 3 amended and the 6 plan scenarios. Before account 2 I had run those 9 on qwen3.8-27b (3 amended) and gpt-oss-20b (6 plan). They are kept as a model comparison on the same 9 scenarios. `_b` files are reruns, the later file wins.

| Report | Scenarios | Accuracy | Hallucination (new) | Quote rejection | Unbacked | Quality | Incomplete |
|---|---|---|---|---|---|---|---|
| All 20 on gpt-oss-120b | 20 of 20 | 0.66 | 0.02 | 0.02 | 0.02 | 0.65 | 0 |
| Same 9 on gpt-oss-120b (account 2) | 9 | 0.63 | 0.02 | 0.01 | 0.02 | 0.62 | 0 |
| Same 9 on qwen (3) and 20b (6) | 9 | 0.53 | 0.04 | 0.04 | 0.05 | 0.51 | 4 |
| qwen3.8-27b only | 3 | 0.84 | 0.00 | 0.00 | 0.00 | 0.84 | 2 |
| gpt-oss-20b only | 6 | 0.38 | 0.05 | 0.05 | 0.06 | 0.36 | 2 |

Per scenario on the 120b (account 2): am_ra_call_recordings 0.80, am_empanelment_iso 0.86, am_glide_path_dates 0.83 (failed the not_allowed_present check), pl_broker_inhouse_algos 0.57, pl_onboard_algo_vendor 0.33, pl_api_security_controls 0.71, pl_tech_savvy_onboarding 0.33, pl_ra_for_black_box 0.60, pl_existing_api_broker 0.60. $0.0075 per answer, latency about 21 s (pacing waits of 1,653 s not counted).

Same ids on qwen: 0.80, 0.71 (incomplete), 1.00 (incomplete). On the 20b: 0.57, 0.00, 0.57, 0.33 (incomplete), 0.80, 0.00 (incomplete).

How to read it: the first line is one model on all 20, the two accounts only split the daily token limit. On the same 9 scenarios the 120b beats the qwen and 20b mix (quality 0.62 against 0.51) and finished every answer, while 4 of 9 qwen and 20b answers were incomplete. Qwen's 0.84 is only 3 scenarios. The plan scenarios are the weakest category on the 120b too (mean accuracy about 0.52). 0.8 is not reached.

Experiment, 10 excerpts per topic (13 Dec). Offline recall with the saved topic queries of the 20 report answers (`eval/queries/saved_120b_all20.json`, 105 key points):

| Excerpts per topic | recall_full | Points fully found | recall_some |
|---|---|---|---|
| 5 (default) | 0.50 | 52 | 0.55 |
| 6 | 0.53 | 56 | 0.60 |
| 8 | 0.56 | 59 | 0.65 |
| 10 | 0.68 | 71 | 0.74 |
| 12 (top_k cap) | 0.71 | 75 | 0.78 |

At 5 the retriever gives exactly the saved sources for all 20 answers, so the table matches what the pipeline sent. Of the 41 points the report missed, 11 get their pages at 10 (5 at 8). ex2, pl_existing_api_broker, pl_onboard_algo_vendor and un_vendor_platform_static_ip do not improve at any value: those are query gaps.

Groq run at 10 (120b, 6 weakest scenarios, fresh free account, one run): ex1 0.14 to 0.29, na_vendor_offshore_servers 0.67 to 1.00, na_share_algo_with_friends 0.83 to 0.83, pl_broker_inhouse_algos 0.57 to 0.71, pl_tech_savvy_onboarding 0.33 to 0.33, pl_ra_for_black_box 0.60 to 0.60. Accuracy 0.52 to 0.63, hallucination 0.01 to 0.03 (rejected 6, unbacked 4, removed by check 8), quality 0.52 to 0.61, 0 incomplete, $0.0116 per answer (about $0.0075 at 5), latency 50 s mean (21 s at 5). Picked because they were weak, so part of the gain may be chance. Not mixed into `rescore_all.csv`; the headline stays 0.66 / 0.02 / 0.65 at 5.

Optimize 0.8 on the full set: not met. The official result is 0.74 on 6 of 20 scenarios with the old rate (10 Dec). A full 20-scenario run needs about 400,000 tokens on the 120b, about two days of the free key. The service picks models by config only, so a paid key could run it in one go.

Held-out set (10 scenarios): not run on Groq yet (pending). Scenario-only retrieval recall (no model, top_k 12): held-out 0.58, dev 0.50.


## Plan

Deadline: Sunday 13 December 2026, 6 PM (confirmed in the guidance meeting; the original email said 11 December). Submitted to Nxtwave on 11 December. Improvements can still be pushed to the same repo until the deadline.

| Date | Work |
|---|---|
| Tue 8 Dec | Done: retrieval, config loader, adapters, mock LLM server, pipeline, `POST /v1/plan`, Groq fix, eval set and runner, client library, analyse and check steps, Docker |
| Wed 9 Dec | Done: rate limiter, retries, fallback, cost caps, load test, scoring check, retrieval recall tool and fixes, document outline, per-topic drafting, eval retries, first topics-mode run |
| Thu 10 Dec | Done: `optimize` (quality 0.74), quote repair, pinned requirements, `/health`, fresh-clone check, write-up draft, optimize error handling, web page, held-out set |
| Fri 11 Dec | Done: web page restyle, requirements-dev, optimize rerun (cut short by the daily limit), final README, NOTES and write-up, submitted to Nxtwave, doc handling (doc 16, footnotes, hosting rule), output tokens per minute limit |
| Sat 12 Dec | Done: diagnose script, citation fixes (excerpt numbers, stricter quote repair, uncited items to open questions, dropped quotes saved), outline phrases, careful check step, three Groq runs on 3 scenarios, Nxtwave review fixes (both rate limits, incomplete flag, new hallucination rate, rescore.py), example answers committed, 842 tests, README, NOTES and write-up updated |
| Sun 13 Dec | Eval on the 17 missing scenarios: qwen and 20b in the morning, then all of them on the 120b with two free accounts, rescore into one report over all 20, README, NOTES and write-up updated, final push |

## Failure log

Record every wrong or invented answer here with how it was caught and what changed. The write-up needs one real example.

- A test that connects to a dead port failed on my Windows machine. Windows hangs until the connect times out instead of refusing at once, so the code raised a timeout error instead of a connection error. Caught by pytest. Fixed by treating a connect timeout as a connection error, with a new test for it.
- The first mock LLM server only queued 5 connections, so the 25-parallel-calls test failed. Fixed in `tests/mock_llm.py`.
- Generated files came with many comments. Removed them all and added a no-comments rule for later work.
- First real Groq run: the gpt-oss model spent its output budget thinking, so the JSON was cut off. The retry then hit the 8,000 tokens per minute limit, which hid the real cause. Fixed with a finish-reason check, low reasoning effort, fewer excerpts, and the raw reply shown in errors.
- The model said the order-per-second threshold is not in the documents, but it is (10 OPS). Retrieval with 6 excerpts missed the page. Caught by comparing with my own eval scenario.
- A verified quote was attached to a claim it does not support: the "basket orders" item in not_allowed cites a line that only says API orders count as algo orders. Caught by reading the output. `check_quote` proves a quote exists, not that it supports the claim, so the eval needs a claim-support check.
- Eval baseline accuracy was only 0.36. Answers covered static IP, the undertaking, registration and the six-month audit, but missed the risk management system, the 5-year audit trail, 2FA and the 10 OPS value. One search with 6 excerpts cannot cover a broad scenario.
- The unsupported-claim rate of 0.59 was probably too high: the word-overlap check flags honest paraphrases as well as real mismatches such as the basket orders item.
- The model applied "all strategies must run on the broker's servers" (a rule about algo providers and black-box algos) to a broker whose client writes their own Python strategy, and then listed it as a conflict with the static IP undertaking. Caught by reading the answer. Fixed on 11 Dec: the draft prompt now says to apply each rule only to the actor it names, and spells out that the hosting rule covers algo providers and vendors but not a tech-savvy client's own algo (FAQ Q5, doc 12). Not yet checked on Groq.
- Several plan steps and both not-allowed items came back with no citation (for example the capital and margin step). Caught by the unsupported flag. The system marks them as unsupported and does not invent a quote.
- Eval latency of about 45 s included waiting for Groq's token limit. A direct call took 8.5 s. Caught by comparing the two. Fixed: latency now leaves out the pacing wait (about 5 s).
- First version of the budget ledger refused 22 of 25 requests under a budget that should fit about 10, because 25 calls in flight each held their worst-case reservation. Caught by the load test (run 2). Fixed: wait for calls in flight to finish and refuse only if spent plus the worst case is over.
- Ledger total and the sum of per-request costs differed by $0.000009 over 25 requests, because the API rounded each cost to 6 decimals. Caught by the load test. Fixed by rounding to 8 decimals.
- After adding retries, the API test for a model 429 returned 502: the retry worked and then got the mock's plain-text reply. Caught by pytest. Tests that check the first error now build the app without retries.
- Keyword scoring is off in both directions. It is too strict for paraphrases (the documents write "Annexure-IX", the keyword is "annexure 9"; "1 Apr 2026" misses "april") and too loose for common words ("empanel" and "regist" match almost any answer; on the mock, "Offer an empanelled algo provider" counted as covering the empanelment point, and the judge said no). Caught by reading the 20 key points against the documents and by compare_scoring. Real run: keyword_miss_judge_hit=0, keyword_hit_judge_miss=2, both_miss=12, accuracy keyword 0.44 vs judge 0.37 (3 scenarios, draft only). The low accuracy is real omission, not a scoring artifact.
- Chunks were cut from the raw PDF text, so the model saw doc 03 page 3 without the word "wouldn't" and read the rule the wrong way round. Caught by retrieval_recall, which showed which pages the model never saw correctly. Fixed: chunks now use the OCR-repaired text.
- Adding the analyse step and 12 excerpts did not raise accuracy (judge 0.37 before, 0.26 after; keyword 0.44, 0.38, 0.41) and raised hallucination from 0.03 to 0.12. Cause: the 20b analyse step wrote generic queries and retrieval recall fell to 0.05. Caught by compare_scoring and retrieval_recall. Changed: the analyse step gets an outline of the documents and query rules, moved to 120b, and the draft is done per topic. Result on the same 3 scenarios: judge 0.50, keyword 0.60, hallucination 0.02.
- A real eval run on the Groq tier failed for two of three scenarios with `getaddrinfo failed` when my internet dropped. The eval runner did not retry connection errors. Caught by the errors=2 line. Fixed: the eval runner now retries 3 times with backoff, like the API.
- Accuracy of 0.37 (judge) looked like a model problem, but it was mostly retrieval. Of 14 points the judge missed on 3 scenarios, 10 had none of their pages in the prompt, 2 had some, 2 were draft misses (the undertaking and penalty were on a page the model had). Caught by the recall script. Changed: repaired-text chunks, smaller chunks, turn-taking merge, 12 excerpts, coverage prompt.
- The analyse step gave no gain in the first ablation because RRF merged its queries badly, not only because the queries were weak. Caught by running retrieval with ideal queries: 0.51 with RRF, 0.71 with turn taking.
- The 20b judge was too harsh: on the topics-mode answers it gave 0.35 where the 120b judge gave 0.50, saying no to points the answer clearly covers. Caught by reading the compare table. Changed: real numbers use the 120b judge.
- `retrieval_recall.py --answers` on the topics-mode answers gave recall 0.05, but it reads the saved queries as one single-mode list and ignores the topics, so the number is not valid and is not quoted anywhere. Caught because it did not match the 0.50 judge accuracy. The valid offline topics number comes from `--queries ... --mode topics`.
- Doc 11 page 42 para 8.3.2.2(3) says orders below the threshold "would require registration", while para (2) and doc 03 say "wouldn't". Caught while reading retrieval misses, then checked by eye. Not an extraction error. Kept as an open question; the prompt says to name both sides instead of picking one.
- Optimize did not reach quality 0.8 (0.74 on 6 scenarios, 120b on all steps). Accuracy was 0.81 but hallucination was 0.08, so quality = 0.81 x 0.92. The 20b on all steps scored quality 0.26 and was dropped on the screen. Caught by the optimize summary. Next fix: look at which quotes the check step rejects or moves and tighten the draft or check prompt.
- Optimize (6 scenarios, 120b) had hallucination 0.08, which kept quality at 0.74 under the 0.8 bar while accuracy was 0.81. Verbatim quotes always pass the checker (6,429 of 6,429 test spans longer than 20 letters), so the rejected quotes were the model's edits: changed or dropped words, a right sentence cited to the wrong document (doc 11 repeats doc 03), very short phrases, page as a string. Caught by the optimize summary and by testing the checker on real chunk text. Changed: quote repair from the excerpts, page-as-text fix, duplicate quotes counted once, stricter quote rule in the draft prompt. Result after the rerun: not measured cleanly, the 11 Dec rerun hit the daily token limit (see below).
- Fresh-clone check: with no `config/models.yaml`, `GET /v1/usage` returned 500 `config_error`, and a request without a key returned 500 `config_error` like a broken config. Caught by cloning the repo and starting the server with no key. Fixed: the example config is used when `models.yaml` is missing, a missing key is its own error (503 `missing_api_key`), and `/health` never touches the config.
- README compared `reports\answers_groq-gpt-oss-120b_draft.json`, but in topics mode (the default) the file ends in `_topics`, so the command pointed at a file that is never written. Caught by checking every README command against the scripts. Fixed in the README (`--mode single` in the example).
- Optimize rerun on 10 Dec (120b only, 6 scenarios) printed quality 0.27 with errors=3 and took about 45 minutes. The screen on 2 scenarios had been fine (0.46). The cause was not visible because optimize only printed a count. Most likely cause, from the code and the numbers: Groq's free tier gives each model 200,000 tokens per day, one topics-mode answer on the 120b uses about 20,000 tokens, and the morning optimize run had already used about 130,000 on the same model. The 429 said "tokens per day" with a wait of many minutes, but the retry code capped the wait at 30 s and tried 3 times per call, for analyse and each of 6 topic calls, so each failing scenario wasted about 6 minutes before it was scored 0. Caught by the errors=3 line and by reproducing it on the mock server (old code: 240 s of retry and pacing waits for one scenario, new code: 0 s and the real message). Changed: per-scenario error lines and an errors CSV, no retry for daily limits or long waits, errored runs never chosen and never written over a valid selected.yaml, pacer books real tokens. Confirm with the next run: `reports/optimize_errors.csv` shows the exact message.

- The Docker mock profile returned 500 `config_error` after `config/selected.yaml` was committed: the mock API loaded it and found `groq-gpt-oss-120b`, which is not in `config/models.mock.yaml`. Caught while testing the web page against the mock setup. Fixed by pointing `PLAN_SELECTED_FILE` at a file that does not exist (`none`) in the `api-mock` service.
- Optimize rerun on 11 Dec (120b only, 6 scenarios, with quote repair) was cut short by Groq's 200,000 tokens per day limit: scenario 6 failed with a 429 that said tokens per day. The 5 finished scenarios scored 0.71, 0.60, 0.65, 0.83, 0.67, mean about 0.69, which is noise and not better than 0.74. Caught by the new per-scenario error line. This time the fixes worked: no wasted retries on the daily limit, and the errored run did not overwrite `config/selected.yaml`. Lesson: on the free tier one 6-scenario run on the 120b is about all one day allows, so a clean before/after for quote repair needs its own day with no other 120b calls.
- The max cost box on the web page used `step="0.001"`, so the browser silently refused to submit 0.00001 (not a multiple of the step) and nothing happened. Caught by the headless browser test of the 402 case. Fixed with `step="any"`.

- Doc 16 was marked `in_force` in the registry, so the model could cite a tracked-changes draft as a settled rule, and doc 14 footnotes with the old regulation 7 text came into the prompt with nothing to say they were old. Caught while going through the reference guide's document traps. Changed: doc 16 is `uncertain` (lower rank, caveat in every excerpt), docs 13 and 14 have a footnote note, and the prompt has rules for both. Side effect: held-out scenarios hx_pl_electronic_contract_notes and hx_na_dma_cross_trades are built almost only on doc 16 and expect firm plan / not_allowed items, so they may now score lower when the model moves points to open questions. That is the intended behaviour, not a regression.
- Quote repair accepted meaning flips: "unregistered" for "registered", "all" for "only", "may" for "shall" (14 of 15 words matched, and only negation words were guarded). Caught by testing repair on a real sentence during the 12 Dec diagnosis. Fixed: modal and scope words and un-/non- prefix flips block repair.
- Rejected quotes were never saved, so the 0.08 hallucination rate could not be explained from the answers files. Caught when writing diagnose.py. Fixed: answers keep `dropped`.
- A claim whose only quote was rejected still appeared in the plan as a rule (marked unsupported). Caught by reading the pipeline for the diagnosis. Fixed: it moves to open_questions.
- 11 Dec: a Groq run on Qwen (`qwen/qwen3.8-27b`) failed with 429 "Request too large ... output tokens per minute (OTPM): Limit 1000, Requested 1268" and then "Rate limit reached ... OTPM: Limit 1000, Used 667, Requested 475". Groq has a separate output-token limit for this model, and our config asked for 4,096 output tokens per call, so many topic drafts failed and one scenario errored. Caught from the error rows in the optimize/eval output. Fixed by adding `output_tokens_per_minute` to the config, clamping `max_output_tokens` to it, and making the limiter and the eval pacer wait for room in the output budget too.
- 12 Dec, check step removed valid quotes. Real Groq run (120b, 3 scenarios): with check accuracy 0.38, without check 0.42, hallucination 0.01 both. diagnose.py showed 9 quotes removed_by_check that did back their claim, for example "all Algos developed by Algo Providers need to be hosted on the Trading Member's server" removed from "hosting the black-box algorithm on the research analyst's own servers is not allowed". ex2 lost its only not_allowed item and failed not_allowed_present. Cause: the check prompt asked if the quote "directly backs" the claim, and the check model did not know the claim was a prohibition. Fix: careful prompt, "Not allowed:" label, last quote of a not_allowed item kept. Result on the same 3 scenarios: accuracy 0.47, hallucination 0.02, quality 0.46, removed_by_check 1 (was 9), moved 3 (was 7).
- 12 Dec, the model quoted my own system prompt instead of the documents: it cited the hosting rule text written in the draft prompt as if it were a quote from a document. Seen twice in ex2. Caught by check_quote, because that text is not on any page, so the citation was rejected and counted as a hallucination. Nothing invented reached the answer. Lesson: rule text in the prompt should be short and point to the document, so the model copies from the excerpt, not from the instructions.
- 12 Dec, Nxtwave review: when a cost cap or the total budget was hit in the middle of an answer, the API still returned 200 with the remaining topics and the check step silently skipped. The caller could only see it in `status: skipped` inside `usage.models`. Caught by the reviewer. Under a tight total budget the load test answered 8 of 25, and 3 of those 8 were partial. Fixed: `incomplete` and `incomplete_reasons` in every reply, in the client, eval, load test and web page.
- 12 Dec, Nxtwave review: the hallucination rate counted only quotes missing from the page. A claim whose quotes were all rejected or removed by the check step moved to open_questions and did not count, and my notes showed 0.43 to 0.51 unsupported claims next to a hallucination rate of 0.01 to 0.08. Caught by the reviewer. Fixed: the rate counts unbacked claims too, the old number is `quote_rejection_rate`, quality uses the new rate. On ex1 to ex3 the careful-check run goes from hallucination 0.02 to 0.03 and quality 0.46 to 0.45.
- 12 Dec, Nxtwave review: three example models (ollama-llama-3b, claude-haiku, claude-sonnet) had no `tokens_per_minute`, so no token limit applied to them. Caught by the reviewer. Fixed: the field is required and a test checks every example entry.
- 12 Dec, Nxtwave review: the README and write-up gave 0.74 as the optimize result without saying clearly that it was 6 of 20 scenarios, and no real answers were committed. Caught by the reviewer. Fixed: answers for ex1 to ex3 are in `examples/`, and the docs say 0.8 is not met and the 0.74 uses the old rate.

- 13 Dec, Qwen (`qwen/qwen3.8-27b`) topic replies were cut off. Groq gives Qwen 1,000 output tokens a minute, so the config caps `max_output_tokens` at 900, and long topic drafts hit it (`finish_reason=length`). The reply was not complete JSON, so that topic failed. 2 of 3 Qwen answers were incomplete (am_empanelment_iso, am_glide_path_dates), also after a rerun. Caught by the `incomplete` flag (`topics 4-5 failed: error`) and the error note in the answers file, which names the 900 cap. Nothing invented: the topic is dropped and the answer is marked incomplete. Not fixed in code; the same 3 scenarios on the 120b (second account) finished with no incomplete answer. A fix would be fewer excerpts or fewer items per topic for this model.
- 13 Dec, gpt-oss-20b topic replies were not valid JSON (`Expecting ',' delimiter`, with `finish_reason=stop`, so not a length cut). 2 of 6 plan answers stayed incomplete after a rerun (pl_tech_savvy_onboarding, pl_existing_api_broker). Caught by the `incomplete` flag and the `BadModelOutput` note in the answers file. Nothing invented: the topic is dropped and flagged. Not fixed in code; the same 6 scenarios on the 120b (second account) finished with no incomplete answer. A fix would be one retry of that topic call on invalid JSON, or JSON mode where the provider has it.

## Review feedback (Nxtwave, 12 Dec)

| Item | Status |
|---|---|
| 1. Real answers for the 3 example scenarios, with citations | Done: `examples/` (answers, rescore, diagnose) |
| 2. Both rate limits in every model config entry | Done |
| 3. Optimize reaching 0.8 on the full 20-scenario set | Not met. 0.74 on 6 scenarios, old rate. The all-20 report on the 120b is quality 0.65. Free key is about 200,000 tokens a day per model, full set about 400,000 |
| 4. No silent partial plan on a cost cap | Done: `incomplete` + `incomplete_reasons`, 402 when the draft cannot run |
| 5. Hallucination includes unsupported claims, report over all 20 | Rate done. Report covers 20 of 20 on gpt-oss-120b (two free accounts), see Results |

## Next

1. Done 13 Dec: all-20 report on gpt-oss-120b with two free accounts (numbers in Results). Do not claim 0.8 anywhere.
2. Final push before the deadline, Sun 13 Dec 2026, 6 PM IST (aim 3 PM).
3. Optional, if time is left: 5-minute screen recording on the Docker mock profile.

Later, with a paid key or more days:
- Run 10 excerpts per topic on all 20 scenarios; if it holds up, make 10 the default (the 6-scenario run went 0.52 to 0.63).
- A full-set optimize run on one key (`--model` or the config only).
- Retry a topic call once on invalid JSON (20b), and smaller topic replies for Qwen's 1,000 output tokens a minute.
- Improve search for the 5 retrieval misses diagnose found on 12 Dec.
- Held-out set on Groq (10 scenarios).
