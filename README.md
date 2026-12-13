# Compliance Planner

Turns a business scenario about algorithmic trading in India into a compliance plan, backed by citations from SEBI and NSE documents.

Status: all parts of the assignment are built, and I submitted it on 11 Dec 2026. On 12 Dec I fixed how citations are checked and made the check step careful (see Citation rules and diagnosis), then fixed the points from the Nxtwave review (see Review fixes and Example outputs). Everything after the submission is listed in NOTES.md. Write-up: `docs/writeup.pdf`.

## Setup

Python 3.11 or newer.

    py -3.11 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements-dev.txt
    pip install -e client

`requirements-dev.txt` installs `requirements.txt` plus pytest. `requirements.txt` pins the exact versions I tested with (direct dependencies only). A fresh clone works with no key: `python scripts/ingest.py`, `pytest -q`, then `uvicorn app.api:app` and open http://localhost:8000/health.

## Preparing the documents

The source documents live in `data/documents`. Run

    python scripts/ingest.py

to write page-level text and search chunks to `data/processed`. Chunks are 800 characters with 150 overlap (2146 chunks), cut from the OCR-repaired text described below. Every chunk keeps its document id and PDF page number so answers can cite them.

Some phrases in the PDFs are pasted in as small images, so the text extractor skips them. `data/page_fixes.json` holds page text recovered from those images with OCR. The corpus keeps both the original text and the repaired text, and a quote counts as found if it appears in either one.

## Which document wins

data/registry.json records every document's date, authority and status, and how the documents relate (amends, replaces, clarifies). Where two documents disagree, the later amending document wins, SEBI ranks above NSE, and NSE circulars win over the FAQ. Doc 16 is marked `uncertain`, see Tricky documents.

## Checking citations

Every quote in an answer is checked against the text of the cited page (`app/verify.py`). A quote that is not on the page is dropped and counted, and one found on a different page of the same document gets its page corrected.

## Evaluation scenarios

`eval/scenarios.jsonl` holds test scenarios, each with the key points a correct answer must contain and the expected citations. `tests/test_eval_citations.py` checks that every expected quote really appears on the cited page.

## Running the tests

With the venv active, from the repo root:

    pip install -r requirements-dev.txt
    pip install -e client
    python scripts/ingest.py
    pytest -q

Expected: `842 passed`. The full run takes about 8 to 10 minutes on a fresh venv on my Windows laptop (a faster machine can be quicker). No key and no internet are needed, every model call goes to the mock server.

`pip install -e client` installs the Python client in editable mode, so the client tests use the code in `client/`.

## Searching the documents

`app/retrieve.py` is a BM25 search I wrote by hand. It gives each chunk a score based on the query words it contains. Rare words count more, and very long chunks are damped. Then the score is multiplied by a factor from `data/registry.json`: in force 1.0, partly amended 0.9, uncertain 0.6, superseded 0.3. Old documents go down the list but are not deleted. Each hit also lists the newer documents that amend or replace it (`changed_by`).

## Model configuration

Models are listed in a YAML file. Copy `config/models.example.yaml` to `config/models.yaml` and edit it. If `config/models.yaml` does not exist and `PLAN_MODELS_FILE` is not set, the API and scripts use `config/models.example.yaml`. Each model has `id`, `api` (`openai` for Groq, Ollama or any OpenAI-style server, `anthropic` for Claude), `base_url`, `api_key_env`, `model`, `price_per_million_tokens` and `limits`. `limits` must have both `requests_per_minute` and `tokens_per_minute`. The keys are not in the file. `api_key_env` is only the name of an environment variable. In PowerShell:

    $env:GROQ_API_KEY = "your-key"

You can also copy `.env.example` to `.env` (it is git-ignored). A wrong config gives an error that names the model and the field. Ollama needs no key, so leave `api_key_env: ""`.

## Calling models

`app/llm.py` has one adapter for each API format. `build_adapter(cfg)` picks the right one. `complete(system, user)` and `await acomplete(system, user)` return the text, token counts, cost in USD and latency. Errors are typed (`LLMRateLimited`, `LLMTimeout`, `LLMAuthError`, `LLMServerError`, `LLMConnectionError`). The adapters do not retry. Retries live in `app/retry.py` (see the rate limits section).

`tests/mock_llm.py` is a fake LLM server for both formats, so tests cost nothing. To run it alone: `python -m tests.mock_llm --port 8099`.

## Plan endpoint

`POST /v1/plan` takes a business scenario and returns a plan, a not-allowed list, open questions and usage.

How it works in short: the scenario is searched in the documents (BM25, with old documents ranked lower), the best excerpts go into a prompt together with today's date and each document's status, and the model answers in JSON. The full chain (analyse, draft per topic, check) is in "How a plan is made" and "Per-topic drafting" below. Every quote is then checked against the cited page. A quote on the wrong page gets the right page, and a quote that is not in the documents is dropped. A plan step or not-allowed item left with no verified citation is moved to `open_questions` with a "Not confirmed" note.

Setup (PowerShell, repo root, venv active):

```powershell
pip install -r requirements.txt
Copy-Item config\models.example.yaml config\models.yaml
$env:GROQ_API_KEY = "your key"
uvicorn app.api:app --port 8000
```

The model comes from `config/models.yaml`. Pick it with `$env:PLAN_MODEL = "groq-gpt-oss-20b"` (default `groq-gpt-oss-120b`), and use another file with `$env:PLAN_MODELS_FILE`. The number of excerpts is 12, or set `$env:PLAN_TOP_K`.

Call it:

```powershell
$body = @{ scenario = "A stockbroker wants to let retail clients run their own Python strategies through its API. What must it do?"; max_cost_usd = 0.05 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8000/v1/plan -ContentType "application/json" -Body $body | ConvertTo-Json -Depth 10
```

To try one scenario without the server:

```powershell
python scripts\run_plan.py "A broker wants to give static IPs to all retail clients" --model groq-gpt-oss-20b --top-k 4
```

The reply also has `incomplete` and `incomplete_reasons`. They are `false` and `[]` when every step ran (see Review fixes).

Errors look like `{"error": {"type": "...", "message": "..."}}`: 422 bad input, 402 `max_cost_usd` too small for the prompt, 429 model rate limited, 502 model failed or bad JSON, 503 `missing_api_key` (the key for a model is not set), 504 model timeout, 500 bad config or anything else.

