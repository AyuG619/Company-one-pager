"""
product_agent.py — Stage 1C: Products and clients collection.

Collects:
  - Key products (name + description + image URL where available)
  - Notable clients / customers

Sources:
  - Company website (products, clients/partners pages)
  - DuckDuckGo search for product and client info
  - Annual report mentions via search
"""

import re
from typing import Optional
from urllib.parse import urljoin, urlparse

from ..utils.claim import Claim, Confidence
from ..utils.scraper import HEADERS, get_soup, duckduckgo_search, extract_text_blocks, extract_image_urls
from ..utils.logger import get_logger
from ..orchestrator import CompanyProfile
import json

log = get_logger("product_agent")

# Common page slugs that typically list products or clients
PRODUCT_PAGE_SLUGS = [
    "/products",
    "/our-products",
    "/product-range",
    "/manufacturing",
    "/solutions",
    "/offerings",
    "/capabilities",
    "/businesses",
    "/industries",
    "/technology",
    "/markets",
]

CLIENT_PAGE_SLUGS = [
    "/clients", "/customers", "/our-customers", "/partners",
    "/key-customers", "/client-list",
]


def _domain_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower().lstrip("www.")
    except Exception:
        return ""


# ------------------------------------------------------------------ #
# Product scraping from company website                               #
# ------------------------------------------------------------------ #

def _find_product_pages(profile: CompanyProfile) -> list[str]:
    """Return candidate product page URLs for the company website."""
    if not profile.website:
        return []

    base = profile.website.rstrip("/")
    candidates = [base + slug for slug in PRODUCT_PAGE_SLUGS]

    # Also try to find product links from the homepage nav
    soup = get_soup(profile.website)
    if soup:
        for a in soup.find_all("a", href=True):
            text = a.get_text(strip=True).lower()
            href = a["href"]
            if any(kw in text for kw in ["product", "solution", "offering", "business", "manufactur"]):
                full_url = urljoin(base, href)
                if _domain_of(full_url) == _domain_of(profile.website):
                    candidates.append(full_url)

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for url in candidates:
        if url not in seen:
            seen.add(url)
            unique.append(url)

    # Probe with a lightweight GET (not HEAD — HEAD is unreliable for 403 detection)
    # Stop as soon as we have 3 working URLs to avoid hammering the server
    import httpx
    working = []
    for url in unique:                          # iterate all, not just [:8]
        if len(working) >= 3:                   # stop early once we have enough
            break
        try:
            r = httpx.get(
                url,
                timeout=5,
                follow_redirects=True,
                headers=HEADERS,                # use the real UA from scraper.py
            )
            if r.status_code == 200:
                working.append(url)
            elif r.status_code == 403:
                log.debug(f"[prod] 403 on {url} — site blocking scrapers")
        except Exception:
            pass

    if not working:
        log.warning(f"[prod] No accessible product pages found for {profile.website} — will fall back to web search")

    return working  # cap to avoid too many requests


def _scrape_products_from_page(url: str, profile: CompanyProfile) -> list[Claim]:
    """Scrape a product page and return product claims."""
    claims = []
    log.info(f"[prod] Scraping product page: {url}")

    soup = get_soup(url)
    if not soup:
        return []

    source_name = f"{profile.short_name} official website"
    skip_words = {"home", "about", "contact", "news", "career", "investor", "login", "menu", "search"}

    for i, tag in enumerate(soup.find_all(["h2", "h3", "h4"])):
        heading = tag.get_text(strip=True)
        if not heading or len(heading) > 80 or len(heading) < 4:
            continue
        if any(sw in heading.lower() for sw in skip_words):
            continue

        # Get nearest following description
        desc = ""
        for sibling in tag.find_next_siblings(["p", "li", "div"])[:2]:
            t = sibling.get_text(separator=" ", strip=True)
            if len(t) > 20:
                desc = t[:200]
                break

        # Find nearest image — search within parent container first
        img_url = None
        container = tag.parent
        img_tag = container.find("img") if container else None
        if not img_tag:
            # Look forward in siblings
            for sib in tag.find_next_siblings()[:5]:
                img_tag = sib.find("img") if hasattr(sib, "find") else None
                if img_tag:
                    break
        if img_tag:
            src = (img_tag.get("src") or img_tag.get("data-src") or
                   img_tag.get("data-lazy-src") or "")
            if src and not src.startswith("data:"):
                from urllib.parse import urljoin
                img_url = urljoin(url, src)

        value = f"{heading}: {desc}" if desc else heading
        claims.append(Claim.found(
            field_name=f"product_{i}",
            value=value,
            source_url=url,
            source_name=source_name,
            confidence=Confidence.HIGH,
            raw_text=value,
            notes=json.dumps({"image_url": img_url, "product_page": url}),
        ))

        if len(claims) >= 10:
            break

    log.info(f"[prod] Found {len(claims)} products on {url}")
    return claims


# ------------------------------------------------------------------ #
# Client scraping from company website                                #
# ------------------------------------------------------------------ #

