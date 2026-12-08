# Compliance Planner

Turns a business scenario about algorithmic trading in India into a compliance plan, backed by citations from SEBI and NSE documents.

Status: work in progress. Sections are added as each part gets built.

## Setup

Python 3.11 or newer.

    py -3.11 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt

## Preparing the documents

The source documents live in `data/documents`. Run

    python scripts/ingest.py

to write page-level text and search chunks to `data/processed`. Every chunk keeps its document id and PDF page number so answers can cite them.

Some phrases in the PDFs are pasted in as small images, so the text extractor skips them. `data/page_fixes.json` holds page text recovered from those images with OCR. The corpus keeps both the original text and the repaired text, and a quote counts as found if it appears in either one.

## Which document wins

data/registry.json records every document's date, authority and status, and how the documents relate (amends, replaces, clarifies). Where two documents disagree, the later amending document wins, SEBI ranks above NSE, and NSE circulars win over the FAQ.

## Checking citations

Every quote in an answer is checked against the text of the cited page (`app/verify.py`). A quote that is not on the page is flagged as unsupported, and one found on a different page of the same document gets its page corrected.

## Evaluation scenarios

`eval/scenarios.jsonl` holds test scenarios, each with the key points a correct answer must contain and the expected citations. `tests/test_eval_citations.py` checks that every expected quote really appears on the cited page.

## Running the tests

    pip install -r requirements-dev.txt
    python scripts/ingest.py
    pytest
## Searching the documents

`app/retrieve.py` is a BM25 search I wrote by hand. It gives each chunk a score based on the query words it contains. Rare words count more, and very long chunks are damped. Then the score is multiplied by a factor from `data/registry.json`: in force 1.0, partly amended 0.9, superseded 0.3. Old documents go down the list but are not deleted. Each hit also lists the newer documents that amend or replace it (`changed_by`).

## Model configuration

Models are listed in a YAML file. Copy `config/models.example.yaml` to `config/models.yaml`. Each model has `id`, `api` (`openai` for Groq, Ollama or any OpenAI-style server, `anthropic` for Claude), `base_url`, `api_key_env`, `model`, `price_per_million_tokens` and `limits`. The keys are not in the file. `api_key_env` is only the name of an environment variable. In PowerShell:

    $env:GROQ_API_KEY = "your-key"

You can also copy `.env.example` to `.env` (it is git-ignored). A wrong config gives an error that names the model and the field. Ollama needs no key, so leave `api_key_env: ""`.

## Calling models

`app/llm.py` has one adapter for each API format. `build_adapter(cfg)` picks the right one. `complete(system, user)` and `await acomplete(system, user)` return the text, token counts, cost in USD and latency. Errors are typed (`LLMRateLimited`, `LLMTimeout`, `LLMAuthError`, `LLMServerError`, `LLMConnectionError`). The adapters do not retry. That is done in a later step.

`tests/mock_llm.py` is a fake LLM server for both formats, so tests cost nothing. To run it alone: `python -m tests.mock_llm --port 8099`.
