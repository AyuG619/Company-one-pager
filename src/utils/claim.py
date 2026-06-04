"""
claim.py — Core data model for a single sourced claim.

Every piece of information collected by any agent must be wrapped
in a Claim before it can be used downstream. This enforces the
rule: no source = no claim.
"""

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional
import json


class Confidence(str, Enum):
    HIGH   = "HIGH"    # Found on company's own domain or official filing
    MEDIUM = "MEDIUM"  # Found on credible third-party (NSE, BSE, Reuters, ET)
    LOW    = "LOW"     # Inferred or found on lower-credibility source
    NOT_FOUND = "NOT_FOUND"  # Could not be verified — will be dropped from output

SOURCE_PRIORITY = {
    "official website": 100,
    "annual report": 100,
    "nse": 95,
    "bse": 95,
    "mca": 95,
    "screener": 85,
    "reuters": 80,
    "moneycontrol": 75,
    "business-standard": 75,
    "livemint": 75,
    "wikipedia": 50,
}

@dataclass
class Claim:
    """
    A single verifiable statement about a company.

    Fields
    ------
    field_name  : logical key, e.g. "revenue_fy24", "product_1", "overview_line_1"
    value       : the actual data — string, number, or None if NOT_FOUND
    source_url  : exact URL where this was found (required unless NOT_FOUND)
    source_name : human-readable source label, e.g. "Bharat Forge Annual Report FY24"
    confidence  : HIGH / MEDIUM / LOW / NOT_FOUND
    raw_text    : the snippet of source text this was extracted from (for audit)
    notes       : optional extra context
    """
    field_name:  str
    value:       Optional[str]
    source_url:  Optional[str]
    source_name: Optional[str]
    confidence:  Confidence
    raw_text:    Optional[str] = None
    notes:       Optional[str] = None

    # ------------------------------------------------------------------ #
    # Convenience constructors                                             #
    # ------------------------------------------------------------------ #

    @classmethod
    def found(
        cls,
        field_name: str,
        value: str,
        source_url: str,
        source_name: str,
        confidence: Confidence,
        raw_text: str = None,
        notes: str = None,
    ) -> "Claim":
        """Create a claim that was successfully sourced."""
        return cls(
            field_name=field_name,
            value=value,
            source_url=source_url,
            source_name=source_name,
            confidence=confidence,
            raw_text=raw_text,
            notes=notes,
        )

    @classmethod
    def not_found(cls, field_name: str, notes: str = None) -> "Claim":
        """
        Explicitly record that this field could not be verified.
        Used in the output as 'Not available in public sources.'
        """
        return cls(
            field_name=field_name,
            value=None,
            source_url=None,
            source_name=None,
            confidence=Confidence.NOT_FOUND,
            notes=notes,
        )

    # ------------------------------------------------------------------ #
    # Helpers                                                              #
    # ------------------------------------------------------------------ #

    def is_verified(self) -> bool:
        return self.confidence != Confidence.NOT_FOUND and self.value is not None
    
    def source_score(self) -> int:

        source = (self.source_name or "").lower()

        for key, score in SOURCE_PRIORITY.items():

            if key in source:
                return score

        return 25

    def citation_tag(self) -> str:
        """Inline citation string for the one-pager output."""
        if not self.is_verified():
            return "[Not available in public sources]"
        return f"[Source: {self.source_name} | {self.confidence.value} confidence]"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["confidence"] = self.confidence.value
        return d

    def __repr__(self) -> str:
        return (
            f"Claim({self.field_name!r}, "
            f"confidence={self.confidence.value}, "
            f"value={str(self.value)[:60]!r})"
        )
