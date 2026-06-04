# src/citation_engine.py
"""
citation_engine.py — Stage 2: Citation and Confidence Engine.

HONESTY CONTRACT
----------------
When LLM verification fails for a batch, this module does NOT silently pass
all claims through. It applies a rule-based fallback:
  - HIGH original confidence + trusted source  →  keep as HIGH
  - MEDIUM original confidence                 →  downgrade to LOW
  - LOW original confidence                    →  mark NOT_FOUND (drop)
"""
import os
import re
import json
import time
from typing import List
from groq import Groq
from src.utils.logger import get_logger
from src.utils.claim import Claim, Confidence
from src.utils.cache import get_cache
from src.utils.scraper import fetch_html

log = get_logger("citation_engine")

TRUSTED_SOURCE_KEYS = (
    "screener",
    "annual report",
    "nse",
    "bse",
    "mca",
    "official website",
)

# llama-3.1-8b-instant has a 6000 TPM *per-request* limit on the free tier.
# With batch_size=4 and 400 chars of source text each, a batch is ~1800 tokens — safe.
_VERIFY_MODEL = "llama-3.1-8b-instant"
_BATCH_SIZE = 4
_SOURCE_TEXT_MAX = 400   # chars — enough to verify a claim, won't blow the TPM cap

CITATION_PROMPT = """\
You are a strict fact-checker. For each claim, check whether source_text supports the value.

Confidence rules:
- HIGH: source_text clearly and directly supports the value.
- MEDIUM: source_text partially or indirectly supports the value.
- LOW: source_text is vague or weakly related.
- NOT_FOUND: source_text does NOT support the value, or source_text is empty.

Return ONLY a valid JSON array, one object per claim, with keys "id" and "confidence".

Claims:
{claims_json}
"""


def _is_trusted_source(claim: Claim) -> bool:
    src = (claim.source_name or "").lower()
    return any(k in src for k in TRUSTED_SOURCE_KEYS)


def _rule_based_fallback(claim: Claim) -> Confidence:
    """Applied when LLM is unavailable. Drops low-credibility claims."""
    if _is_trusted_source(claim):
        return claim.confidence
    if claim.confidence == Confidence.HIGH:
        return Confidence.MEDIUM
    if claim.confidence == Confidence.MEDIUM:
        return Confidence.LOW
    return Confidence.NOT_FOUND


def _fetch_source_text(url: str, raw_text: str = "") -> str:
    """Return the best available source text, capped at _SOURCE_TEXT_MAX chars."""
    if not url:
        return (raw_text or "")[:_SOURCE_TEXT_MAX]

    cached = get_cache(f"url::{url}")
    if cached and isinstance(cached, str):
        return cached[:_SOURCE_TEXT_MAX]

    # raw_text stored by the agent is already extracted — prefer it over a new fetch
    if raw_text:
        return raw_text[:_SOURCE_TEXT_MAX]

    try:
        html = fetch_html(url, delay=False)
        if html:
            text = re.sub(r"<[^>]+>", " ", html)
            text = re.sub(r"\s+", " ", text).strip()
            return text[:_SOURCE_TEXT_MAX]
    except Exception:
        pass
    return ""


def _call_groq(client: Groq, prompt: str, max_retries: int = 1) -> list | None:
    """
    Call Groq with one retry on rate-limit.
    Returns parsed JSON list or None on permanent failure.
    """
    for attempt in range(max_retries + 1):
        try:
            response = client.chat.completions.create(
                model=_VERIFY_MODEL,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
                max_tokens=200,   # {"id": N, "confidence": "X"} x 4 = tiny output
            )
            raw = response.choices[0].message.content.strip()
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            return json.loads(raw.strip())

        except Exception as e:
            err_str = str(e)
            is_rate_limit = "rate_limit_exceeded" in err_str or "429" in err_str
            is_too_large = "413" in err_str or "Request too large" in err_str

            if is_too_large:
                log.error(f"[Stage 2] Request too large even after truncation: {e}")
                return None

            if is_rate_limit and attempt < max_retries:
                wait = 65
                log.warning(f"[Stage 2] Rate limit — waiting {wait}s (attempt {attempt + 1})...")
                time.sleep(wait)
            else:
                log.error(f"[Stage 2] LLM call failed: {e}")
                return None

    return None


def verify_claims(claims: List[Claim]) -> List[Claim]:
    """
    Verify claims against source text.
    Trusted-source claims skip LLM.
    All others go through LLM in small batches; rule-based fallback if LLM fails.
    """
    if not claims:
        return []

    client = Groq(api_key=os.environ.get("GROQ_API_KEY", ""))
    verified_claims: List[Claim] = []
    llm_needed: List[Claim] = []

    for claim in claims:
        if _is_trusted_source(claim):
            if claim.is_verified():
                verified_claims.append(claim)
        else:
            llm_needed.append(claim)

    log.info(
        f"[Stage 2] {len(claims)} claims — "
        f"{len(verified_claims)} trusted (skip LLM), "
        f"{len(llm_needed)} need LLM verification."
    )

    for i in range(0, len(llm_needed), _BATCH_SIZE):
        batch = llm_needed[i : i + _BATCH_SIZE]

        batch_for_llm = [
            {
                "id": idx,
                "field_name": claim.field_name,
                "value": str(claim.value)[:150],
                "source_name": claim.source_name,
                "source_text": _fetch_source_text(
                    claim.source_url or "",
                    raw_text=claim.raw_text or "",
                ),
            }
            for idx, claim in enumerate(batch)
        ]

        prompt = CITATION_PROMPT.format(
            claims_json=json.dumps(batch_for_llm, indent=2)
        )

        results = _call_groq(client, prompt)

        if results is not None:
            for res in results:
                idx = res.get("id")
                new_conf = res.get("confidence", "LOW")
                if idx is not None and 0 <= idx < len(batch):
                    try:
                        batch[idx].confidence = Confidence(new_conf)
                    except ValueError:
                        batch[idx].confidence = Confidence.LOW
        else:
            log.warning(
                "[Stage 2] LLM unavailable — rule-based fallback "
                "(LOW web-search claims dropped)."
            )
            for claim in batch:
                claim.confidence = _rule_based_fallback(claim)

        for claim in batch:
            if claim.is_verified():
                verified_claims.append(claim)

    dropped = len(claims) - len(verified_claims)
    log.info(
        f"[Stage 2] Done. {len(verified_claims)}/{len(claims)} verified "
        f"({dropped} dropped as unverifiable)."
    )
    return verified_claims