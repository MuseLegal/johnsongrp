#!/usr/bin/env python3
import argparse
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse, urlunparse
from urllib import robotparser

import requests
from bs4 import BeautifulSoup
from markdownify import markdownify as md
from tqdm import tqdm

START_URL = "https://docs.zushealth.com/docs/intro-to-zus"
ALLOWED_PREFIX = "https://docs.zushealth.com/docs/"
USER_AGENT = "zus-docs-markdown-exporter/1.0 (+https://docs.zushealth.com/)"


@dataclass
class PageResult:
    url: str
    local_path: Path
    source_type: str  # markdown|html-converted
    source_url: Optional[str]


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = re.sub(r"/+", "/", parsed.path)
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    # remove fragment/query for canonical crawl key
    return urlunparse((scheme, netloc, path, "", "", ""))


def is_allowed(url: str) -> bool:
    return normalize_url(url).startswith(ALLOWED_PREFIX.rstrip("/"))


def url_to_output_path(url: str, out_dir: Path) -> Path:
    parsed = urlparse(url)
    docs_path = parsed.path[len("/docs/") :].strip("/")
    if not docs_path:
        docs_path = "index"
    return out_dir / f"{docs_path}.md"


def discover_doc_links(soup: BeautifulSoup, base_url: str) -> set[str]:
    links: set[str] = set()
    for a in soup.select("a[href]"):
        href = a.get("href", "").strip()
        if not href or href.startswith("mailto:") or href.startswith("javascript:"):
            continue
        full = normalize_url(urljoin(base_url, href))
        if is_allowed(full):
            links.add(full)
    return links


def find_markdown_source_url(soup: BeautifulSoup, page_url: str) -> Optional[str]:
    # 1) direct .md links on page
    for a in soup.select("a[href]"):
        href = a.get("href", "").strip()
        full = urljoin(page_url, href)
        if re.search(r"\.md($|\?)", href, flags=re.I):
            return full

    # 2) "Edit this page" style GitHub link to .md/.mdx
    for a in soup.select("a[href]"):
        text = (a.get_text(" ", strip=True) or "").lower()
        href = a.get("href", "").strip()
        if "edit" in text and "page" in text and "github.com" in href:
            if "/blob/" in href:
                return href.replace("/blob/", "/raw/")
            return href

    # 3) any GitHub blob/raw md/mdx link
    for a in soup.select("a[href*='github.com']"):
        href = a.get("href", "").strip()
        if re.search(r"\.(md|mdx)($|\?)", href, flags=re.I):
            if "/blob/" in href:
                return href.replace("/blob/", "/raw/")
            return href

    return None


def extract_main_html(soup: BeautifulSoup) -> str:
    for selector in ["main", "article", "[role='main']", ".theme-doc-markdown", ".markdown"]:
        node = soup.select_one(selector)
        if node:
            return str(node)
    return str(soup.body or soup)


def polite_get(session: requests.Session, url: str, delay: float) -> requests.Response:
    time.sleep(delay)
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    return resp


def crawl(start_url: str, out_dir: Path, delay: float) -> list[PageResult]:
    rp = robotparser.RobotFileParser()
    rp.set_url("https://docs.zushealth.com/robots.txt")
    rp.read()

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    queue = deque([normalize_url(start_url)])
    seen: set[str] = set()
    results: list[PageResult] = []

    out_dir.mkdir(parents=True, exist_ok=True)

    pbar = tqdm(desc="Crawling docs", unit="page")
    while queue:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)

        if not rp.can_fetch(USER_AGENT, url):
            print(f"Skipping by robots.txt: {url}")
            continue

        try:
            resp = polite_get(session, url, delay)
        except Exception as exc:
            print(f"Failed to fetch page {url}: {exc}")
            continue

        soup = BeautifulSoup(resp.text, "html.parser")

        for link in discover_doc_links(soup, url):
            if link not in seen:
                queue.append(link)

        md_source = find_markdown_source_url(soup, url)
        output_path = url_to_output_path(url, out_dir)
        output_path.parent.mkdir(parents=True, exist_ok=True)

        if md_source and rp.can_fetch(USER_AGENT, md_source):
            try:
                md_resp = polite_get(session, md_source, delay)
                content_type = md_resp.headers.get("content-type", "")
                text = md_resp.text
                if "html" in content_type.lower() and "<html" in text.lower()[:500]:
                    raise ValueError("Markdown source URL returned HTML")
                output_path.write_text(text, encoding="utf-8")
                results.append(PageResult(url=url, local_path=output_path, source_type="markdown", source_url=md_source))
                pbar.update(1)
                continue
            except Exception as exc:
                print(f"Markdown download failed for {url} from {md_source}: {exc}; falling back to HTML conversion")

        main_html = extract_main_html(soup)
        markdown = md(main_html, heading_style="ATX")
        output_path.write_text(markdown.strip() + "\n", encoding="utf-8")
        results.append(PageResult(url=url, local_path=output_path, source_type="html-converted", source_url=None))
        pbar.update(1)

    pbar.close()
    return results


def write_index(results: list[PageResult], out_dir: Path) -> None:
    index_path = out_dir / "index.md"
    lines = ["# Zus Docs Export Index", ""]
    for r in sorted(results, key=lambda x: x.url):
        rel = r.local_path.relative_to(out_dir)
        src = r.source_url if r.source_url else "N/A (converted from rendered HTML)"
        lines.append(f"- [{r.url}]({r.url})")
        lines.append(f"  - local: `{rel}`")
        lines.append(f"  - source_type: `{r.source_type}`")
        lines.append(f"  - markdown_source: {src}")
    index_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_combined(results: list[PageResult], out_dir: Path) -> None:
    combined = out_dir / "zus_docs_combined.md"
    chunks = ["# Combined Zus Docs Export\n"]
    for r in sorted(results, key=lambda x: x.url):
        rel = r.local_path.relative_to(out_dir)
        content = r.local_path.read_text(encoding="utf-8", errors="ignore").strip()
        chunks.append(f"\n\n---\n\n## {r.url}\n")
        chunks.append(f"_Local file: `{rel}` | Source type: `{r.source_type}`_\n\n")
        chunks.append(content)
        chunks.append("\n")
    combined.write_text("".join(chunks), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Download public Zus Health docs into Markdown.")
    parser.add_argument("--start-url", default=START_URL)
    parser.add_argument("--output-dir", default="zus_docs_markdown")
    parser.add_argument("--delay", type=float, default=0.75, help="Delay between requests in seconds")
    args = parser.parse_args()

    start = normalize_url(args.start_url)
    if not is_allowed(start):
        raise SystemExit(f"Start URL must be under {ALLOWED_PREFIX}")

    out_dir = Path(args.output_dir)
    results = crawl(start, out_dir, args.delay)
    write_index(results, out_dir)
    write_combined(results, out_dir)

    print(f"Done. Exported {len(results)} pages into {out_dir}")


if __name__ == "__main__":
    main()
