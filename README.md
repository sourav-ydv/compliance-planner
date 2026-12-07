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