# src/utils/dedup.py
import re
from .claim import Claim

# Fields where the field_name alone is the unique key (one value per metric per FY)
_FINANCIAL_PREFIXES = (
    "revenue_", "ebitda_", "net_profit_", "opm_", "eps_",
    "market_cap", "net_debt_", "roce", "roe", "stock_pe",
    "financial_", "industry_",
)


def _is_financial(field_name: str) -> bool:
    return any(field_name.lower().startswith(p) for p in _FINANCIAL_PREFIXES)


def _normalise(value: str) -> str:
    """Strip punctuation/case for fuzzy narrative matching."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())[:80]


def deduplicate_claims(claims: list) -> list:
    financial_best: dict = {}   # field_name → best Claim
    narrative_best: dict = {}   # (field_name, normalised_value) → best Claim

    for claim in claims:
        if not claim.is_verified():
            continue

        if _is_financial(claim.field_name):
            key = claim.field_name.lower()
            existing = financial_best.get(key)
            if existing is None or _score(claim) > _score(existing):
                financial_best[key] = claim
        else:
            key = (claim.field_name.lower(), _normalise(claim.value or ""))
            existing = narrative_best.get(key)
            if existing is None or _score(claim) > _score(existing):
                narrative_best[key] = claim

    return list(financial_best.values()) + list(narrative_best.values())


def _score(claim) -> int:
    score = {"HIGH": 100, "MEDIUM": 50, "LOW": 10}.get(claim.confidence.value, 0)
    score += claim.source_score()
    score += min(len(claim.raw_text or ""), 500)   # cap raw_text bonus
    return score