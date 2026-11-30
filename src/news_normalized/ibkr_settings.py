"""Profile-owned IBKR news bounds; no environment or Gateway side effects."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, fields

IBKR_NEWS_SETTINGS_KEY = "news.ibkr.collection_settings"
PROVIDER_CODE = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,31}\Z")


@dataclass(frozen=True)
class IBKRNewsSettings:
    headline_initial_results: int = 50
    headline_timeout_seconds: int = 30
    body_timeout_seconds: int = 10
    request_retry_count: int = 1
    retry_delay_seconds: float = 2
    request_spacing_seconds: float = 0.5
    job_timeout_seconds: int = 3600
    provider_codes: tuple[str, ...] | None = None

    def to_dict(self) -> dict:
        out = asdict(self)
        out["provider_codes"] = list(self.provider_codes) if self.provider_codes is not None else None
        return out


def parse_ibkr_news_settings(value: str | dict | None) -> IBKRNewsSettings:
    if value is None:
        return IBKRNewsSettings()
    try:
        if isinstance(value, str):
            if len(value) > 8192:
                raise ValueError
            value = json.loads(value)
        if not isinstance(value, dict) or set(value) - {f.name for f in fields(IBKRNewsSettings)}:
            raise ValueError
        integer_bounds = {
            "headline_initial_results": (1, 300),
            "headline_timeout_seconds": (1, 3600), "body_timeout_seconds": (1, 3600),
            "request_retry_count": (0, 10), "job_timeout_seconds": (1, 86400),
        }
        number_bounds = {"retry_delay_seconds": (0, 3600), "request_spacing_seconds": (0.5, 3600)}
        for key, (low, high) in integer_bounds.items():
            if key in value and (type(value[key]) is not int or not low <= value[key] <= high):
                raise ValueError
        for key, (low, high) in number_bounds.items():
            if key in value and (type(value[key]) not in (int, float) or not math.isfinite(value[key]) or not low <= value[key] <= high):
                raise ValueError
        out = dict(value)
        codes = out.get("provider_codes")
        if codes is not None:
            if not isinstance(codes, list) or len(codes) > 64:
                raise ValueError
            if any(not isinstance(code, str) or not PROVIDER_CODE.fullmatch(code) for code in codes):
                raise ValueError
            if len(set(codes)) != len(codes):
                raise ValueError
            out["provider_codes"] = tuple(codes)
        return IBKRNewsSettings(**out)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("ibkr_news_settings_invalid") from None
