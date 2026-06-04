"""
mca_agent.py — Stage 1D: MCA21 public registry agent.

For Indian companies (especially unlisted ones like Brakes India),
the Ministry of Corporate Affairs (MCA21) portal is the primary
source of authoritative data:
  - CIN (Corporate Identification Number)
  - Date of incorporation
  - Registered address
  - Director names
  - Authorized and paid-up capital
  - Filing status

MCA21 public search: https://www.mca.gov.in/mcafoportal/viewCompanyMasterData.do
This is free and requires no login for basic company master data.
"""

import re
import json
from typing import Optional

from ..utils.claim import Claim, Confidence
from ..utils.scraper import get_soup, fetch_html, duckduckgo_search, extract_text_blocks
from ..utils.logger import get_logger
from ..orchestrator import CompanyProfile

log = get_logger("mca_agent")

MCA_SEARCH_URL = "https://efiling.mca.gov.in/eFiling/helperservices/getCompanyMasterData"
MCA_COMPANY_URL = "https://www.mca.gov.in/mcafoportal/viewCompanyMasterData.do"


# ------------------------------------------------------------------ #
# MCA21 company master data                                           #
# ------------------------------------------------------------------ #

def _search_mca21(company_name: str) -> Optional[dict]:
    """
    Query MCA21's public company search API.
    Returns raw data dict or None if not found.

    MCA21 has a public JSON API for company master lookup:
    POST to helperservices with company name.
    """
    import httpx

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0",
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": "https://efiling.mca.gov.in/",
        "Origin": "https://efiling.mca.gov.in",
    }

    # MCA21 search requires exact-ish company name
    # Try with the canonical name and also a short version
    search_names = [
        company_name,
        company_name.replace(" Private Limited", " PVT LTD"),
        company_name.replace(" Limited", " LTD"),
        company_name.replace(" Private Limited", ""),
    ]

    for search_name in search_names:
        try:
            url = f"https://efiling.mca.gov.in/eFiling/helperservices/getCompanyMasterData?companyName={search_name.replace(' ', '+')}&type=P&startIndex=0"
            resp = httpx.get(url, headers=headers, timeout=15, follow_redirects=True)

            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if data and (isinstance(data, list) and len(data) > 0):
                        log.info(f"[mca] Found {len(data)} results for '{search_name}'")
                        return data[0] if isinstance(data, list) else data
                    elif isinstance(data, dict) and data:
                        return data
                except Exception:
                    pass
        except Exception as e:
            log.debug(f"[mca] API attempt failed for '{search_name}': {e}")

    return None


def _scrape_mca_indiafilings(profile: CompanyProfile) -> list[Claim]:
    """
    Scrape IndiaFilings or Zauba Corp as a proxy for MCA21 data.
    These aggregate MCA21 data in more scrape-friendly format.
    """
    claims = []

    search_query = f"{profile.canonical_name} CIN MCA site:zaubacorp.com OR site:indiafilings.com"
    results = duckduckgo_search(search_query, max_results=5)

    for r in results:
        url = r.get("url", "")
        if "zaubacorp.com" not in url and "indiafilings.com" not in url:
            continue
        snippet = r.get("snippet", "").lower()
        company_words = profile.short_name.lower().split()[:2]
        if not any(w in snippet for w in company_words):
            log.info(f"[mca] Skipping irrelevant result: {url}")
            continue
        log.info(f"[mca] Scraping MCA aggregator: {url}")
        soup = get_soup(url)
        if not soup:
            continue

        page_text = soup.get_text(separator=" ", strip=True)
        source_name = "Zauba Corp (MCA21 data)" if "zaubacorp" in url else "IndiaFilings (MCA21 data)"

        # Extract CIN
        cin_match = re.search(r"\b([UL]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b", page_text)
        if cin_match:
            claims.append(Claim.found(
                field_name="cin",
                value=cin_match.group(1),
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=f"CIN: {cin_match.group(1)}",
            ))

        # Extract incorporation date
        inc_match = re.search(
            r"(?:incorporated|date of incorporation|incorporation date)[:\s]+(\d{1,2}[-/]\w{3}[-/]\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})",
            page_text, re.I
        )
        if inc_match:
            claims.append(Claim.found(
                field_name="incorporation_date",
                value=inc_match.group(1),
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=inc_match.group(0),
            ))

        # Extract authorized capital
        cap_match = re.search(
            r"(?:authorised|authorized)\s+capital[:\s]+(?:INR\s*|₹\s*|Rs\.?\s*)?([\d,]+(?:\.\d+)?)\s*(?:crore|lakh|lakhs)?",
            page_text, re.I
        )
        if cap_match:
            claims.append(Claim.found(
                field_name="authorized_capital",
                value=cap_match.group(0)[:100],
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=cap_match.group(0),
            ))

        # Extract paid-up capital
        puc_match = re.search(
            r"(?:paid.up|paidup)\s+capital[:\s]+(?:INR\s*|₹\s*|Rs\.?\s*)?([\d,]+(?:\.\d+)?)\s*(?:crore|lakh|lakhs)?",
            page_text, re.I
        )
        if puc_match:
            claims.append(Claim.found(
                field_name="paid_up_capital",
                value=puc_match.group(0)[:100],
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=puc_match.group(0),
            ))

        # Extract registered address
        addr_match = re.search(
            r"(?:registered address|registered office)[:\s]+([A-Za-z0-9\s,\-\.]+(?:Chennai|Mumbai|Pune|Delhi|Bangalore|Kolkata|Hyderabad)[A-Za-z0-9\s,\-\.]*\d{6})",
            page_text, re.I
        )
        if addr_match:
            claims.append(Claim.found(
                field_name="registered_address",
                value=addr_match.group(1).strip()[:200],
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=addr_match.group(0)[:200],
            ))

        # Extract directors
        director_section = re.findall(
            r"(?:director|DIN)[:\s]+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,4})",
            page_text
        )
        for i, director_name in enumerate(director_section[:5]):
            claims.append(Claim.found(
                field_name=f"director_{i}",
                value=director_name,
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=f"Director: {director_name}",
            ))

        if claims:
            log.info(f"[mca] Found {len(claims)} MCA claims from {source_name}")
            break

    return claims


