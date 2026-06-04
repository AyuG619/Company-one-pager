"""
annual_report_agent.py — Stage 1E: Annual Report extraction.

Workflow:
  1. Find the Investor Relations (IR) page for the company.
  2. Search the IR page (or the web) for the latest Annual Report PDF.
  3. Download the PDF to a temporary location.
  4. Extract only paragraphs that contain high-value keywords.
  5. Prompt LLM to turn those paragraphs into structured Claim objects.
"""

import os
import re
import json
import time
import tempfile
from urllib.parse import urljoin
from typing import List

import fitz          # PyMuPDF
import requests

from ..utils.claim import Claim, Confidence
from ..utils.scraper import duckduckgo_search, get_soup
from ..orchestrator import CompanyProfile
from ..utils.logger import get_logger
from groq import Groq

log = get_logger("annual_report_agent")

KEYWORDS = [
    "revenue", "ebitda", "pat", "profit after tax",
    "capacity", "production capacity", "product", "customer",
    "export", "segment", "business segment", "capex",
    "capital expenditure", "management discussion",
    "risk", "strategy", "esg", "environment", "governance", "sustainability",
]

# Use small model to preserve daily token budget.
# llama-3.1-8b-instant: ~8x fewer tokens than 70b, adequate for extraction.
_AR_MODEL = "llama-3.1-8b-instant"
_AR_MAX_TOKENS = 1200
_AR_TEXT_LIMIT = 4000   # chars fed to LLM per run


# ── IR page discovery ─────────────────────────────────────────────────────────

