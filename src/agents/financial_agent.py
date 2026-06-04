"""
financial_agent.py — Stage 1B: Financial data collection.

Sources used (all free):
  - yfinance        → listed companies (NSE/BSE)
  - Screener.in     → Indian companies, listed and some unlisted
  - Tofler.in       → unlisted company summaries (free tier)
  - DuckDuckGo      → fallback: search for financial press coverage

Every figure is a Claim. If a figure cannot be found in any source,
it returns Claim.not_found() — it is NEVER estimated or invented.
"""

from typing import Optional
import re

from ..utils.claim import Claim, Confidence
from ..utils.scraper import get_soup, duckduckgo_search, extract_tables, extract_text_blocks
from ..utils.logger import get_logger
from ..orchestrator import CompanyProfile

log = get_logger("financial_agent")


# ------------------------------------------------------------------ #
# Helpers                                                             #
# ------------------------------------------------------------------ #

def _clean_number(text: str) -> Optional[str]:
    """Strip currency symbols, commas, spaces from a number string."""
    text = text.strip().replace(",", "").replace("₹", "").replace("Rs", "").strip()
    # Match things like "1234.56" or "1,234 Cr" → "1234"
    match = re.search(r"[\d]+(?:\.\d+)?", text)
    return match.group(0) if match else None


def _safe_float(text: str) -> Optional[float]:
    cleaned = _clean_number(text)
    try:
        return float(cleaned) if cleaned else None
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ #
# Source 1: yfinance (listed companies only)                          #
# ------------------------------------------------------------------ #

