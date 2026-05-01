# Zus Docs Markdown Exporter

Python 3 tool to crawl and export public docs pages under `https://docs.zushealth.com/docs/` into local Markdown files.

## Features

- Crawls only URLs under `https://docs.zushealth.com/docs/`
- Discovers docs links from page body and sidebar links (`<a href>`)
- Attempts to find a Markdown source URL for each page
- Downloads Markdown when available
- Falls back to converting rendered HTML to Markdown when needed
- Preserves docs URL structure in `zus_docs_markdown/`
- Generates:
  - `zus_docs_markdown/index.md`
  - `zus_docs_markdown/zus_docs_combined.md`
- Adds polite throttling between requests
- Checks `robots.txt` before fetching

## Requirements

- Python 3.10+

Install dependencies:

```bash
python3 -m pip install -r requirements.txt
```

## Run

```bash
python3 crawl_zus_docs.py
```

Optional flags:

```bash
python3 crawl_zus_docs.py \
  --start-url https://docs.zushealth.com/docs/intro-to-zus \
  --output-dir zus_docs_markdown \
  --delay 0.75
```

## Output layout

- `zus_docs_markdown/<docs-path>.md` for each crawled page
- `zus_docs_markdown/index.md` list of exported pages and source metadata
- `zus_docs_markdown/zus_docs_combined.md` combined document

## Notes

- This tool only targets public documentation pages and does not attempt to bypass authentication, rate limits, or access controls.
- If a candidate Markdown URL returns HTML or fails, the tool automatically falls back to HTML-to-Markdown conversion.
