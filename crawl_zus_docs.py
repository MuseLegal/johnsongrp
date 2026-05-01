#!/usr/bin/env python3
import argparse
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse, urlunparse
from urllib import robotparser

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

START_URL = "https://docs.zushealth.com/docs/intro-to-zus"
ALLOWED_PREFIX = "https://docs.zushealth.com/docs/"
USER_AGENT = "zus-docs-markdown-exporter/1.0 (+https://docs.zushealth.com/)"
ROBOTS_URL = "https://docs.zushealth.com/robots.txt"
DEFAULT_SITEMAP = "https://docs.zushealth.com/sitemap.xml"


@dataclass
class PageResult:
    url: str
    local_path: Path
    source_type: str  # markdown
    source_url: str


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = re.sub(r"/+", "/", parsed.path)
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunparse((scheme, netloc, path, "", "", ""))


def is_docs_url(url: str) -> bool:
    return normalize_url(url).startswith(ALLOWED_PREFIX.rstrip("/"))


def url_to_output_path(url: str, out_dir: Path) -> Path:
    parsed = urlparse(url)
    docs_path = parsed.path[len("/docs/") :].strip("/")
    if not docs_path:
        docs_path = "index"
    return out_dir / f"{docs_path}.md"


def polite_get(session: requests.Session, url: str, delay: float) -> requests.Response:
    time.sleep(delay)
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    return resp


def find_markdown_source_url(soup: BeautifulSoup, page_url: str) -> Optional[str]:
    for a in soup.select("a[href]"):
        href = a.get("href", "").strip()
        full = urljoin(page_url, href)
        if re.search(r"\.(md|mdx)($|\?)", href, flags=re.I):
            return full

    for a in soup.select("a[href]"):
        text = (a.get_text(" ", strip=True) or "").lower()
        href = a.get("href", "").strip()
        if "github.com" not in href:
            continue
        if "edit" in text and "page" in text:
            if "/blob/" in href:
                return href.replace("/blob/", "/raw/")
            return href

    for a in soup.select("a[href*='github.com']"):
        href = a.get("href", "").strip()
        if re.search(r"\.(md|mdx)($|\?)", href, flags=re.I):
            if "/blob/" in href:
                return href.replace("/blob/", "/raw/")
            return href

    return None


def parse_sitemap_urls(xml_text: str) -> list[str]:
    soup = BeautifulSoup(xml_text, "xml")
    return [normalize_url(loc.get_text(strip=True)) for loc in soup.find_all("loc") if loc.get_text(strip=True)]


def get_robots_and_sitemaps(session: requests.Session, delay: float) -> tuple[robotparser.RobotFileParser, list[str]]:
    rp = robotparser.RobotFileParser()
    rp.set_url(ROBOTS_URL)
    rp.read()

    sitemaps: list[str] = []
    try:
        robots_resp = polite_get(session, ROBOTS_URL, delay)
        for line in robots_resp.text.splitlines():
            if line.lower().startswith("sitemap:"):
                sitemap = line.split(":", 1)[1].strip()
                if sitemap:
                    sitemaps.append(sitemap)
    except Exception:
        pass

    if DEFAULT_SITEMAP not in sitemaps:
        sitemaps.append(DEFAULT_SITEMAP)

    return rp, sitemaps


def discover_docs_urls(
    session: requests.Session,
    rp: robotparser.RobotFileParser,
    sitemaps: list[str],
    delay: float,
) -> list[str]:
    discovered: set[str] = set()
    for sitemap in sitemaps:
        if not rp.can_fetch(USER_AGENT, sitemap):
            print(f"Skipping disallowed sitemap/index URL by robots.txt: {sitemap}")
            continue
        try:
            resp = polite_get(session, sitemap, delay)
            for url in parse_sitemap_urls(resp.text):
                if is_docs_url(url):
                    discovered.add(url)
        except Exception as exc:
            print(f"Failed to read sitemap/index {sitemap}: {exc}")
    return sorted(discovered)


def identify_markdown_pattern_from_start(
    session: requests.Session,
    rp: robotparser.RobotFileParser,
    start_url: str,
    delay: float,
) -> Optional[str]:
    if not rp.can_fetch(USER_AGENT, start_url):
        print(f"Cannot inspect start page due to robots.txt: {start_url}")
        return None
    try:
        resp = polite_get(session, start_url, delay)
        soup = BeautifulSoup(resp.text, "html.parser")
        md_url = find_markdown_source_url(soup, start_url)
        if md_url:
            print(f"Detected Markdown source link pattern from start page: {md_url}")
        else:
            print("No Markdown source link detected on start page.")
        return md_url
    except Exception as exc:
        print(f"Failed to inspect start page for Markdown link pattern: {exc}")
        return None


