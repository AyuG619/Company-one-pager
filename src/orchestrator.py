"""
orchestrator.py — Stage 0: Company disambiguation and agent planning.

Takes raw user input (company name + optional hints) and uses Claude
to identify the canonical entity, then decides which data sources to
prioritise for Stage 1.

Returns a CompanyProfile that all downstream agents read from.
"""

import os
import json
from dataclasses import dataclass, field, asdict
from typing import Optional
from urllib import response
from groq import Groq
from dotenv import load_dotenv

from .utils.logger import get_logger
from .utils.scraper import duckduckgo_search

load_dotenv()
log = get_logger("orchestrator")


# ------------------------------------------------------------------ #
# Data model for the resolved company entity                          #
# ------------------------------------------------------------------ #

@dataclass
class CompanyProfile:
    """
    Everything downstream agents need to know about the target company.
    Produced by Stage 0, consumed by all Stage 1 agents.
    """
    # Core identity
    canonical_name:    str           # Full legal name
    short_name:        str           # Common short name for search queries
    country:           str = "India"
    sector:            str = "Unknown"
    description:       str = ""      # One-line description from disambiguation

    # Listing status — drives which financial sources to use
    is_listed:         bool = False
    ticker:            Optional[str] = None   # e.g. "BHARATFORG"
    exchange:          Optional[str] = None   # e.g. "NSE", "BSE"

    # Web presence
    website:           Optional[str] = None
    wikipedia_url:     Optional[str] = None

    # MCA (for Indian companies)
    cin:               Optional[str] = None   # Corporate Identification Number

    # Agent routing flags — orchestrator sets these
    run_financial_yfinance:  bool = False  # Use yfinance (listed cos only)
    run_financial_screener:  bool = True   # Use Screener.in
    run_annual_report:      bool = True  # Use annual report PDF when available
    run_financial_mca:       bool = True   # Use MCA21
    run_product_scrape:      bool = True   # Scrape company website
    run_web_research:        bool = True   # General web research


    def to_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        listed = f"Listed: {self.ticker} on {self.exchange}" if self.is_listed else "Unlisted"
        return f"{self.canonical_name} | {self.sector} | {listed} | {self.website or 'no website'}"


def _validate_profile(profile: CompanyProfile) -> CompanyProfile:
    """
    Sanity-check the LLM's output and fix obvious contradictions.
    """
    # Can't be listed without a ticker
    if profile.is_listed and not profile.ticker:
        log.warning("[Stage 0] is_listed=True but no ticker — resetting to unlisted")
        profile.is_listed = False
        profile.run_financial_yfinance = False

    # yfinance only makes sense for listed companies
    if not profile.is_listed:
        profile.run_financial_yfinance = False

    # Website must start with http
    if profile.website and not profile.website.startswith("http"):
        profile.website = "https://" + profile.website

    return profile
# ------------------------------------------------------------------ #
# Stage 0: Disambiguation via Groq                                  #
# ------------------------------------------------------------------ #

DISAMBIGUATION_PROMPT = """\
You are a financial research assistant helping identify a company for a one-pager.

The user provided: "{user_input}"
Optional ticker hint: "{ticker}"
Optional URL hint: "{url}"

Web search snippets about this company:
{search_snippets}

Your task: identify the canonical entity and return a JSON object with these exact keys:
{{
  "canonical_name": "Full legal company name",
  "short_name": "Common short name used in press/search",
  "country": "Country of incorporation",
  "sector": "Industry sector (e.g. Auto Components, Forging, Foundry)",
  "description": "One sentence: what the company does",
  "is_listed": true or false,
  "ticker": "TICKER or null",
  "exchange": "NSE or BSE or null",
  "website": "https://... or null",
  "wikipedia_url": "https://en.wikipedia.org/... or null",
  "cin": "Corporate Identification Number if Indian and known, else null",
  "run_financial_yfinance": true if listed on NSE/BSE, else false,
  "run_financial_screener": true for Indian companies,
  "run_financial_mca": true for Indian companies,
  "run_product_scrape": true if website is known,
  "run_web_research": true always
}}

Rules:
- Output ONLY valid JSON. No preamble, no markdown fences.
- If something is unknown, use null (not empty string).
- is_listed must be true ONLY if you are certain the company has publicly traded shares.
- For "Brakes India Private Limited": is_listed = false (it is a private company).
- For "Bharat Forge Limited": is_listed = true, ticker = "BHARATFORG", exchange = "NSE".
"""


def disambiguate(
    company_name: str,
    ticker: Optional[str] = None,
    url: Optional[str] = None,
) -> CompanyProfile:
    """
    Stage 0: Resolve the company name to a canonical entity.

    1. Run a quick DuckDuckGo search to gather context.
    2. Ask Groq to identify the entity and fill in metadata.
    3. Return a CompanyProfile for downstream agents.
    """
    log.info(f"[Stage 0] Disambiguating: '{company_name}'")

    # Step 1: Quick search for context
    search_results = duckduckgo_search(f"{company_name} company India", max_results=5)
    snippets = "\n".join(
        f"- [{r['title']}] {r['snippet']} ({r['url']})"
        for r in search_results
    ) or "No search results available."

    log.info(f"[Stage 0] Got {len(search_results)} search results for context")

    # Step 2: Ask Claude to identify the entity
    client = Groq(
        api_key=os.environ["GROQ_API_KEY"]
    )

    prompt = DISAMBIGUATION_PROMPT.format(
        user_input=company_name,
        ticker=ticker or "not provided",
        url=url or "not provided",
        search_snippets=snippets,
    )

    log.info("[Stage 0] Calling Groq for disambiguation...")
    response = client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ],
        temperature=0,
        max_tokens=1000,
    )

    raw = response.choices[0].message.content.strip()
    log.debug(f"[Stage 0] Groq raw response: {raw[:300]}")

    # Step 3: Parse and build CompanyProfile
    try:
        # Strip markdown fences if Groq added them despite instructions
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]

        data = json.loads(raw.strip())
    except json.JSONDecodeError as e:
        log.error(f"[Stage 0] Failed to parse Groq response as JSON: {e}")
        log.error(f"Raw response was: {raw}")
        raise ValueError(f"Disambiguation failed — Groq returned invalid JSON: {e}")

    # Override with user-provided hints (user knows best)
    if ticker:
        data["ticker"] = ticker
        data["is_listed"] = True
        data["run_financial_yfinance"] = True
    if url:
        data["website"] = url

    profile = CompanyProfile(**{
        k: v for k, v in data.items()
        if k in CompanyProfile.__dataclass_fields__
    })

    profile = _validate_profile(profile)
    log.info(f"[Stage 0] Resolved: {profile}")
    return profile




# ------------------------------------------------------------------ #
# Quick test                                                           #
# ------------------------------------------------------------------ #

if __name__ == "__main__":
    import sys
    name = sys.argv[1] if len(sys.argv) > 1 else "Bharat Forge Limited"
    profile = disambiguate(name)
    print("\n=== Company Profile ===")
    print(json.dumps(profile.to_dict(), indent=2))
