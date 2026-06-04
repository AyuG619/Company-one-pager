"""
scraper.py — Shared HTTP and BeautifulSoup utilities.

All agents use these helpers so rate-limiting, headers, and
retry logic are defined in one place.
"""

import httpx
import time
import random
from bs4 import BeautifulSoup
from typing import Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from .cache import get_cache, set_cache
from .logger import get_logger

log = get_logger("scraper")

# ------------------------------------------------------------------ #
# HTTP client config                                                   #
# ------------------------------------------------------------------ #

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer": "https://www.google.com/",
}

TIMEOUT = httpx.Timeout(15.0, connect=8.0)


def _polite_delay():
    """Random 1-3 second delay between requests to be a polite scraper."""
    time.sleep(random.uniform(1.0, 3.0))


# ------------------------------------------------------------------ #
# Core fetch                                                           #
# ------------------------------------------------------------------ #

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    retry=retry_if_exception_type((httpx.TimeoutException, httpx.NetworkError)),
    reraise=True,
)
def fetch_html(url: str, delay: bool = True) -> Optional[str]:
    """
    Fetch a URL and return its HTML text.
    Returns None on 4xx/5xx so callers can handle gracefully.
    
    """
    cache_key = f"url::{url}"

    cached = get_cache(cache_key)

    if cached:
        return cached
    
    if delay:
        _polite_delay()

    try:
        with httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True) as client:
            resp = client.get(url)
            if resp.status_code == 200:
                log.debug(f"Fetched {url} ({len(resp.text)} chars)")
                set_cache(cache_key, resp.text)
                return resp.text
            else:
                log.warning(f"HTTP {resp.status_code} for {url}")
                return None
    except httpx.HTTPError as e:
        log.warning(f"HTTP error fetching {url}: {e}")
        return None


def parse_html(html: str) -> BeautifulSoup:
    """Parse HTML string into BeautifulSoup object."""
    return BeautifulSoup(html, "lxml")


def get_soup(url: str, delay: bool = True) -> Optional[BeautifulSoup]:
    """Fetch URL and return BeautifulSoup, or None on failure."""
    html = fetch_html(url, delay=delay)
    if html:
        return parse_html(html)
    return None


def extract_text_blocks(soup: BeautifulSoup, min_length: int = 40) -> list[str]:
    """
    Extract meaningful text paragraphs from a page.
    Skips nav, footer, scripts, and very short strings.
    """
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()

    blocks = []
    for tag in soup.find_all(["p", "li", "td", "h1", "h2", "h3", "h4", "span"]):
        text = tag.get_text(separator=" ", strip=True)
        if len(text) >= min_length:
            blocks.append(text)

    return blocks


def extract_tables(soup: BeautifulSoup) -> list[list[list[str]]]:
    """
    Extract all tables from the page as a list of rows of cells.
    Returns: list of tables, each table is a list of rows, each row is a list of cell strings.
    """
    tables = []
    for tbl in soup.find_all("table"):
        rows = []
        for tr in tbl.find_all("tr"):
            cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def extract_image_urls(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Extract all image URLs from a page, resolved to absolute URLs."""
    from urllib.parse import urljoin
    urls = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if src and not src.startswith("data:"):
            urls.append(urljoin(base_url, src))
    return urls


# ------------------------------------------------------------------ #
# DuckDuckGo search (no API key needed)                               #
# ------------------------------------------------------------------ #

def duckduckgo_search(query: str, max_results: int = 8) -> list[dict]:
    """
    Search DuckDuckGo via its HTML interface — no API key required.
    Returns list of {title, url, snippet} dicts.

    Falls back to empty list on failure (caller should handle gracefully).
    """
    
    cache_key = f"ddg::{query}"

    cached = get_cache(cache_key)

    if cached:
        return cached
    
    _polite_delay()
    search_url = "https://html.duckduckgo.com/html/"
    params = {"q": query, "kl": "us-en"}

    try:
        with httpx.Client(headers=HEADERS, timeout=TIMEOUT, follow_redirects=True) as client:
            resp = client.post(search_url, data=params)
            if resp.status_code != 200:
                if resp.status_code == 202:
                    # DuckDuckGo rate-throttle — wait and retry once
                    time.sleep(5)
                    resp = client.post(search_url, data=params)
                if resp.status_code != 200:
                    log.warning(f"DuckDuckGo returned {resp.status_code} for: {query}")
                    return []

        soup = parse_html(resp.text)
        results = []

        for result in soup.select(".result__body")[:max_results]:
            title_tag = result.select_one(".result__title a")
            snippet_tag = result.select_one(".result__snippet")
            url_tag = result.select_one(".result__url")

            if not title_tag:
                continue

            title   = title_tag.get_text(strip=True)
            snippet = snippet_tag.get_text(strip=True) if snippet_tag else ""
            href    = title_tag.get("href", "")

            # DuckDuckGo wraps URLs — try to extract the real one
            real_url = _extract_ddg_url(href) or (url_tag.get_text(strip=True) if url_tag else href)

            results.append({"title": title, "url": real_url, "snippet": snippet})

        log.info(f"DuckDuckGo: {len(results)} results for '{query}'")
        set_cache(cache_key, results)
        return results

    except Exception as e:
        log.warning(f"DuckDuckGo search failed for '{query}': {e}")
        return []


def _extract_ddg_url(href: str) -> Optional[str]:
    """Extract real URL from DuckDuckGo redirect link."""
    from urllib.parse import urlparse, parse_qs, unquote
    try:
        parsed = urlparse(href)
        if parsed.scheme in ("http", "https"):
            return href
        qs = parse_qs(parsed.query)
        if "uddg" in qs:
            return unquote(qs["uddg"][0])
        if "u" in qs:
            return unquote(qs["u"][0])
    except Exception:
        pass
    return None

from urllib.parse import urlparse

def _domain_of(url: str) -> str:

    try:
        return urlparse(url).netloc.lower()

    except Exception:
        return ""