def load_manual_urls(path: Path) -> list[str]:
    if not path.exists():
        return []
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        url = normalize_url(line)
        if is_docs_url(url):
            urls.append(url)
    return sorted(set(urls))


def download_markdown_for_docs_urls(
    session: requests.Session,
    rp: robotparser.RobotFileParser,
    docs_urls: list[str],
    out_dir: Path,
    delay: float,
) -> list[PageResult]:
    results: list[PageResult] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    pbar = tqdm(total=len(docs_urls), desc="Downloading Markdown", unit="page")
    for url in docs_urls:
        pbar.update(1)
        if not rp.can_fetch(USER_AGENT, url):
            print(f"Skipping disallowed rendered page by robots.txt: {url}")
            continue

        try:
            page_resp = polite_get(session, url, delay)
        except Exception as exc:
            print(f"Failed to fetch docs URL {url}: {exc}")
            continue

        soup = BeautifulSoup(page_resp.text, "html.parser")
        md_source = find_markdown_source_url(soup, url)
        if not md_source:
            print(f"No Markdown source link found on docs page: {url}")
            continue
        if not rp.can_fetch(USER_AGENT, md_source):
            print(f"Skipping disallowed Markdown source by robots.txt: {md_source}")
            continue

        try:
            md_resp = polite_get(session, md_source, delay)
            content_type = (md_resp.headers.get("content-type") or "").lower()
            text = md_resp.text
            if "html" in content_type and "<html" in text[:500].lower():
                raise ValueError("Markdown source URL returned HTML")

            output_path = url_to_output_path(url, out_dir)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(text, encoding="utf-8")
            results.append(PageResult(url=url, local_path=output_path, source_type="markdown", source_url=md_source))
        except Exception as exc:
            print(f"Failed to download Markdown source for {url} from {md_source}: {exc}")

    pbar.close()
    return results


def write_index(results: list[PageResult], out_dir: Path) -> None:
    index_path = out_dir / "index.md"
    lines = ["# Zus Docs Export Index", ""]
    for r in sorted(results, key=lambda x: x.url):
        rel = r.local_path.relative_to(out_dir)
        lines.append(f"- [{r.url}]({r.url})")
        lines.append(f"  - local: `{rel}`")
        lines.append(f"  - source_type: `{r.source_type}`")
        lines.append(f"  - markdown_source: {r.source_url}")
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
    parser = argparse.ArgumentParser(description="Download public Zus Health docs Markdown without crawling disallowed rendered HTML pages.")
    parser.add_argument("--start-url", default=START_URL)
    parser.add_argument("--output-dir", default="zus_docs_markdown")
    parser.add_argument("--docs-urls-file", default="docs_urls.txt", help="Manual docs URL list (one URL per line) used if sitemap/index discovery is unavailable")
    parser.add_argument("--delay", type=float, default=0.75, help="Delay between requests in seconds")
    args = parser.parse_args()

    start = normalize_url(args.start_url)
    if start != normalize_url(START_URL):
        raise SystemExit(f"For safety/policy, start URL must be exactly {START_URL}")

    out_dir = Path(args.output_dir)
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    rp, sitemaps = get_robots_and_sitemaps(session, args.delay)
    identify_markdown_pattern_from_start(session, rp, start, args.delay)

    docs_urls = discover_docs_urls(session, rp, sitemaps, args.delay)
    if docs_urls:
        print(f"Discovered {len(docs_urls)} docs URLs via allowed sitemap/index sources.")
    else:
        manual_path = Path(args.docs_urls_file)
        docs_urls = load_manual_urls(manual_path)
        if docs_urls:
            print(f"No allowed sitemap/index URLs found; using {len(docs_urls)} URLs from {manual_path}.")
        else:
            print(
                f"No allowed sitemap/index URLs found and no usable manual URLs in {manual_path}. "
                "Create docs_urls.txt with one https://docs.zushealth.com/docs/... URL per line."
            )

    results = download_markdown_for_docs_urls(session, rp, docs_urls, out_dir, args.delay)
    write_index(results, out_dir)
    write_combined(results, out_dir)
    print(f"Done. Exported {len(results)} pages into {out_dir} and wrote {out_dir / 'zus_docs_combined.md'}")


if __name__ == "__main__":
    main()
