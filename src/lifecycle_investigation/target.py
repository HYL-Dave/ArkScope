"""Public target binding, independent of case/SEC/SA existence."""

from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.security_lifecycle_listing_evidence import _FACT_SECURITY_CLASSES, _FACT_VENUES
from src.security_lifecycle_provider_store import ProviderCheckStore
from src.security_lifecycle_review import now


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    ticker: str = Field(pattern=r"^[A-Z0-9]{1,8}(?:[ .-][A-Z0-9]{1,8})?$", max_length=20)
    issuer_name: str | None = Field(default=None, min_length=1, max_length=240)
    security_class: str | None = Field(default=None, min_length=1, max_length=120)
    venue: str | None = Field(default=None, min_length=1, max_length=120)
    issuer_cik: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    composite_figi: str | None = Field(default=None, pattern=r"^[A-Z0-9]{12}$")
    identity_status: Literal["observed", "needs_lookup", "conflicting"] = "needs_lookup"
    as_of: str

    @field_validator("as_of")
    @classmethod
    def canonical_date(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("target_date")
        return value


def target_snapshot(service, ticker, *, market_path=None, sa_path=None, conn=None):
    Target(ticker=ticker, as_of=now(service)[:10])
    sources = service._read_service.sources_by_ticker()
    if sources is None:
        raise ValueError("tracking_state_unavailable")
    if ticker not in sources or not sources[ticker]:
        raise ValueError("target_not_tracked")
    if conn is None:
        with service._profile_connection(write=False) as owned:
            check = ProviderCheckStore.latest_for_connection(owned, ticker)
    else:
        check = ProviderCheckStore.latest_for_connection(conn, ticker)
    locators = [row["source_locator"] for row in (check["evidence"] if check else [])
        if row["kind"] == "listing_directory_snapshot" and row["source_locator"].get("candidate_ticker") == ticker]
    names = set()
    if sa_path is not None and Path(sa_path).is_file():
        try:
            with closing(sqlite3.connect(Path(sa_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as sa:
                names = {row[0].strip() for row in sa.execute("SELECT DISTINCT company FROM sa_alpha_picks WHERE symbol=? AND company<>''", (ticker,)) if row[0].strip()}
        except sqlite3.Error:
            pass  # Optional public name hint; identity stays explicitly unresolved.
    values = {"issuer_name": names,
        "issuer_cik": {row["issuer_cik"] for row in locators if row.get("issuer_cik")},
        "composite_figi": {row["composite_figi"] for row in locators if row.get("composite_figi")},
        "security_class": {_FACT_SECURITY_CLASSES[row["security_type"]].replace("_", " ") for row in locators if row.get("security_type") in _FACT_SECURITY_CLASSES},
        "venue": {_FACT_VENUES[row["primary_exchange"]] for row in locators if row.get("primary_exchange") in _FACT_VENUES}}
    # Historical display names are hints, not competing security identifiers.
    conflict = any(len(values[key]) > 1 for key in ("issuer_cik", "composite_figi", "security_class", "venue"))
    return Target(ticker=ticker, as_of=now(service)[:10],
        identity_status="conflicting" if conflict else "observed" if all(len(values[key]) == 1 for key in ("issuer_name", "security_class", "venue")) else "needs_lookup",
        **{key: next(iter(items)) if len(items) == 1 else None for key, items in values.items()})


def provider_observations(conn, ticker):
    check = ProviderCheckStore.latest_for_connection(conn, ticker)
    if check is None:
        return {"observed_at": None, "listings": [], "gaps": ["structured_check_missing"]}, None
    fields = ("candidate_ticker", "listing_status", "primary_exchange", "security_type", "market", "snapshot_complete", "delisted_utc", "provider_last_updated_utc", "directory")
    providers = {"massive_reference": "massive", "eodhd_symbol_directory": "eodhd", "nasdaq_symbol_directory": "nasdaq"}
    listings = [{key: row["source_locator"].get(key) for key in fields} | {"observed_at": row["retrieved_at"], "provider": providers[row["adapter"]]}
        for row in check["evidence"] if row["kind"] == "listing_directory_snapshot"]
    return {"observed_at": check["at"], "listings": listings,
            "gaps": list(check.get("blockers", ()))}, check["digest"]