def _search_company_filings(profile: CompanyProfile) -> list[Claim]:
    """Search for mentions of MCA filings and annual reports."""
    claims = []

    queries = [
        f"{profile.canonical_name} annual report MCA filing",
        f"{profile.canonical_name} CIN corporate identification number",
    ]

    for query in queries:
        results = duckduckgo_search(query, max_results=4)

        for r in results:
            snippet = r.get("snippet", "").strip()
            url = r.get("url", "")

            # Look for CIN in snippet
            cin_match = re.search(r"\b([UL]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b", snippet)
            if cin_match:
                claims.append(Claim.found(
                    field_name="cin_search",
                    value=cin_match.group(1),
                    source_url=url,
                    source_name=r.get("title", "Web search result"),
                    confidence=Confidence.MEDIUM,
                    raw_text=snippet[:200],
                ))

        if claims:
            break

    return claims


def _scrape_single_zauba_page(url: str, profile: CompanyProfile) -> list[Claim]:
    """Scrape a known Zauba Corp company page directly."""
    claims = []
    soup = get_soup(url)
    if not soup:
        return []

    page_text = soup.get_text(separator=" ", strip=True)
    source_name = "Zauba Corp (MCA21 data)"

    extractors = [
        ("cin",               r"\b([UL]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6})\b"),
        ("incorporation_date", r"(?:Date of Incorporation|Incorporated on)[:\s]+(\d{1,2}[/-]\w{3}[/-]\d{4}|\d{4}-\d{2}-\d{2})"),
        ("authorized_capital", r"Authorised Capital[:\s]+([\d,]+(?:\.\d+)?\s*(?:Cr|Lakh)?)"),
        ("paid_up_capital",    r"Paid[- ]?[Uu]p Capital[:\s]+([\d,]+(?:\.\d+)?\s*(?:Cr|Lakh)?)"),
    ]

    for field, pattern in extractors:
        m = re.search(pattern, page_text, re.I)
        if m:
            claims.append(Claim.found(
                field_name=field,
                value=m.group(1).strip(),
                source_url=url,
                source_name=source_name,
                confidence=Confidence.HIGH,
                raw_text=m.group(0)[:150],
            ))

    # Directors
    for i, m in enumerate(re.finditer(
        r"DIN[:\s]+\d+[^\n]*?([A-Z][a-z]+(?: [A-Z][a-z]+){1,3})", page_text
    )):
        claims.append(Claim.found(
            field_name=f"director_{i}",
            value=m.group(1),
            source_url=url,
            source_name=source_name,
            confidence=Confidence.HIGH,
            raw_text=m.group(0)[:100],
        ))
        if i >= 4:
            break

    log.info(f"[mca] Scraped {len(claims)} fields from Zauba Corp page")
    return claims

# ------------------------------------------------------------------ #
# Main agent entry point                                               #
# ------------------------------------------------------------------ #

def run(profile: CompanyProfile) -> list[Claim]:
    """
    Stage 1D: Collect MCA21 / registry data.
    Uses Zauba Corp (which mirrors MCA data) as primary source.
    """
    if not profile.run_financial_mca:
        log.info("[mca] MCA agent skipped (not configured)")
        return []

    log.info(f"[mca] Starting MCA research for: {profile.canonical_name}")
    all_claims: list[Claim] = []

    # Primary: Zauba Corp direct URL attempt
    # Pattern: https://www.zaubacorp.com/company/<SLUG>/<CIN>
    # Try a direct search URL first
    zauba_search = f"https://www.zaubacorp.com/company-search/p-1-company/{profile.short_name.split()[0]}"
    soup = get_soup(zauba_search)
    if soup:
        # Find the first matching company link
        for a in soup.find_all("a", href=True):
            text = a.get_text(strip=True).lower()
            href = a["href"]
            if (profile.short_name.split()[0].lower() in text
                    and "/company/" in href):
                full_url = "https://www.zaubacorp.com" + href if href.startswith("/") else href
                log.info(f"[mca] Zauba Corp direct hit: {full_url}")
                # Scrape that company page directly
                from ..utils.scraper import get_soup as _gs
                company_soup = _gs(full_url)
                if company_soup:
                    # Temporarily monkey-patch so _scrape_mca_indiafilings
                    # scrapes this specific URL
                    all_claims.extend(
                        _scrape_single_zauba_page(full_url, profile)
                    )
                break

    # Fallback: DuckDuckGo → Zauba / IndiaFilings
    if not all_claims:
        all_claims.extend(_scrape_mca_indiafilings(profile))

    # Tertiary: web search for CIN
    if not any(c.field_name in ("cin", "cin_search") for c in all_claims if c.is_verified()):
        all_claims.extend(_search_company_filings(profile))

    # Promote CIN to profile
    for claim in all_claims:
        if claim.field_name in ("cin", "cin_search") and claim.is_verified():
            profile.cin = claim.value
            log.info(f"[mca] Resolved CIN: {profile.cin}")
            break

    if not all_claims:
        all_claims.append(Claim.not_found(
            "mca_data",
            notes="MCA21 registry data not accessible via public scraping",
        ))

    verified = [c for c in all_claims if c.is_verified()]
    log.info(f"[mca] Done. {len(verified)} MCA claims collected")
    return all_claims