def _fetch_yfinance(profile: CompanyProfile) -> list[Claim]:
    """
    Use yfinance to get multi-year financial data for listed companies.
    Tries NSE (.NS) first, then BSE (.BO) as fallback.
    """
    if not profile.is_listed or not profile.ticker:
        return []

    try:
        import yfinance as yf
    except ImportError:
        log.error("[fin] yfinance not installed — run: pip install yfinance")
        return []

    import time
    import math

    def _to_cr(val):
        try:
            if val is None:
                return None
            if isinstance(val, float) and math.isnan(val):
                return None
            return round(float(val) / 1e7, 1)
        except Exception:
            return None

    def _fy(date_col):
        try:
            return str(date_col.year)
        except Exception:
            return str(date_col)[:4]

    ticker_variants = [f"{profile.ticker}.NS", f"{profile.ticker}.BO"]
    ticker = None
    ticker_str = None
    income_stmt = None

    for variant in ticker_variants:
        log.info(f"[fin] Fetching yfinance data for {variant}")
        try:
            time.sleep(2)
            t = yf.Ticker(variant)
            stmt = t.financials
            if stmt is not None and not stmt.empty:
                ticker = t
                ticker_str = variant
                income_stmt = stmt
                log.info(f"[fin] yfinance: got data from {variant}")
                break
            else:
                log.warning(f"[fin] yfinance: {variant} returned empty financials, trying next")
        except Exception as e:
            log.warning(f"[fin] yfinance failed for {variant}: {e}")
            continue

    if ticker is None:
        log.warning("[fin] yfinance: all ticker variants exhausted — Yahoo likely rate-limiting")
        return [Claim.not_found(
            "financials_yfinance",
            notes="yfinance returned no data — Yahoo Finance rate limit or ticker not found"
        )]

    claims = []
    source_url_fin = f"https://finance.yahoo.com/quote/{ticker_str}/financials"
    source_name_fin = f"Yahoo Finance / NSE filings ({profile.ticker})"

    # Income statement
    if income_stmt is not None and not income_stmt.empty:
        for rev_key in ["Total Revenue", "Revenue", "Operating Revenue"]:
            if rev_key in income_stmt.index:
                for date_col in income_stmt.columns:
                    val_cr = _to_cr(income_stmt.loc[rev_key, date_col])
                    if val_cr is not None:
                        fy = _fy(date_col)
                        claims.append(Claim.found(
                            field_name=f"revenue_fy{fy}",
                            value=str(val_cr),
                            source_url=source_url_fin,
                            source_name=source_name_fin,
                            confidence=Confidence.HIGH,
                            raw_text=f"Total Revenue FY{fy}: ₹{val_cr} Cr",
                        ))
                break

        for ebitda_key in ["EBITDA", "Normalized EBITDA", "Operating Income"]:
            if ebitda_key in income_stmt.index:
                for date_col in income_stmt.columns:
                    val_cr = _to_cr(income_stmt.loc[ebitda_key, date_col])
                    if val_cr is not None:
                        fy = _fy(date_col)
                        claims.append(Claim.found(
                            field_name=f"ebitda_fy{fy}",
                            value=str(val_cr),
                            source_url=source_url_fin,
                            source_name=source_name_fin,
                            confidence=Confidence.HIGH,
                            raw_text=f"{ebitda_key} FY{fy}: ₹{val_cr} Cr",
                        ))
                break

        for pat_key in ["Net Income", "Net Income Common Stockholders", "Net Profit"]:
            if pat_key in income_stmt.index:
                for date_col in income_stmt.columns:
                    val_cr = _to_cr(income_stmt.loc[pat_key, date_col])
                    if val_cr is not None:
                        fy = _fy(date_col)
                        claims.append(Claim.found(
                            field_name=f"net_profit_fy{fy}",
                            value=str(val_cr),
                            source_url=source_url_fin,
                            source_name=source_name_fin,
                            confidence=Confidence.HIGH,
                            raw_text=f"Net Profit FY{fy}: ₹{val_cr} Cr",
                        ))
                break

    # Balance sheet
    try:
        balance_sheet = ticker.balance_sheet
    except Exception as e:
        log.warning(f"[fin] yfinance balance sheet failed: {e}")
        balance_sheet = None

    if balance_sheet is not None and not balance_sheet.empty:
        source_url_bs = f"https://finance.yahoo.com/quote/{ticker_str}/balance-sheet"
        source_name_bs = f"Yahoo Finance / NSE balance sheet ({profile.ticker})"
        for debt_key in ["Net Debt", "Long Term Debt", "Total Debt"]:
            if debt_key in balance_sheet.index:
                for date_col in balance_sheet.columns:
                    val_cr = _to_cr(balance_sheet.loc[debt_key, date_col])
                    if val_cr is not None:
                        fy = _fy(date_col)
                        claims.append(Claim.found(
                            field_name=f"net_debt_fy{fy}",
                            value=str(val_cr),
                            source_url=source_url_bs,
                            source_name=source_name_bs,
                            confidence=Confidence.HIGH,
                            raw_text=f"{debt_key} FY{fy}: ₹{val_cr} Cr",
                        ))
                break

    # Key stats
    try:
        info = ticker.info or {}
    except Exception as e:
        log.warning(f"[fin] yfinance info fetch failed: {e}")
        info = {}

    if info:
        source_url_info = f"https://finance.yahoo.com/quote/{ticker_str}"
        source_name_info = f"Yahoo Finance ({profile.ticker})"
        for yf_key, field_name, label, divisor in [
            ("marketCap",      "market_cap",   "Market Cap",  1e7),
            ("trailingEps",    "eps_trailing", "Trailing EPS", 1),
            ("returnOnEquity", "roe",          "ROE",         100),
        ]:
            val = info.get(yf_key)
            if val is not None:
                try:
                    if isinstance(val, float) and math.isnan(val):
                        continue
                    display_val = round(float(val) / divisor, 1) if divisor != 1 else val
                    claims.append(Claim.found(
                        field_name=field_name,
                        value=str(display_val),
                        source_url=source_url_info,
                        source_name=source_name_info,
                        confidence=Confidence.HIGH,
                        raw_text=f"{label}: {display_val}",
                    ))
                except Exception:
                    continue
        if info.get("industry"):
            claims.append(Claim.found(
                field_name="industry_yf",
                value=info["industry"],
                source_url=source_url_info,
                source_name=source_name_info,
                confidence=Confidence.HIGH,
                raw_text=f"Industry: {info['industry']}",
            ))

    log.info(f"[fin] yfinance: {len(claims)} financial claims from {ticker_str}")
    return claims
# ------------------------------------------------------------------ #
# Source 2: Screener.in (works for listed + some unlisted)            #
# ------------------------------------------------------------------ #

