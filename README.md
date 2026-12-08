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