def _find_ir_page(profile: CompanyProfile) -> str:
    """Return the most likely Investor Relations URL for the company."""
    if profile.website:
        candidates = [
            urljoin(profile.website, "investor-relations"),
            urljoin(profile.website, "investors"),
            urljoin(profile.website, "ir"),
            urljoin(profile.website, "investor"),
        ]
        for cand in candidates:
            try:
                r = requests.get(cand, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
                if r.status_code == 200:
                    log.info(f"[annual] Found IR page: {cand}")
                    return cand
            except Exception:
                continue

    query = f"{profile.canonical_name} investor relations"
    results = duckduckgo_search(query, max_results=5)
    for r in results:
        url = r.get("url", "")
        if url and "investor" in url.lower():
            log.info(f"[annual] IR page from search: {url}")
            return url

    log.warning("[annual] Could not locate IR page — will search directly for PDF.")
    return ""


# ── PDF discovery ─────────────────────────────────────────────────────────────

def _search_annual_report_pdf(ir_url: str, profile: CompanyProfile) -> str:
    """Find the latest Annual Report PDF URL."""

    # 1. IR page
    if ir_url:
        soup = get_soup(ir_url)
        if soup:
            for a in soup.find_all("a", href=True):
                href = a.get("href", "")
                if ".pdf" in href.lower() and (
                    "annual" in href.lower() or "report" in href.lower()
                ):
                    pdf_url = urljoin(ir_url, href)
                    log.info(f"[annual] Found PDF on IR page: {pdf_url}")
                    return pdf_url

    # 2. Common report pages on company website
    if profile.website:
        base = profile.website.rstrip("/")
        for path in [
            "/investors", "/investor-relations", "/investors/reports",
            "/investors/reports/annual-reports", "/annual-reports",
            "/financials", "/reports",
        ]:
            page_url = base + path
            soup = get_soup(page_url)
            if not soup:
                continue
            for a in soup.find_all("a", href=True):
                href = a.get("href", "")
                if ".pdf" in href.lower() and (
                    "annual" in href.lower() or "report" in href.lower()
                ):
                    pdf_url = urljoin(page_url, href)
                    log.info(f"[annual] Found PDF via website crawl: {pdf_url}")
                    return pdf_url

    # 3. DuckDuckGo fallback
    site_hint = ""
    if profile.website:
        site_hint = profile.website.replace("https://", "").replace("http://", "").rstrip("/")

    queries = [
        f"{profile.canonical_name} annual report filetype:pdf",
        f"{profile.canonical_name} annual report 2024 pdf",
        f"{profile.canonical_name} annual report site:{site_hint} filetype:pdf" if site_hint else "",
    ]
    for query in filter(None, queries):
        for r in duckduckgo_search(query, max_results=10):
            url = r.get("url", "")
            if url.lower().endswith(".pdf"):
                log.info(f"[annual] PDF found via search: {url}")
                return url

    log.warning("[annual] No Annual Report PDF found.")
    return ""


# ── PDF download ──────────────────────────────────────────────────────────────

def _download_pdf(pdf_url: str) -> str:
    """Download PDF to a temp file. Returns path or empty string on failure."""
    try:
        resp = requests.get(pdf_url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        fd, path = tempfile.mkstemp(suffix=".pdf")
        with os.fdopen(fd, "wb") as f:
            f.write(resp.content)
        log.info(f"[annual] PDF downloaded to {path}")
        return path
    except Exception as e:
        log.error(f"[annual] Failed to download PDF {pdf_url}: {e}")
        return ""


# ── Text extraction ───────────────────────────────────────────────────────────

def _extract_relevant_text(pdf_path: str) -> str:
    """Extract keyword-matching paragraphs from the PDF (max 150 pages)."""
    try:
        doc = fitz.open(pdf_path)
        snippets = []
        for page_num in range(min(doc.page_count, 150)):
            page = doc.load_page(page_num)
            text = page.get_text("text")
            for para in re.split(r"\n{2,}", text):
                if any(kw in para.lower() for kw in KEYWORDS):
                    snippets.append(" ".join(para.split()))
            if len(snippets) > 30:
                break
        doc.close()
        return "\n\n".join(snippets)[:8000]
    except Exception as e:
        log.error(f"[annual] PDF text extraction failed: {e}")
        return ""


# ── LLM extraction ────────────────────────────────────────────────────────────

def _prompt_llm(profile: CompanyProfile, extracted_text: str) -> List[Claim]:
    """
    Extract structured claims from annual report text.
    Uses llama-3.1-8b-instant to stay within Groq free-tier token budget.
    Retries once on rate-limit with a 30s wait.
    """
    if not extracted_text:
        return []

    text = extracted_text[:_AR_TEXT_LIMIT]

    prompt = f"""Extract key facts from this annual report excerpt for {profile.canonical_name}.

Return a JSON object with key "claims" containing a list. Each claim has:
  field_name: one of: revenue, ebitda, pat, capacity, product, customer, export_mix, segment, capex, strategy, esg
  value: the exact numeric or textual value as stated
  source_url: ""
  source_name: "Annual Report PDF"
  confidence: "HIGH"
  notes: brief context (1 sentence)

Only include facts explicitly stated in the text. If nothing relevant, return {{"claims": []}}.

Excerpt:
---
{text}
---"""

    client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))

    for attempt in range(2):
        try:
            response = client.chat.completions.create(
                model=_AR_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                max_tokens=_AR_MAX_TOKENS,
                response_format={"type": "json_object"},
            )
            raw = response.choices[0].message.content.strip()
            data = json.loads(raw)
            if isinstance(data, dict):
                data = data.get("claims", [])

            claims = []
            for item in data:
                try:
                    claims.append(Claim.found(
                        field_name=item.get("field_name", "annual_report_fact"),
                        value=item.get("value", ""),
                        source_url=item.get("source_url", ""),
                        source_name="Annual Report PDF",
                        confidence=Confidence.HIGH,
                        raw_text=item.get("value", ""),
                        notes=item.get("notes"),
                    ))
                except Exception as e:
                    log.warning(f"[annual] Skipping malformed claim: {e}")
            return claims

        except Exception as e:
            err_str = str(e)
            is_rate_limit = "rate_limit_exceeded" in err_str or "429" in err_str
            if is_rate_limit and attempt == 0:
                log.warning("[annual] Rate limit — waiting 30s before retry...")
                time.sleep(30)
            else:
                log.error(f"[annual] LLM extraction failed: {e}")
                return []

    return []


# ── Entry point ───────────────────────────────────────────────────────────────

def run(profile: CompanyProfile) -> List[Claim]:
    """Stage 1E: Extract claims from the latest annual report PDF."""
    log.info(f"[annual] Starting Annual Report extraction for: {profile.canonical_name}")

    ir_page = _find_ir_page(profile)
    pdf_url = _search_annual_report_pdf(ir_page, profile)

    if not pdf_url:
        log.warning("[annual] No PDF URL found — aborting.")
        return []

    pdf_path = _download_pdf(pdf_url)
    if not pdf_path:
        return [Claim.not_found("annual_report", notes="Annual report PDF download failed")]

    extracted_text = _extract_relevant_text(pdf_path)
    if not extracted_text:
        log.warning("[annual] No relevant text extracted from PDF.")
        return []

    claims = _prompt_llm(profile, extracted_text)

    # Back-fill PDF URL on claims that didn't get one
    for c in claims:
        if not c.source_url:
            c.source_url = pdf_url

    log.info(f"[annual] Finished — produced {len(claims)} claims.")
    return claims