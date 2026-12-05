"""Data contract and text matching for archived findings."""

from datetime import date, datetime
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


_DATE_TEXT_DESCRIPTION = (
    "A bare calendar date copied verbatim from a cited event passage, not a whole sentence. "
    "For example February 17, 2142 or 2142-02-17; omit prefixes such as Published or effective, "
    "time-of-day and timezone. Map that exact date to the corresponding YYYY-MM-DD field. "
    "If the source provides only a relative date or the date is not established, use null, not a guess."
)


class FindingCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    source_id: str = Field(pattern=r"^source-[1-9][0-9]*$")
    quote: str = Field(min_length=1, max_length=16000, description=(
        "One unique contiguous verbatim span of ONE supplied source passage. Preserve whitespace, "
        "punctuation and spelling. No ellipsis, paraphrase or joined fragments unless literally present "
        "in the passage. Use separate citations for separate spans."
    ))
    supports: list[Literal[
        "security_identity", "listing_ended", "active_listing", "active_otc",
        "same_security_continuation", "effective_date", "announcement_date",
        "acquisition_announced", "contradiction",
    ]] = Field(min_length=1, description=(
        "Claims this exact quotation supports for the target security, not other instruments of the issuer. "
        "Event quotations must name the target security class and have an issuer/symbol identity anchor. "
        "For effective_date, include the listing_ended or same_security_continuation claim and its actual "
        "date in that same event quotation."
    ))


class WebFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    source_ticker: str = Field(min_length=1, max_length=20)
    issuer_name: str = Field(min_length=1, max_length=240)
    security_class: str = Field(min_length=1, max_length=120)
    venue: str = Field(min_length=1, max_length=120)
    event_kind: Literal["listing_ended", "symbol_continuation", "active_listing", "acquisition_announced", "trading_suspended", "unresolved"]
    timing: Literal["completed", "scheduled", "unknown"]
    successor_ticker: str | None = Field(default=None, pattern=r"^[A-Z0-9]{1,8}(?:[ .-][A-Z0-9]{1,8})?$", max_length=20)
    effective_date: str | None = None
    effective_date_text: str | None = Field(default=None, max_length=120, description=_DATE_TEXT_DESCRIPTION)
    announcement_date: str | None = None
    announcement_date_text: str | None = Field(default=None, max_length=120, description=_DATE_TEXT_DESCRIPTION)
    summary: str = Field(min_length=1, max_length=2000)
    contradictions: list[str]
    unresolved_conditions: list[str]
    citations: list[FindingCitation]

    @field_validator("effective_date", "announcement_date")
    @classmethod
    def canonical_date(cls, value):
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError("source_date")
        return value

    @field_validator("summary", "source_ticker", "issuer_name", "security_class", "venue")
    @classmethod
    def nonblank(cls, value):
        if value != value.strip() or not value or any(ord(character) < 32 for character in value):
            raise ValueError("finding_text")
        return value


def _contains(quote: str, phrase: str, *, symbol=False) -> bool:
    boundary = r"A-Za-z0-9.\-" if symbol else r"\w"
    return re.search(rf"(?<![{boundary}]){re.escape(phrase)}(?![{boundary}])", quote, flags=re.IGNORECASE) is not None


def _date_text(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    for pattern in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%B %d %Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    return None