def _fetch_screener(profile: CompanyProfile) -> list[Claim]:
    """
    Scrape Screener.in for financial summary tables.
    Screener has data on most listed Indian companies and some unlisted ones.
    """
    # Build the Screener URL
    # For listed: https://www.screener.in/company/BHARATFORG/
    # For unlisted: search first
    claims = []

    if profile.is_listed and profile.ticker:
        screener_url = f"https://www.screener.in/company/{profile.ticker}/"
    else:
        # Search for the company on Screener
        log.info(f"[fin] Searching Screener.in for: {profile.canonical_name}")
        search_url = f"https://www.screener.in/api/company/search/?q={profile.short_name.replace(' ', '+')}&v=3&fts=1"
        soup = get_soup(search_url, delay=True)
        if not soup:
            log.warning("[fin] Screener.in search failed")
            return [Claim.not_found("financials_screener", notes="Screener.in search returned no results")]

        # Try to find the company link in search results
        # Screener returns JSON for the API — let's try the HTML search instead
        html_search = get_soup(f"https://www.screener.in/company/search/?q={profile.short_name.replace(' ', '+')}")
        if not html_search:
            return [Claim.not_found("financials_screener", notes="Screener.in not accessible")]

        links = html_search.find_all("a", href=True)
        company_link = None
        for link in links:
            href = link["href"]
            if "/company/" in href and profile.short_name.split()[0].lower() in link.get_text(strip=True).lower():
                company_link = "https://www.screener.in" + href
                break

        if not company_link:
            log.warning("[fin] Could not find company on Screener.in")
            return [Claim.not_found("financials_screener", notes=f"{profile.canonical_name} not found on Screener.in")]

        screener_url = company_link

    log.info(f"[fin] Scraping Screener.in: {screener_url}")
    soup = get_soup(screener_url)

    if not soup:
        return [Claim.not_found("financials_screener", notes="Screener.in page failed to load")]

    source_name = f"Screener.in ({profile.short_name})"

    fin_claims = []

    # --------------------------------------------------
    # Extract key metrics from page text
    # --------------------------------------------------

    page_text = soup.get_text(" ", strip=True)

    metric_patterns = {
        "market_cap": r"Market Cap\s*₹?\s*([\d,]+(?:\.\d+)?)",
        "stock_pe": r"Stock P/E\s*([\d,]+(?:\.\d+)?)",
        "roe": r"ROE\s*([\d,]+(?:\.\d+)?)\s*%",
        "roce": r"ROCE\s*([\d,]+(?:\.\d+)?)\s*%",
        "dividend_yield": r"Dividend Yield\s*([\d,]+(?:\.\d+)?)\s*%",
    }

    for field, pattern in metric_patterns.items():
        match = re.search(pattern, page_text, re.I)

        if match:
            fin_claims.append(
                Claim.found(
                    field_name=field,
                    value=match.group(1),
                    source_url=screener_url,
                    source_name=source_name,
                    confidence=Confidence.HIGH,
                    raw_text=match.group(0),
                )
            )

    # --------------------------------------------------
    # Extract Profit & Loss table
    # --------------------------------------------------

    tables = extract_tables(soup)

    for table in tables:

        if len(table) < 2:
            continue

        header_row = table[0]

        years = {}

        for idx, cell in enumerate(header_row):

            year_match = re.search(r"20\d{2}", str(cell))

            if year_match:
                years[idx] = year_match.group(0)

        if not years:
            continue

        field_map = {
            "sales": "revenue",
            "revenue": "revenue",
            "operating profit": "ebitda",
            "opm %": "opm_pct",
            "net profit": "net_profit",
            "eps": "eps",
        }

        found_financial_row = False

        for row in table:

            if not row:
                continue

            label = str(row[0]).strip().lower()

            matched_field = None

            for key, value in field_map.items():

                if key in label:
                    matched_field = value
                    found_financial_row = True
                    break

            if not matched_field:
                continue

            for col_idx, fy in years.items():

                if col_idx >= len(row):
                    continue

                value = str(row[col_idx]).strip()

                if not value or value in ("-", "—"):
                    continue

                fin_claims.append(
                    Claim.found(
                        field_name=f"{matched_field}_fy{fy}",
                        value=value,
                        source_url=screener_url,
                        source_name=source_name,
                        confidence=Confidence.HIGH,
                        raw_text=f"{label} FY{fy}: {value}",
                    )
                )

        if found_financial_row:
            break

    if not fin_claims:

        fin_claims.append(
            Claim.not_found(
                "financials_screener",
                notes="Could not parse Screener financials"
            )
        )

    log.info(f"[fin] Screener.in: {len(fin_claims)} financial claims")

    return fin_claims


# ------------------------------------------------------------------ #
# Source 3: Tofler.in (unlisted companies)                            #
# ------------------------------------------------------------------ #

