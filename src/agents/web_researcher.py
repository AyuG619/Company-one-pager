"""
web_researcher.py — Stage 1A: Web research agent.

Collects company overview information from:
  1. The company's own website (homepage + about page)
  2. Wikipedia (mobile REST API → DuckDuckGo snippet fallback)
  3. DuckDuckGo search results (business overview + clients)
"""

import re
import httpx
from typing import Optional
from urllib.parse import urlparse, urljoin

from ..utils.claim import Claim, Confidence
from ..utils.scraper import duckduckgo_search, get_soup, extract_text_blocks, HEADERS
from ..utils.logger import get_logger
from ..orchestrator import CompanyProfile

log = get_logger("web_researcher")

HIGH_TRUST_DOMAINS = {
    "bseindia.com", "nseindia.com", "moneycontrol.com",
    "screener.in", "mca.gov.in", "economictimes.indiatimes.com",
    "business-standard.com", "livemint.com", "reuters.com",
    "bloomberg.com",
}

# Wikipedia's mobile REST API — different CDN path, less aggressively blocked
# than the desktop /w/api.php action endpoint.
_WIKI_MOBILE_API = "https://en.m.wikipedia.org/api/rest_v1/page/summary/{title}"


def _domain_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().lstrip("www.")
    except Exception:
        return ""


def _confidence_for_url(url: str, company_website: Optional[str]) -> Confidence:
    domain = _domain_of(url)
    if company_website:
        company_domain = _domain_of(company_website)
        if company_domain and domain.endswith(company_domain):
            return Confidence.HIGH
    if any(domain.endswith(d) for d in HIGH_TRUST_DOMAINS):
        return Confidence.MEDIUM
    return Confidence.LOW


def _clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[^\x20-\x7E\u0900-\u097F]", "", text)
    return text


# ── Company website ───────────────────────────────────────────────────────────

def _scrape_company_website(profile: CompanyProfile) -> list:
    claims = []
    if not profile.website:
        log.warning("[web] No company website — skipping site scrape")
        return claims

    pages_to_try = [
        profile.website,
        profile.website.rstrip("/") + "/about",
        profile.website.rstrip("/") + "/about-us",
        profile.website.rstrip("/") + "/company",
        profile.website.rstrip("/") + "/who-we-are",
    ]

    collected_blocks = []
    source_url = profile.website

    for page_url in pages_to_try:
        log.info(f"[web] Scraping {page_url}")
        soup = get_soup(page_url)
        if not soup:
            continue
        blocks = extract_text_blocks(soup, min_length=60)
        if blocks:
            collected_blocks.extend(blocks[:15])
            source_url = page_url
            break

    if not collected_blocks:
        log.warning(f"[web] Could not extract text from {profile.website}")
        return [Claim.not_found("website_overview",
                                notes="Company website returned no readable text")]

    for i, block in enumerate(collected_blocks[:8]):
        cleaned = _clean_text(block)
        if len(cleaned) < 60:
            continue
        claims.append(Claim.found(
            field_name=f"overview_website_{i}",
            value=cleaned,
            source_url=source_url,
            source_name=f"{profile.short_name} official website",
            confidence=Confidence.HIGH,
            raw_text=cleaned,
        ))

    log.info(f"[web] Extracted {len(claims)} claims from company website")
    return claims


# ── Wikipedia ─────────────────────────────────────────────────────────────────

def _wiki_title_from_url(url: str) -> str:
    m = re.search(r"wikipedia\.org/wiki/(.+)", url)
    if m:
        return m.group(1).split("#")[0].split("?")[0]
    return ""