`GET /health` returns `{"status": "ok"}`. It never loads the config or calls a model, so it works with no key. `GET /v1/usage` also works with no key. When the model's reply is not valid JSON, the message shows the finish reason and the first 300 characters of the reply. If the reply was cut off by the output limit, it is not retried and the message says to raise `max_output_tokens`.

### Groq free tier notes

The Groq free tier allows 8,000 tokens per minute per model, and a request counts its prompt plus `max_output_tokens`. A 6-excerpt prompt is about 2,200 to 2,500 tokens (my rough count, 4 characters per token), so it fits with the 4,096 output reserve. With 10 of the old 1400-character excerpts it was about 3,700 and the retry went over the limit. Chunks are now 800 characters, so 12 excerpts is about 3,200 tokens at worst, which still fits.

The gpt-oss models think before they answer, and the thinking uses output tokens. With a 2,048 limit the JSON came back cut off or empty. The config now sets `reasoning_effort: low` for gpt-oss (Groq accepts low, medium, high) and `none` for Qwen, and `max_output_tokens: 4096`. `tokens_per_minute` in the config is used by the rate limiter and by the eval runner's pacing.
## Evaluation

`eval/scenarios.jsonl` has 20 scenarios: 7 normal plans, 4 where something is not allowed, 4 that the documents don't settle, and 5 where an older document was amended or replaced. Each one lists the key points a good answer must contain (with a few keywords per point), the citations a good answer would use, and flags saying whether the answer must have a not-allowed list or open questions. Every expected quote is checked against the documents by `tests/test_eval_citations.py`.

Run the eval against one model from `config/models.yaml`:

```powershell
python scripts\run_eval.py --model groq-gpt-oss-120b
```

It prints one line per scenario, then a summary, and writes `reports\eval_<draft model>_<steps>_topics.csv` with one row per scenario (no `_topics` in single mode), plus `..._summary.csv` and `answers_<draft model>_<steps>_topics.json`.

What the numbers mean:

- **accuracy**: for each scenario, the share of key points found in the answer plus the category checks that passed (not-allowed list present, open questions present, and for amended scenarios a citation of the document that is in force). A key point counts when all its keywords appear in the answer text. The overall number is the average; a scenario that errored counts as 0.
- **hallucination_rate**: (rejected quotes + unbacked claims) / (all quotes + all claims). A quote is rejected when it is not on the cited page. A claim is unbacked when no checked quote is left for it. Since 12 Dec; see Review fixes.
- **quote_rejection_rate**: the old hallucination rate, rejected quotes divided by all quotes the model wrote. The verified and fixed (wrong page) counts are printed next to it.
- **unsupported_claim_rate** (word overlap, not the headline number): plan steps and not-allowed items with no citation that backs them, divided by all of them. A verified quote can still be about something else, so each quote is compared with its claim: it must share at least 20% of the claim's words (rare words count more), and one of the claim's two rarest words must be in the quote. `--judge MODEL_ID` asks a model instead (costs tokens, off by default).
- **cost**: total and per answer in USD, from the token counts and the list prices in the config.
- **latency**: mean and p95 in milliseconds over the answers that worked.

Running only a few scenarios (useful on the Groq free tier):

```powershell
python scripts\run_eval.py --model groq-gpt-oss-120b --limit 3
python scripts\run_eval.py --model groq-gpt-oss-120b --ids am_market_orders_nnf,un_third_party_developer
```

Groq's free tier allows 8,000 tokens per minute per model, and it counts the reserved output (prompt plus `max_output_tokens`, about 6,400 tokens per call). The runner keeps a 60-second window of tokens used and waits before the next call, so a full run in single mode takes about one minute per scenario (topics mode, the default, about 3 minutes). The limit comes from `limits.tokens_per_minute` in the config. `--tokens-per-minute N` overrides it (0 turns pacing off), and `--delay-s` adds a fixed pause between calls. A call that fails with a connection error, timeout, 429 or 5xx is tried 3 times with backoff, like the API does. If it still fails (or the JSON is bad), the scenario is written as an error row that counts as accuracy 0, and the run carries on.

## Python client

`client/` is a small package so other code can call the API without knowing the server. Install it from the repo root with the venv active:

```powershell
pip install ./client
```

Sync:

```python
from planner_client import PlanClient

with PlanClient("http://localhost:8000") as client:
    result = client.plan("A fintech app wants to place orders for its users with one shared API key. Is this allowed?", max_cost_usd=0.05)
print(result.plan[0].step, result.plan[0].citations[0].document, result.usage.cost_usd)
```

Async:

```python
from planner_client import AsyncPlanClient

async with AsyncPlanClient("http://localhost:8000") as client:
    result = await client.plan("...")
```

The reply comes back as dataclasses: `PlanResponse` with `plan`, `not_allowed`, `open_questions`, `usage` and `citation_counts`.

Errors all inherit from `PlanError` and carry `status`, `error_type` and `message`: `InvalidRequest` (422), `BudgetExceeded` (402), `RateLimited` (429, with `retry_after`), `PlanTimeout` (504 or no reply in time), `ServerError` (500, 502), `PlanConnectionError` (server not reachable).

Retries: by default 2 more tries for 429, 502, 504, timeouts and connection errors. The wait doubles each time with some random jitter, and a 429 waits the `Retry-After` the server sends. 402, 422 and 500 are never retried because the same request would fail the same way.

Try it against the running server:

```powershell
python client\examples\try_plan.py
python client\examples\try_plan.py --async
```

Tests: `pytest client/tests` (no server or key needed). `tests/test_client_against_api.py` also runs the client against the real app with the mock LLM.

## How a plan is made (three steps)

Each request runs up to three model steps:

1. **analyse**: a call reads the scenario, today's date and a short outline of the documents, and returns up to 6 topics with 1 or 2 search queries each (see Per-topic drafting). If the reply is broken or the call fails, the pipeline just searches with the scenario text and notes `analyse=fallback`.
2. **draft**: in topics mode (the default) each topic gets its own search and draft call, see Per-topic drafting. In single mode the scenario plus every query goes through the BM25 retriever. The lists are merged by taking turns (best hit of each query, then the second best, and so on), with at most 5 excerpts per document and 12 in total (`PLAN_TOP_K` changes it). This used to be reciprocal rank fusion, see Retrieval recall for why it changed. The model writes the plan from these excerpts and must cover each topic or put it in open questions. Every quote is checked with `check_quote` as before.
3. **check**: a small call sees only the claims and their verified quotes and removes a quote only if it is clearly about something else or contradicts its claim (see Citation rules and diagnosis). A plan step with no quote left moves to open questions. If the call fails the draft is kept and the step is marked `skipped`.