def _scrape_clients_from_website(profile: CompanyProfile) -> list[Claim]:
    """Try to find client/customer pages on the company website."""
    if not profile.website:
        return []

    claims = []
    base = profile.website.rstrip("/")
    candidate_urls = [base + slug for slug in CLIENT_PAGE_SLUGS]

    # Also check homepage for client logos section
    candidate_urls.insert(0, profile.website)

    for url in candidate_urls[:5]:
        log.info(f"[prod] Looking for clients at: {url}")
        soup = get_soup(url)
        if not soup:
            continue

        # Look for a section labelled "clients", "customers", "our clients"
        client_sections = soup.find_all(
            lambda tag: tag.name in ["section", "div"] and
            any(kw in (tag.get("class", []) or [""]) + [tag.get("id", "")] or []
                for kw in ["client", "customer", "partner"])
        )

        found_names = set()

        # Strategy 1: Named client section
        for section in client_sections[:3]:
            for a_or_img in section.find_all(["img", "h3", "h4", "p", "span"]):
                text = a_or_img.get("alt", "") or a_or_img.get_text(strip=True)
                if text and 2 < len(text) < 60:
                    found_names.add(text)

        # Strategy 2: Look for known OEM / client names anywhere on the page
        page_text = soup.get_text(separator=" ")
        known_clients = [
            "Tata Motors", "Mahindra", "Ashok Leyland", "Maruti Suzuki", "Honda",
            "Toyota", "Ford", "General Motors", "Caterpillar", "Cummins",
            "John Deere", "BEML", "Daimler", "Volvo", "MAN", "IVECO",
            "Eicher", "Force Motors", "TVS", "Bajaj", "Indian Railways",
        ]
        for client in known_clients:
            if client.lower() in page_text.lower():
                found_names.add(client)

        for name in list(found_names)[:8]:
            claims.append(Claim.found(
                field_name=f"client_website_{name.replace(' ', '_')[:30]}",
                value=name,
                source_url=url,
                source_name=f"{profile.short_name} official website",
                confidence=Confidence.HIGH,
                raw_text=f"Client/customer mentioned: {name}",
            ))

        if claims:
            break  # Found something — stop scanning pages

    return claims


# ------------------------------------------------------------------ #
# Web search for products and clients                                 #
# ------------------------------------------------------------------ #

def _search_products_web(profile: CompanyProfile) -> list[Claim]:
    """Search for product information via DuckDuckGo."""
    claims = []

    queries = [
        f"{profile.canonical_name} products product range",
        f"{profile.canonical_name} manufactures produces",
    ]

    for query in queries:
        log.info(f"[prod] Searching: '{query}'")
        results = duckduckgo_search(query, max_results=5)

        for r in results:
            snippet = r.get("snippet", "").strip()
            url = r.get("url", "")
            if not snippet or len(snippet) < 50:
                continue

            # Determine confidence
            conf = Confidence.MEDIUM if _domain_of(url) else Confidence.LOW
            if profile.website and _domain_of(url) == _domain_of(profile.website):
                conf = Confidence.HIGH

            claims.append(Claim.found(
                field_name=f"product_search_{len(claims)}",
                value=snippet,
                source_url=url,
                source_name=_domain_of(url) or "web search",
                confidence=conf,
                raw_text=snippet,
            ))

        if len(claims) >= 6:
            break

    if not claims:
        claims.append(Claim.not_found("products", notes="No product information found in web search"))

    return claims


def _search_clients_web(profile: CompanyProfile) -> list[Claim]:
    """Search for customer/client names via DuckDuckGo."""
    claims = []

    queries = [
        f"{profile.canonical_name} major customers OEM clients supplies to",
        f"{profile.canonical_name} client list key accounts",
    ]

    known_oems = [
        "Tata Motors", "Mahindra", "Ashok Leyland", "Maruti Suzuki", "Honda",
        "Toyota", "Ford", "Caterpillar", "Cummins", "John Deere", "BEML",
        "Daimler", "Volvo", "Eicher", "Indian Railways", "BHEL", "ONGC",
        "Bajaj Auto", "TVS Motor",
    ]

    found_clients = set()

    for query in queries:
        results = duckduckgo_search(query, max_results=5)

        for r in results:
            snippet = r.get("snippet", "")
            url = r.get("url", "")

            for client in known_oems:
                if client.lower() in snippet.lower() and client not in found_clients:
                    found_clients.add(client)
                    conf = Confidence.MEDIUM
                    if profile.website and _domain_of(url) == _domain_of(profile.website):
                        conf = Confidence.HIGH

                    claims.append(Claim.found(
                        field_name=f"client_{client.replace(' ', '_').lower()}",
                        value=client,
                        source_url=url,
                        source_name=_domain_of(url) or "web search",
                        confidence=conf,
                        raw_text=f"Mentioned as customer in: {snippet[:150]}",
                    ))

    if not claims:
        claims.append(Claim.not_found("clients_web", notes="No specific clients found via web search"))

    log.info(f"[prod] Web search: {len(claims)} client claims")
    return claims


# ------------------------------------------------------------------ #
# Main agent entry point                                               #
# ------------------------------------------------------------------ #

def run(profile: CompanyProfile) -> list[Claim]:
    """
    Stage 1C: Collect products and clients for the company.
    Returns a flat list of Claims.
    """
    log.info(f"[prod] Starting product/client research for: {profile.canonical_name}")
    all_claims: list[Claim] = []

    if profile.run_product_scrape and profile.website:
        # Products from website
        product_pages = _find_product_pages(profile)
        for page_url in product_pages[:3]:  # limit to 3 pages
            page_claims = _scrape_products_from_page(page_url, profile)
            all_claims.extend(page_claims)
            if len([c for c in all_claims if c.is_verified() and "product" in c.field_name]) >= 6:
                break

        # Clients from website
        all_claims.extend(_scrape_clients_from_website(profile))

    # Web search fallback for products
    if len([c for c in all_claims if c.is_verified() and "product" in c.field_name]) < 3:
        all_claims.extend(_search_products_web(profile))

    # Web search for clients (always run — supplements website data)
    all_claims.extend(_search_clients_web(profile))

    verified = [c for c in all_claims if c.is_verified()]
    not_found = [c for c in all_claims if not c.is_verified()]

    log.info(
        f"[prod] Done. {len(verified)} verified claims, "
        f"{len(not_found)} not-found markers"
    )
    return all_claims