def _scrape_wikipedia(profile: CompanyProfile) -> list:
    """
    Fetch Wikipedia background via three routes (most reliable first):
      1. Mobile REST API  — different CDN, often works when desktop 403s
      2. DuckDuckGo snippet from the Wikipedia search result (always works)
    """
    # Resolve Wikipedia URL / title
    wiki_url = profile.wikipedia_url
    title = _wiki_title_from_url(wiki_url) if wiki_url else ""

    if not title:
        results = duckduckgo_search(
            f"{profile.canonical_name} site:en.wikipedia.org", max_results=3
        )
        for r in results:
            if "en.wikipedia.org/wiki/" in r.get("url", ""):
                wiki_url = r["url"]
                title = _wiki_title_from_url(wiki_url)
                break

    if not title:
        log.info("[web] No Wikipedia article found")
        return [Claim.not_found("wikipedia_overview", notes="No Wikipedia article found")]

    # ── Route 1: Mobile REST API ──────────────────────────────────────
    mobile_url = _WIKI_MOBILE_API.format(title=title)
    log.info(f"[web] Trying Wikipedia mobile API: {mobile_url}")
    try:
        # Use Wikipedia's recommended Api-User-Agent header instead of browser UA
        wiki_headers = {
            "Api-User-Agent": "CompanyOnePager/1.0 (research; non-commercial)",
            "Accept": "application/json",
        }
        with httpx.Client(headers=wiki_headers, timeout=10, follow_redirects=True) as client:
            resp = client.get(mobile_url)

        if resp.status_code == 200:
            data = resp.json()
            extract = data.get("extract", "").strip()
            if extract:
                clean = re.sub(r"\s+", " ", extract)
                # Split into ~3-sentence chunks
                sentences = re.split(r"(?<=[.!?])\s+", clean)
                chunks, buf = [], []
                for s in sentences:
                    buf.append(s)
                    if len(buf) >= 3:
                        chunks.append(" ".join(buf))
                        buf = []
                if buf:
                    chunks.append(" ".join(buf))

                claims = []
                for i, chunk in enumerate(chunks[:4]):
                    if len(chunk) > 60:
                        claims.append(Claim.found(
                            field_name=f"overview_wiki_{i}",
                            value=chunk,
                            source_url=wiki_url,
                            source_name="Wikipedia",
                            confidence=Confidence.MEDIUM,
                            raw_text=chunk,
                        ))
                if claims:
                    log.info(f"[web] Got {len(claims)} claims from Wikipedia mobile API")
                    return claims
        else:
            log.warning(f"[web] Wikipedia mobile API returned {resp.status_code}")
    except Exception as e:
        log.debug(f"[web] Wikipedia mobile API error: {e}")

    # ── Route 2: DuckDuckGo snippet from Wikipedia article ───────────
    log.info("[web] Falling back to DuckDuckGo Wikipedia snippet")
    results = duckduckgo_search(f"{profile.canonical_name} wikipedia", max_results=5)
    for r in results:
        if "wikipedia.org/wiki" in r.get("url", ""):
            snippet = _clean_text(r.get("snippet", ""))
            if len(snippet) > 80:
                log.info("[web] Got Wikipedia snippet via DuckDuckGo fallback")
                return [Claim.found(
                    field_name="overview_wiki_0",
                    value=snippet,
                    source_url=r["url"],
                    source_name="Wikipedia (via search snippet)",
                    confidence=Confidence.MEDIUM,
                    raw_text=snippet,
                )]

    return [Claim.not_found("wikipedia_overview",
                            notes="Wikipedia blocked from this network")]


# ── Business overview search ──────────────────────────────────────────────────

def _search_business_overview(profile: CompanyProfile) -> list:
    claims = []
    queries = [
        f"{profile.canonical_name} business overview operations",
        f"{profile.canonical_name} revenue customers products",
        f"{profile.canonical_name} annual report company profile",
    ]
    seen_snippets = set()

    for query in queries:
        log.info(f"[web] Searching: '{query}'")
        results = duckduckgo_search(query, max_results=5)
        for r in results:
            snippet = _clean_text(r.get("snippet", ""))
            url = r.get("url", "")
            if not snippet or len(snippet) < 60 or snippet in seen_snippets:
                continue
            seen_snippets.add(snippet)
            claims.append(Claim.found(
                field_name=f"overview_search_{len(claims)}",
                value=snippet,
                source_url=url,
                source_name=_domain_of(url) or "Web search result",
                confidence=_confidence_for_url(url, profile.website),
                raw_text=snippet,
            ))

    log.info(f"[web] Got {len(claims)} claims from web search")
    return claims


# ── Client search ─────────────────────────────────────────────────────────────

def _search_clients(profile: CompanyProfile) -> list:
    claims = []
    queries = [
        f"{profile.canonical_name} major customers clients OEMs",
        f"{profile.canonical_name} sells to customers list",
    ]
    CLIENT_KEYWORDS = [
        "customer", "client", "supplies", "OEM", "Tata", "Mahindra",
        "Ashok Leyland", "Cummins", "Caterpillar", "John Deere",
        "sells to", "buyer", "Toyota", "Ford", "Daimler",
    ]

    for query in queries:
        results = duckduckgo_search(query, max_results=5)
        for r in results:
            snippet = _clean_text(r.get("snippet", ""))
            url = r.get("url", "")
            if not snippet or len(snippet) < 40:
                continue
            if not any(kw.lower() in snippet.lower() for kw in CLIENT_KEYWORDS):
                continue
            claims.append(Claim.found(
                field_name=f"client_search_{len(claims)}",
                value=snippet,
                source_url=url,
                source_name=_domain_of(url) or "Web search",
                confidence=_confidence_for_url(url, profile.website),
                raw_text=snippet,
            ))

    if not claims:
        claims.append(Claim.not_found(
            "clients", notes="No specific client names found in public sources"
        ))

    log.info(f"[web] Got {len(claims)} client-related claims")
    return claims


# ── Main entry point ──────────────────────────────────────────────────────────

def run(profile: CompanyProfile) -> list:
    """Stage 1A: Run all web research for the given company."""
    log.info(f"[web] Starting web research for: {profile.canonical_name}")
    all_claims = []

    all_claims.extend(_scrape_company_website(profile))
    all_claims.extend(_scrape_wikipedia(profile))
    all_claims.extend(_search_business_overview(profile))
    all_claims.extend(_search_clients(profile))

    verified = [c for c in all_claims if c.is_verified()]
    not_found = [c for c in all_claims if not c.is_verified()]
    log.info(f"[web] Done. {len(verified)} verified claims, {len(not_found)} not-found markers")
    return all_claims