### Picking a model per step

`config/models.yaml` can have a `steps` section. Any step not listed uses `PLAN_MODEL` (default `groq-gpt-oss-120b`).

```yaml
steps:
  analyse: groq-gpt-oss-120b
  draft: groq-gpt-oss-120b
  check: groq-gpt-oss-20b
```

`config/selected.yaml` (written later by `optimize`, path can be changed with `PLAN_SELECTED_FILE`) has the same `steps:` shape and wins over `models.yaml`. Passing `--model X` to the scripts runs every step on X.

### Turning steps off

`--steps draft` on `scripts/run_plan.py` and `scripts/run_eval.py` (or `PLAN_STEPS=draft`) runs only the draft step, which is the old pipeline. `draft` must always be included. Default is `analyse,draft,check`.

```powershell
python scripts\run_eval.py --limit 3 --steps draft
python scripts\run_eval.py --limit 3
```

### Usage and budget

`usage` in the reply has the totals for all steps, and `usage.models` has one entry per step with its model, status (`ok`, `fallback`, `skipped`), tokens, cost and latency. `max_cost_usd` covers the whole chain: before each call the worst-case cost (prompt plus max output) is added to what was already spent. If the draft would not fit the request fails with 402. If analyse or check would not fit, that step is skipped instead.

`citation_counts` now also has `removed`: verified quotes the check step took off because they did not support their claim.

### Run time on the Groq free tier

Groq counts prompt plus reserved output tokens, 8,000 per minute per model. The eval runner keeps a separate token budget per model. In topics mode (the default) a scenario takes about 3 minutes, so `--limit 3` takes about 10 minutes and all 20 take a bit over an hour. Single mode is about a minute per scenario.

## Run with Docker

You need Docker Desktop running. Put your Groq key in a `.env` file in the repo root:

```
GROQ_API_KEY=your-key-here
```

Then start the API:

```
docker compose up --build
```

The image installs the requirements and runs `scripts/ingest.py` while it builds, so the processed documents are inside the image. The `.env` file is never copied into the image. Compose reads it and passes the key in as an environment variable when the container starts.

The API is on http://localhost:8000. Try it from another PowerShell window:

```
Invoke-RestMethod -Method Post -Uri http://localhost:8000/v1/plan -ContentType "application/json" -Body '{"scenario": "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?"}'
```

By default it uses `config/models.example.yaml` and the model `groq-gpt-oss-120b`. To use your own file, put it at `config/models.yaml` and add `PLAN_MODELS_FILE=config/models.yaml` (and `PLAN_MODEL=<id>` if you want another model) to `.env`. The `config` folder is mounted into the container, so a restart is enough, no rebuild. For Ollama inside Docker, use `http://host.docker.internal:11434/v1` as the base_url, because `localhost` inside the container is the container itself.

### Without any key (mock profile)

```
docker compose --profile mock up --build
```

This also starts a second API on http://localhost:8001 that talks to a fake LLM server (`tests/mock_llm.py`) instead of Groq. It costs nothing and is handy for checking the setup and for load tests. The fake server shares the network of `api-mock`, so the API reaches it at `127.0.0.1:8099` (see `config/models.mock.yaml`).

`docker compose ps` shows `healthy` once `GET /health` answers. Stop everything with `docker compose down`. See logs with `docker compose logs -f api`.

## Rate limits, retries, fallback and cost caps

Every model has its own limiter. It counts requests and tokens in the last 60 seconds and waits before a call that would go over `requests_per_minute` or `tokens_per_minute` from the config. A call counts its prompt plus `max_output_tokens`, the same way Groq checks it.