def _fetch_tofler(profile: CompanyProfile) -> list[Claim]:
    """
    Scrape Tofler.in for basic financial data on unlisted companies.
    Tofler shows high-level revenue/profit from MCA filings for free.
    """
    if profile.is_listed:
        return []  # Not needed for listed companies

    claims = []
    log.info(f"[fin] Searching Tofler.in for: {profile.canonical_name}")

    search_url = f"https://www.tofler.in/search?query={profile.canonical_name.replace(' ', '+')}"
    soup = get_soup(search_url)

    if not soup:
        return [Claim.not_found("financials_tofler", notes="Tofler.in not accessible")]

    # Look for company link in results
    company_link = None
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(strip=True)
        if "/company/" in href and any(
            word.lower() in text.lower()
            for word in profile.short_name.split()[:2]
        ):
            company_link = "https://www.tofler.in" + href if href.startswith("/") else href
            break

    if not company_link:
        return [Claim.not_found("financials_tofler", notes="Company not found on Tofler.in")]

    log.info(f"[fin] Tofler.in company page: {company_link}")
    soup = get_soup(company_link)
    if not soup:
        return [Claim.not_found("financials_tofler", notes="Tofler.in company page failed to load")]

    # Extract any visible financial figures
    text_blocks = extract_text_blocks(soup, min_length=20)
    financial_keywords = ["revenue", "turnover", "profit", "loss", "crore", "lakh", "₹"]

    for block in text_blocks:
        lower = block.lower()
        if any(kw in lower for kw in financial_keywords):
            # Try to find a year reference
            year_match = re.search(r"20\d{2}", block)
            fy = year_match.group(0) if year_match else "unknown"

            claims.append(Claim.found(
                field_name=f"financial_tofler_{len(claims)}",
                value=block[:300],
                source_url=company_link,
                source_name=f"Tofler.in ({profile.short_name})",
                confidence=Confidence.MEDIUM,
                raw_text=block[:300],
                notes=f"FY approximate: {fy}",
            ))

        if len(claims) >= 5:
            break

    if not claims:
        claims.append(Claim.not_found(
            "financials_tofler",
            notes="No financial figures visible on Tofler.in free tier"
        ))

    log.info(f"[fin] Tofler.in: {len(claims)} claims")
    return claims


# ------------------------------------------------------------------ #
# Source 4: Web search fallback for financial news                     #
# ------------------------------------------------------------------ #

def _search_financial_news(profile: CompanyProfile) -> list[Claim]:
    """Search for financial figures in press/news coverage."""
    claims = []

    queries = [
        f"{profile.canonical_name} revenue FY2024 crore annual results",
        f"{profile.canonical_name} financial results profit 2023 2024",
    ]

    for query in queries:
        log.info(f"[fin] Searching news for financials: '{query}'")
        results = duckduckgo_search(query, max_results=5)

        for r in results:
            snippet = r.get("snippet", "").strip()
            url = r.get("url", "")

            if not snippet or len(snippet) < 40:
                continue

            # Only keep snippets with actual numbers
            if not re.search(r"[\d,]+\s*(crore|cr|lakh|%)", snippet, re.I):
                continue

            # Trust financial news sources more
            from ..utils.scraper import _domain_of
            domain = _domain_of(url) if url else ""
            trusted_news = {"economictimes.indiatimes.com", "business-standard.com",
                            "livemint.com", "moneycontrol.com", "bseindia.com", "reuters.com"}
            confidence = Confidence.MEDIUM if any(domain.endswith(d) for d in trusted_news) else Confidence.LOW

            claims.append(Claim.found(
                field_name=f"financial_news_{len(claims)}",
                value=snippet,
                source_url=url,
                source_name=domain or "news search",
                confidence=confidence,
                raw_text=snippet,
            ))

    if not claims:
        claims.append(Claim.not_found(
            "financials_news",
            notes="No financial figures found in news search"
        ))

    log.info(f"[fin] News search: {len(claims)} financial claims")
    return claims


# ------------------------------------------------------------------ #
# Main agent entry point                                               #
# ------------------------------------------------------------------ #

def run(profile: CompanyProfile) -> list[Claim]:
    """
    Stage 1B: Collect all financial data for the company.
    Returns a flat list of Claims with source citations.
    """
    log.info(f"[fin] Starting financial research for: {profile.canonical_name}")
    # Auto-enable yfinance for any listed company
    if profile.is_listed and profile.ticker:
        profile.run_financial_yfinance = True
        
    all_claims: list[Claim] = []

    # Source 1: yfinance (listed only)
    if profile.run_financial_yfinance:
        all_claims.extend(_fetch_yfinance(profile))

    # Source 2: Screener.in
    if profile.run_financial_screener:
        all_claims.extend(_fetch_screener(profile))

    # Source 3: Tofler (unlisted only)
    if not profile.is_listed:
        all_claims.extend(_fetch_tofler(profile))

    # Source 4: News search (always)
    all_claims.extend(_search_financial_news(profile))

    verified = [c for c in all_claims if c.is_verified()]
    not_found = [c for c in all_claims if not c.is_verified()]

    log.info(
        f"[fin] Done. {len(verified)} verified financial claims, "
        f"{len(not_found)} not-found markers"
    )
    return all_claims