A failed call (429, 5xx, timeout, connection error) is tried 3 times with exponential backoff and jitter. If the provider says how long to wait (Retry-After or Groq's "try again in 7.6s"), that wait is used. If a model still fails, the pipeline uses the `fallback` model set for it in the config.

Cost caps come from environment variables:

- `TOTAL_BUDGET_USD`: total spend for the running server. Each call reserves its worst-case cost first, so spend never goes over, even with many requests at once. When it is used up the API returns 402 `budget_exceeded`.
- `PER_REQUEST_CAP_USD`: the most one request may cost. A request can ask for less with `max_cost_usd`.

`GET /v1/usage` shows the spend so far and the highest requests and tokens per minute seen for each model. Error replies include `cost_usd` when the request already spent something.

Load test (mock models, no key needed, about 3 minutes):

    python scripts/load_test.py

It sends 25 parallel requests three times (topics mode, so 4 model calls per request: analyse, 2 topic drafts, check): normal limits, a tight total budget, and a draft model that only returns 429s, timeouts and 500s. My run: 25 of 25 answered within limits, the ledger matched the sum of request costs exactly, the tight budget was never passed (7 answered, 18 got a clean 402), and the fallback model answered all 25 in the third run.

### Output tokens per minute (Qwen on Groq)

On Groq the Qwen model has a second limit: about 1,000 output tokens per minute. A single call that asks for more than that (`max_output_tokens: 4096`) is refused with a 429 "Request too large". So a model can now set `output_tokens_per_minute` under `limits`:

```yaml
limits: {requests_per_minute: 30, tokens_per_minute: 8000, output_tokens_per_minute: 1000, max_output_tokens: 900}
```

If `max_output_tokens` is bigger than `output_tokens_per_minute`, the config loader lowers it to the limit, because one call can never ask for more than the whole minute allows. The example config uses 900 for Qwen to leave a little room. The limiter in the API and the pacer in the eval runner both count the requested output tokens in the same 60-second window and wait before a call that would go over. After the call they swap the reservation for the real output count. With 900 per call, Qwen runs about one draft per minute, so a topics-mode scenario on Qwen is slow, and long drafts can get cut off at 900 tokens.

## Checking the scoring

The eval checks each key point with keywords. That is fast and free, but it can miss an answer that says the same thing in other words, and it can pass an answer that only uses a common word like "registered".

Every eval run now also saves the full answers to `reports/answers_<model>_<steps>.json`, so I can score them again without asking the model again.

    python scripts\run_eval.py --model groq-gpt-oss-120b --limit 3 --steps draft --mode single
    python scripts\compare_scoring.py --answers reports\answers_groq-gpt-oss-120b_draft.json --judge groq-gpt-oss-120b

`compare_scoring.py` asks a small judge model, for each key point, "does the answer cover this point, yes or no", and prints a table of keyword result vs judge result, how often they disagree, and the accuracy under each method. Judge calls are paced, retried, capped by `--max-judge-usd` (default 0.05) and their cost is shown on its own.

The eval can also use the judge with `--points`:

- `keyword` (default): keywords only. Free and repeatable.
- `either`: a keyword hit counts. On a miss the judge decides. Fewer judge calls.
- `judge`: the judge decides every point, and keywords are used only if the judge call fails. Most honest, most calls.

### Quality

    quality = accuracy x (1 - hallucination_rate)

One number that is high only when the answer covers the key points and its quotes and claims are backed. Since 12 Dec it uses the new hallucination rate, so it is lower than older runs for the same answers. An answer with good coverage but invented quotes gets pulled down. The eval prints it next to accuracy, writes it per scenario in the CSV, and writes the totals to `reports/eval_<model>_<steps>_summary.csv`. The optimizer tries to get the highest quality within the budget.

## Retrieval recall

The model can only cover a rule if retrieval puts that rule's page in the prompt. `scripts/retrieval_recall.py` checks this without calling any model.

`eval/point_pages.json` lists, for every key point in `eval/scenarios.jsonl`, the pages it rests on (only pages the scenario already cites). The script runs the real search on each scenario and marks each key point:

- `full`: the expected quote from every needed page is in the excerpts
- `part`: only some pages are there
- `none`: none are there

```powershell
python scripts\retrieval_recall.py
python scripts\retrieval_recall.py --top-k 8 --limit 3
python scripts\retrieval_recall.py --limit 3 --queries eval\queries\outline_ex1-3.json --mode topics
```

`--queries` takes a file of hand-written topics and queries, and `--mode` searches them as one list or per topic. `--answers` reuses the queries saved in an answers file (single mode only, so it does not give a real number for a topics run). `--compare` takes a `compare_scoring.py` CSV and says, for every point the answer missed, whether it was a retrieval miss (page never sent) or a draft miss (page sent, model left it out). The table is written to `reports/recall_k<top_k>.csv`.

What changed after measuring it:

- Chunks are made from the OCR-repaired text and are 800 characters (150 overlap) instead of 1400.
- Several searches are merged by taking turns instead of RRF, at most 5 chunks per document.
- Default `PLAN_TOP_K` is 12.

| Setup | Recall (all 20 scenarios) |
|---|---|
| Old retrieval, scenario text only, 8 excerpts | 0.44 |
| New retrieval, scenario text only, 12 excerpts | 0.50 |
| New retrieval, scenario plus 8 good queries, 12 excerpts | 0.71 |

The last row uses the key points as queries, so it is the best case for the analyse step, not a real run.

`AS_OF_DATE` (for example `2026-12-09`) sets the date written into every prompt. Empty means today.

## Per-topic drafting

The analyse step gets a short outline of the 16 documents (id, date, title, status and a few topic phrases taken word for word from each document, in `data/outline.json`). It returns up to 6 topics, each with 1 or 2 search queries in the documents' own words. A test checks every phrase in the outline against its document, so the outline never names something that is not there.

There are two ways to draft, chosen with `PLAN_MODE` or `--mode`:

- `single`: all queries go into one search, 12 excerpts, one draft call.
- `topics`: each topic gets its own search (5 excerpts, no excerpt used twice) and its own small draft call. The answers are merged and repeated items are dropped. Then the quote check and the optional check step run as before.

The default is `topics`, because it won on my first real run (below). Set `PLAN_MODE=single` for the old one-call draft. Topics mode only works with the analyse step; without it the draft falls back to single.

In topics mode every call goes through the same limiter, retries, fallback and budget ledger. If the per-request cap is hit halfway, the remaining topics are skipped and the reply has what was already drafted. `usage.models` shows one entry per call (`analyse`, `draft 1`, `draft 2`, ...).

```powershell
python scripts\run_plan.py "A stockbroker wants to let its retail clients run their own Python strategies through its trading API. What must it do?" --steps analyse,draft --mode topics
python scripts\run_eval.py --limit 3 --steps analyse,draft --mode topics
```

My results on the first 3 scenarios (gpt-oss-120b for analyse and draft):

| Setup | Keyword acc | Judge acc (120b) | Hallucination | Cost per answer |
|---|---|---|---|---|
| Draft only | 0.44 | 0.37 (20b judge) | 0.03 | not recorded |
| Analyse (20b, no outline) and draft | 0.41 | 0.26 (20b judge) | 0.12 | not recorded |
| Analyse with outline, topics mode | 0.60 | 0.50 | 0.02 | $0.008 |

In the topics run, `either` scoring gave 0.65, quality (judge) was 0.49, 100 quotes were verified and 2 rejected, and the unsupported-claim rate was 0.51. The 20b judge gave the same answers only 0.35, it says no to points that are clearly there, so I use the 120b judge for real numbers.

Topics mode makes about 8 calls per answer instead of 2 or 3, so it costs about 4 times as much. The model time is about 30 s per answer, but on Groq's free tier (8,000 tokens per minute) the runner also waits about 557 s for every 3 scenarios, which is not counted in latency.

## Tricky documents

Three documents need extra care, and `data/registry.json` says so.

- Doc 16 (SEBI trading software chapter) is a tracked-changes copy. Old and new text are mixed, so it is not clear what is in force. Its status is `uncertain`: it ranks a bit lower in search (0.6) and every excerpt from it says so. The prompt says to cite it only with "status uncertain", and to turn a point into an open question when doc 16 is the only source.
- Docs 13 and 14 (RA regulations) have footnotes that quote the old text of a rule ("Prior to its substitution, regulation 7 read as under ..."). Both have a `note` in the registry that goes into the excerpt header, and the prompt says never to cite old footnote text as the current rule. Doc 13 is superseded by doc 14.
- Hosting: all strategies, also those of empanelled algo providers, must run on the broker's servers (doc 05 para 14, doc 11 para 8.4.8.16). The only exception is a tech-savvy client who writes their own algo and hosts it at their end with a static IP (FAQ Q5, doc 12). The prompt says to apply each rule only to the actor it names.

These are prompt rules, so they guide the model but do not force it. `tests/test_doc_handling.py` checks that the notes and rules reach the prompt and that every passage named above is real text in the documents.

## Choosing models (optimize)

```powershell
python scripts\optimize.py --eval eval\scenarios.jsonl --min-quality 0.8 --budget-usd 5
```

It tries the models in `config/models.yaml` on the pipeline steps (analyse, draft, check) and writes two files:

- `config/selected.yaml`: the chosen model for each step. The API, `run_plan.py` and `run_eval.py` read it, and it wins over `steps:` in the models file. It also notes the quality, cost and whether the bar was met.
- `reports/optimize.csv`: one row for every combination tried at every stage, with accuracy, hallucination rate, quality, cost per answer, p50 and p95 latency, money spent, outcome and the reason it was dropped.

Trying every combination costs too much (6 models and 3 steps is 216 combinations), so the search goes in stages:

1. Skip models whose key is not set (for example `ANTHROPIC_API_KEY`). This costs nothing.
2. Screen: each model runs every step on a small set of scenarios (`--screen-size`, default 4, one per category). Models with errors, or with quality below min quality minus 0.15 (`--slack`, because 4 scenarios are noisy), are dropped.
3. Mix: each kept model that beat the cheapest kept model is tried on draft, with the cheapest kept model doing analyse and check.
4. Full: the kept candidates run on the whole set (`--limit` to cut it), cheapest first, at most 3 (`--finalists`). Answers from the screen are reused. The first one that reaches min quality wins, and the more expensive ones are not run.
5. If none reaches the bar, the best quality is chosen, the command says so, and `selected.yaml` has `met_min_quality: false`.

Quality is accuracy x (1 - hallucination rate). Key points are scored with `either` (keyword first, the judge model only on a keyword miss). The judge is `--judge`, default `PLAN_MODEL`. Cost uses the list prices in the config, so the cheapest choice is real even on free keys.

Money: one budget ledger covers the whole search, judge calls included. Every call reserves its worst-case cost first, so the search never spends more than `--budget-usd`. Before a full run it estimates the cost from the screen and skips the run if it does not fit. If the budget runs out in the middle, the search stops, that row says `stopped`, and the best finished candidate is chosen. The CSV is saved after every run, so stopping with Ctrl+C keeps what was done.

Dry run with no key and no tokens:

```powershell
python scripts\optimize.py --dry-run --min-quality 0.1
```

It points every model at a fake model server with the same prices and writes `reports/optimize_dry_run.csv` and `reports/selected_dry_run.yaml`. It never touches `config/selected.yaml`. All fake models give the same answer, so the cheapest one wins.

On the Groq free tier one topics-mode answer uses about 19,000 tokens, and each model allows 8,000 tokens a minute and about 200,000 a day, so I run a small search:

```powershell
python scripts\optimize.py --models groq-gpt-oss-120b,groq-gpt-oss-20b --screen-size 2 --limit 6 --finalists 2 --budget-usd 1
```

Run it outside Docker, because Docker mounts `config` read-only.

My result (10 Dec, Groq free, 120b and 20b, 6 scenarios, budget $1, spent $0.08): the 20b on every step got quality 0.26 and was dropped on the screen. The 120b on every step got accuracy 0.81 but hallucination 0.08, so quality 0.74, at $0.0096 per answer. That is below the 0.8 target, so `config/selected.yaml` says `met_min_quality: false`. No free model reached 0.8, and 6 scenarios is a small sample. This is the official result and the committed `config/selected.yaml`. It covers 6 of the 20 scenarios and uses the old hallucination rate (rejected quotes only), so it is not a full-set result and the 0.8 target is not met. A full 20-scenario run on the 120b needs about 400,000 tokens, about two days of the free key. Models are set by config only, so with a paid key the same command runs the full set in one go.

Screen on 11 Dec (Groq free): the 20b scored quality 0.33 and the Qwen model about 0.5, so the 120b is still the only model near the 0.8 target. Some Qwen calls in that run hit Groq's output token limit (see Output tokens per minute), so a clean Qwen rerun is still pending.

A new 6-scenario optimize run with the 12 Dec citation fixes and the careful check step is planned for 13 Dec (pending). Until it finishes cleanly, the 10 Dec result above stays official.

Rerun with quote repair (11 Dec, 120b only, 6 scenarios): it was cut short by Groq's limit of 200,000 tokens per day for the 120b. Scenario 6 failed with a 429. The 5 scenarios that finished scored 0.71, 0.60, 0.65, 0.83 and 0.67, mean about 0.69. That is noisy and not better than 0.74, so I kept the 10 Dec result. Optimize did what it should: a run with errors does not overwrite a valid `selected.yaml`, so the file was left as it was.

### When optimize says errors=N

Optimize now prints one line per scenario while it runs, and the real error for any scenario that fails:

```
  ex3_unregistered_fintech_shared_key: ERROR LLMRateLimited: 429 rate limited: ... tokens per day (TPD): Limit 200000, Used 199500 ...
    draft 1 failed: LLMRateLimited: 429 rate limited: ...
    draft 2 skipped: skipped: daily limit reached
```

The same details go to `reports/optimize_errors.csv` (candidate, stage, scenario, error type, message, which step failed). `reports/optimize.csv` has two new columns, `tokens` and `failed_scenarios`.

Rules I added after a run where 3 of 6 scenarios failed:

- A run with failed scenarios gets outcome `errors` and is never chosen over a run without errors.
- If the best run still has errors, `config/selected.yaml` is not overwritten when a valid one already exists. If none exists it is written with `errors: N` and a warning.
- Failed scenarios are run again in the full stage instead of being reused from the screen.
- A 429 that says "per day" (Groq's daily token limit) is not retried and stops the search, because waiting 30 s cannot fix it. A 429 that asks to wait more than 30 s is not retried either.
- At the end optimize prints the tokens used per model. On the Groq free tier each model has 200,000 tokens per day, and one topics-mode answer with the 120b on every step uses about 20,000, so one optimize run of 6 scenarios uses most of a day.

## Quote repair

Every citation is still checked by `check_quote`: the quote must be on the cited page. What changed is what happens when the model's quote is a little off.

The model often copies a quote almost right: one word changed or dropped, the right sentence from the wrong document, a 3-word phrase, or the page written as "2" instead of 2. Before, all of these were thrown away and counted as hallucinations.

Now, when a quote fails, `app/quotefix.py` looks for it in the excerpts that were sent to the model:

- at least 85% of the quote's words must match one place in one excerpt, in order
- the matched text can't be much longer than the quote
- the words "not", "no", "never" and similar must match exactly, so a flipped rule is never repaired
- a very short quote is widened to its full sentence

If it finds a match, the citation gets the real text from the document, with that excerpt's document and page, and `check_quote` has to pass again. If not, the citation is rejected like before. So the answer still only shows text that is really in the documents, and the check step still decides if the quote backs the claim.

The eval now shows `repaired` next to `verified`, `fixed` and `rejected`. Rejected quotes count in the hallucination rate.

The draft prompt also asks for quotes taken from one excerpt, 6 to 25 words, with no "..." and no changed words.

Try it without any key:

```
python scripts\quote_repair_demo.py
```

It sends 8 made-up citations (exact, one word dropped, wrong document, page as text, too short, "not" added, two sentences joined, invented) through the pipeline on the fake model server. Old check: 7 of 8 rejected. New check: 3 of 8 rejected (the "not", joined and invented ones), and 0 citations in the answer fail `check_quote`.

`reports\optimize.csv` now also has `repaired` and `rejected` columns for each candidate.

## Web page

The API also serves a small web page at http://localhost:8000/ (or http://localhost:8001/ for the Docker mock profile). It is three plain files in `app/static/` (`index.html`, `style.css`, `app.js`) with no framework, no build step and nothing loaded from the internet, so it works offline.

The page has a top bar with the name, a short note that answers come only from the provided documents, and a link to the API docs. The browser tab shows a small icon (`app/static/favicon.svg`).

On the left is the input panel. Type a scenario or click one of the three examples (taken from `eval/scenarios.jsonl`), then press Make plan or Ctrl+Enter. On a desktop screen this panel stays in place while you scroll the results. On a phone it sits above them.

The page calls `POST /v1/plan` and shows:

- the plan as numbered steps, each with its quotes. Under each quote are two tags, the document and the page, and a Copy button that copies the quote with its source
- what is not allowed, with the alternative, in a box with a rust-coloured left border so it stands out
- open questions
- usage: cost, time, tokens and citation counts. The table with one row per model call is folded under "Model calls" and opens on click

A step with no verified quote shows "No verified citation". Max cost is optional and is sent as `max_cost_usd`. Copy as JSON copies the raw reply.

Errors show a short title and what to do: a missing key names the variable to set, 402 says to raise the max cost, 429 says how long to wait, and a dead server says to start it. Model text is always shown with `textContent`, never as HTML.

Run it locally:

```
uvicorn app.api:app --port 8000
```

then open http://localhost:8000/ in a browser.

## Held-out eval set

`eval/heldout.jsonl` has 10 extra scenarios (ids start with `hx_`) that I wrote after the pipeline was built and never tuned against. They use other topics and other documents than the 20 dev scenarios: client API terms (Annexure 9), pre-trade risk checks, electronic contract notes, internet trading, DMA, research analyst trading and fee rules, the September 2025 corrigendum to the algo provider undertaking, and the 2026 NNF circular's audit rule for ASPs.

| Category | Count |
|---|---|
| plan | 4 |
| not_allowed | 2 |
| unsettled | 2 |
| amended | 2 |

Every expected quote passes `check_quote` (`pytest tests\test_heldout.py`).

Run it the same way as the dev set, with `--scenarios` and an `--out` name so the dev report is not overwritten. One topics-mode answer uses about 20,000 tokens on gpt-oss-120b, so 10 scenarios is about Groq's free daily limit. I run it in two halves on different days:

```powershell
python scripts\run_eval.py --scenarios eval\heldout.jsonl --ids hx_pl_client_api_terms,hx_pl_algo_pretrade_checks,hx_pl_electronic_contract_notes,hx_pl_internet_trading,hx_na_dma_cross_trades --out reports\eval_heldout_part1.csv
python scripts\run_eval.py --scenarios eval\heldout.jsonl --ids hx_na_ra_trading_own_reco,hx_un_generic_algo_registration,hx_un_ra_advance_fee,hx_am_algo_provider_undertaking,hx_am_asp_periodic_audit --out reports\eval_heldout_part2.csv
```

Retrieval recall without any model:

```powershell
python scripts\retrieval_recall.py --scenarios eval\heldout.jsonl --point-pages eval\heldout_point_pages.json
```

Scenario-only recall is 0.58 on the held-out set and 0.50 on the dev set (top_k 12). The held-out set has not been run on Groq yet (pending).


## Citation rules and diagnosis

The draft model cites an excerpt by number. The code takes the document and page from that excerpt and checks the quote. If the quote is on another page that was sent, it is moved there. Quote repair fixes small copy mistakes but never a change to words like not, may, only, all or unless.

A plan or not_allowed item with no valid quote left is moved to open_questions with the note "Not confirmed". Every rejected quote is saved in reports\answers_*.json under dropped. To see them, and which missed points were retrieval or draft misses:

    python scripts\diagnose.py reports\answers_groq-gpt-oss-120b_analyse-draft-check_topics.json

The check step is careful now. It drops a quote only when the quote is about something clearly different or contradicts the claim, and keeps it when unsure. A quote that states the rule behind the claim counts, even in opposite wording (for example "only through the broker's server" backs "not on your own server"). Not-allowed claims are shown to the check model as "Not allowed: ...", and the last quote of a not-allowed item is never dropped, because it already passed `check_quote` and losing a real prohibition is worse than keeping a warning.

My 12 Dec runs on the same 3 hard dev scenarios (ex1 to ex3, gpt-oss-120b, topics mode, keyword scoring):

| Run | Accuracy | Hallucination | Quality | Removed by check | Moved to open questions | Cost per answer |
|---|---|---|---|---|---|---|
| Three steps, old check | 0.38 | 0.01 | 0.38 | 9 | 7 | $0.0082 |
| Analyse and draft only (no check) | 0.42 | 0.01 | 0.42 | - | - | $0.0075 |
| Three steps, careful check | 0.47 | 0.02 | 0.46 | 1 | 3 | $0.0088 |

The hallucination column here is the old rate (rejected quotes only). With the new rate the careful-check run has hallucination 0.03 and quality 0.45 (see Example outputs). In the careful-check run 88 quotes were verified, 3 repaired and 2 rejected. Three scenarios is a small and noisy set: ex1 scored 0.14, 0.43 and 0.14 in the three runs. `diagnose.py` on the last run found 5 retrieval misses, 4 draft misses and 3 partly retrieved points, so the rest of the gap is mostly search, not the check. These numbers are not comparable with the 6-scenario optimize result.

## Review fixes (12 Dec)

Nxtwave reviewed the submission and asked for five things. Status:

| Review point | Status |
|---|---|
| Real answers for the 3 example scenarios, with citations | Done, see Example outputs |
| Both rate limits for every model | Done |
| Optimize reaching 0.8 on the full 20-scenario set | Not met (see below) |
| No silent partial plan when a cost cap is hit | Done |
| Hallucination rate counts unsupported claims, report over all 20 | Rate done, report covers 20 of 20 on gpt-oss-120b (see Report over all 20 scenarios) |

The changes:

### Both rate limits are required

Every model in the config must have `limits` with both `requests_per_minute` and `tokens_per_minute`. If one is missing the config does not load, and the error names the model and the field, for example `model 'claude-haiku': limits needs 'tokens_per_minute'`. The example config now has them for every model:

| Model | requests_per_minute | tokens_per_minute |
|---|---|---|
| groq-gpt-oss-120b, groq-gpt-oss-20b, groq-qwen3-27b | 30 | 8,000 |
| ollama-llama-3b (local) | 600 | 1,000,000 |
| claude-haiku | 50 | 50,000 (plus output_tokens_per_minute 10,000) |
| claude-sonnet | 50 | 30,000 (plus output_tokens_per_minute 8,000) |

The Claude numbers are tier-1 style values. Check your own console and change them if your tier is different. `tests/test_config.py` loads both example configs and checks every entry.

### Incomplete answers are flagged

If a cost cap (`max_cost_usd`, `PER_REQUEST_CAP_USD`) or the total budget (`TOTAL_BUDGET_USD`) stops a step, or a step fails, the answer is no longer a silent partial plan. `POST /v1/plan` always returns two more fields:

```json
"incomplete": true,
"incomplete_reasons": ["topics 4-6 skipped: budget", "check skipped: budget"]
```

They are `false` and `[]` when every step ran. The reason says which step, what happened (`skipped` or `failed`) and why (`budget`, `daily limit` or `error`). If the draft step cannot run at all, the API still returns 402 `budget_exceeded`, as before. An analyse step that failed and fell back to plain search is not marked incomplete, because the draft still covers the whole scenario.

The flag is in the Python client (`PlanResponse.incomplete`, `PlanResponse.incomplete_reasons`, both default to complete so old replies still parse), on the web page (the status line says "Incomplete answer" with the reasons), in the eval (`incomplete` column in the CSV, `incomplete_answers=N` in the summary, an `INCOMPLETE` line per scenario) and in the load test (`answered: 8 of 25 (incomplete 3)`).

### Hallucination rate now counts unsupported claims

Before, the hallucination rate only counted quotes that were not on the page. A claim could still have no real backing (its only quote rejected or removed by the check step) and not count. Now:

    hallucination_rate = (rejected quotes + unbacked claims) / (all quotes + all claims)

- **claims** are all plan steps and not-allowed items the model wrote, including the ones moved to `open_questions` because no quote survived.
- a claim is **unbacked** when no quote that passed `check_quote` is left for it after the check step. That covers claims moved to open questions (quote rejected, or removed by the check step) and items with no citation. With `--judge MODEL` the judge also flags a claim when it says no to every one of its quotes.
- **quote_rejection_rate** is the old number (rejected / all quotes). It is still printed and in the CSV.
- **quality** = accuracy x (1 - hallucination_rate), with the new rate. Optimize and compare_scoring use the new rate too, so their numbers are lower than older runs for the same answers. The committed `reports/optimize.csv` is from 10 Dec and uses the old rate.

The word-overlap `unsupported_claim_rate` is still printed as `unsupported_claim_rate(word overlap)`, but it is not the headline number: it flags honest paraphrases as well as real mismatches.

### Rescoring saved answers (offline)

`scripts/rescore.py` scores saved `answers_*.json` files again with no model call. It recomputes accuracy (keyword), both rates and quality. Give it several files and it prints one table over all scenarios it finds, so a report over all 20 scenarios can be built from partial runs on different days. If the same scenario is in two files, the later file wins.

```powershell
python scripts\rescore.py reports\answers_day1.json reports\answers_day2.json
python scripts\rescore.py reports\answers_*.json --out reports\rescore_all.csv
python scripts\rescore.py reports\answers_day1.json --judge groq-gpt-oss-120b --max-judge-usd 0.05
python scripts\rescore.py reports\answers_hx.json --scenarios eval\heldout.jsonl
```

It prints `scored N of 20 scenarios` and lists the missing ids, so nothing is left out silently. `--judge` adds the claim-support check with a model and stops calling it when `--max-judge-usd` is used up.

### Optimize and the full set

The 0.8 target is not met. The official optimize result is still quality 0.74 on 6 of the 20 scenarios (10 Dec), and it uses the old hallucination rate. On the Groq free tier each model gets about 200,000 tokens a day and one answer uses about 20,000, so all 20 scenarios need about 400,000 tokens, about two days. Nothing in the code is tied to Groq: put another model in `config/models.yaml` (OpenAI-style or Anthropic API, with its key in an environment variable) and the same optimize command runs the full set.

## Example outputs

`examples/` has real answers from my Groq run on 12 Dec (gpt-oss-120b on all steps, topics mode, careful check) for the 3 example scenarios ex1 to ex3:

- `answers_12dec_3_scenarios.json`: the full answers (plan, not allowed, open questions, citations with document, page and quote, dropped quotes, usage). Every citation shown passes `check_quote`.
- `rescore_12dec_3_scenarios.csv`: scores per scenario from `scripts/rescore.py`, with the new hallucination rate.
- `diagnose_12dec_3_scenarios.csv`: output of `scripts/diagnose.py` (weak backings, dropped quotes, and missed points split into retrieval and draft misses).

| Scenario | Accuracy | Hallucination (new) | Quality |
|---|---|---|---|
| ex1_broker_client_python | 0.14 | 0.00 | 0.14 |
| ex2_ra_black_box_multi_broker | 0.60 | 0.10 | 0.54 |
| ex3_unregistered_fintech_shared_key | 0.67 | 0.00 | 0.67 |
| All 3 | 0.47 | 0.03 | 0.45 |

Over the 3 scenarios: 93 quotes, 2 rejected (quote rejection rate 0.02), 61 claims, 3 unbacked (0.05), so hallucination = 5 / 154 = 0.03. ex1 missed 6 points: 2 were never retrieved, 2 were partly retrieved and 2 were on pages the model had (see the diagnose file). I checked all 90 citations shown in the answers file against the documents with `check_quote` and all of them pass. Three scenarios is a small and noisy set.

To score them again with no model call:

```powershell
python scripts\rescore.py examples\answers_12dec_3_scenarios.json --out reports\rescore_examples.csv
```

## Report over all 20 scenarios (13 Dec)

The reviewer asked for a hallucination report over all 20 scenarios. On the Groq free tier each model gets about 200,000 tokens a day and one answer uses about 20,000, so 20 answers do not fit on one key in one day. So the 120b answers come from two free Groq accounts:

| Run | Scenarios |
|---|---|
| 12 Dec, account 1 | ex1 to ex3 |
| 13 Dec, account 1 | 3 not allowed, 3 unsettled, am_market_orders_nnf, am_algo_in_broker_app |
| 13 Dec, account 2 | 3 amended (am_ra_call_recordings, am_empanelment_iso, am_glide_path_dates) and all six pl_ scenarios |

Same model on every step (gpt-oss-120b), topics mode, careful check, 12 excerpts, keyword points. Then `rescore.py` scores all the answers files together with the new hallucination rate:

```powershell
python scripts\rescore.py examples\answers_12dec_3_scenarios.json examples\answers_13dec_groq-gpt-oss-120b.json examples\answers_13dec_groq-gpt-oss-120b_acct2.json --out examples\rescore_all.csv
```

Before the second account I had run the same 9 scenarios on qwen3.8-27b (3 amended) and gpt-oss-20b (6 plan). Those answers are kept in `examples/` too, so the same 9 scenarios can be compared across models:

| Report | Scenarios | Accuracy | Hallucination | Quote rejection | Unbacked claims | Quality | Incomplete |
|---|---|---|---|---|---|---|---|
| All 20 on gpt-oss-120b | 20 of 20 | 0.66 | 0.02 | 0.02 | 0.02 | 0.65 | 0 |
| Same 9 on gpt-oss-120b (account 2) | 9 | 0.63 | 0.02 | 0.01 | 0.02 | 0.62 | 0 |
| Same 9 on qwen (3) and 20b (6) | 9 | 0.53 | 0.04 | 0.04 | 0.05 | 0.51 | 4 |
| qwen3.8-27b only | 3 | 0.84 | 0.00 | 0.00 | 0.00 | 0.84 | 2 |
| gpt-oss-20b only | 6 | 0.38 | 0.05 | 0.05 | 0.06 | 0.36 | 2 |

How to read it:

- The first line is one model on all 20. Two accounts only changes whose daily token limit is used, not the model or the settings.
- On the same 9 scenarios the 120b beats the qwen and 20b mix (quality 0.62 against 0.51) and finished every answer.
- Qwen's 0.84 is 3 scenarios, 2 of them incomplete, so it is too few to say Qwen is better.
- Incomplete answers are flagged, not hidden. On Qwen, some topic replies were cut at `max_output_tokens: 900` (Groq gives Qwen only 1,000 output tokens a minute). On the 20b, some topic replies were not valid JSON. In both cases that topic is dropped and the answer says `incomplete: true` with the reason. Nothing is filled in.
- 0.8 is not reached on this report either.

To score the qwen and 20b runs again:

```powershell
python scripts\rescore.py examples\answers_13dec_groq-qwen3-27b.json examples\answers_13dec_groq-qwen3-27b_b.json examples\answers_13dec_groq-gpt-oss-20b.json examples\answers_13dec_groq-gpt-oss-20b_b.json --out examples\rescore_qwen_20b.csv
```

The `_b` files are reruns of scenarios that came back incomplete or with a connection error. The later file wins.

Files in `examples/`: `answers_13dec_<model>.json` (full answers), `eval_13dec_<model>.csv` and `_summary.csv` (eval output), `rescore_all.csv` (all 20 on the 120b) and `rescore_qwen_20b.csv` (the other two models).

## Experiment: 10 excerpts per topic (13 Dec)

In topics mode each topic gets 5 excerpts. Many missed key points were on pages that never reached the prompt, so I tried more. The setting is `--topic-top-k` in `run_eval.py` and `retrieval_recall.py`, or `PLAN_TOPIC_TOP_K` for the API. The default stays 5, so nothing else changes.

First without a model. `eval/queries/saved_120b_all20.json` has the topic queries from the 20 answers in the report above, so recall can be measured at any value:

```powershell
python scripts\retrieval_recall.py --mode topics --queries eval\queries\saved_120b_all20.json --topic-top-k 10
```

| Excerpts per topic | Recall (all pages found) | Key points fully found (of 105) |
|---|---|---|
| 5 (default) | 0.50 | 52 |
| 8 | 0.56 | 59 |
| 10 | 0.68 | 71 |

8 gave little, 10 gave a lot, so I ran 10 on Groq on the 6 weakest scenarios (gpt-oss-120b, a fresh free account):

```powershell
python scripts\run_eval.py --model groq-gpt-oss-120b --mode topics --topic-top-k 10 --ids ex1_broker_client_python,pl_tech_savvy_onboarding,pl_broker_inhouse_algos,pl_ra_for_black_box,na_vendor_offshore_servers,na_share_algo_with_friends --out examples\eval_13dec_topk10_groq-gpt-oss-120b.csv
python scripts\rescore.py examples\answers_13dec_topk10_groq-gpt-oss-120b.json --out examples\rescore_topk10.csv
```

| Scenario | 5 excerpts (report) | 10 excerpts |
|---|---|---|
| ex1_broker_client_python | 0.14 | 0.29 |
| na_vendor_offshore_servers | 0.67 | 1.00 |
| na_share_algo_with_friends | 0.83 | 0.83 |
| pl_broker_inhouse_algos | 0.57 | 0.71 |
| pl_tech_savvy_onboarding | 0.33 | 0.33 |
| pl_ra_for_black_box | 0.60 | 0.60 |
| Accuracy (6) | 0.52 | 0.63 |
| Hallucination | 0.01 | 0.03 |
| Quality | 0.52 | 0.61 |
| Cost per answer | about $0.0075 | $0.0116 |

4 went up, 2 stayed the same, none went down, and no answer was incomplete. But:

- These 6 were picked because they were weak, so some of the gain can be chance. It is one run each.
- Hallucination went up a little (6 rejected quotes and 4 unbacked claims out of 394, and the check step removed 8 quotes).
- It costs about 50% more and is slower (mean latency 50 s instead of 21 s).

So I did not mix these answers into the all-20 report. The report stays at 5 excerpts. 10 looks like the right next default, but it needs a run over all 20 to be sure.
