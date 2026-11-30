"""Profile-owned article acquisition policy, independent of retention."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, field_validator, model_validator

from src.data_source_routing import DataSourcePolicyFailure, read_setting


ARTICLE_SETTINGS_KEY = "data_sources.sa_article_acquisition.settings"
SelectionLimit = Annotated[StrictInt, Field(ge=0, lt=2**53)]
LocalWindowTime = Annotated[StrictStr, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$", min_length=5, max_length=5)]


class ArticleAcquisitionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_articles_per_job: SelectionLimit = 0
    body_scope: Literal["all_retained", "current"] = "all_retained"
    body_lookback_days: SelectionLimit = 0
    comment_scope: Literal["current", "tracked", "alpha_picks_only"] = "current"
    comment_max_article_age_days: Annotated[StrictInt, Field(ge=0, le=3650)] = 60
    body_max_failures_per_item: SelectionLimit = 3
    body_retry_delay_seconds: Annotated[StrictInt, Field(ge=1, le=86400)] = 60
    comment_recent_scan_seconds: SelectionLimit = 60
    comment_large_thread_count: SelectionLimit = 200
    quick_sync_budget_seconds: SelectionLimit = 120
    comment_repair_interval_seconds: SelectionLimit = 900
    comment_repair_budget_seconds: SelectionLimit = 300
    comment_repair_no_progress_seconds: Annotated[StrictInt, Field(ge=0, le=3600)] = 60
    comment_repair_window_start: LocalWindowTime = "00:00"
    comment_repair_window_end: LocalWindowTime = "06:00"
    comment_repair_backoff_after: Annotated[StrictInt, Field(ge=1, le=100)] = 3
    comment_repair_backoff_seconds: Annotated[StrictInt, Field(ge=1, le=604800)] = 7200
    comment_repair_backoff_max_seconds: Annotated[StrictInt, Field(ge=1, le=604800)] = 86400

    @field_validator("comment_repair_no_progress_seconds")
    @classmethod
    def validate_no_progress_window(cls, value):
        if 0 < value < 30:
            raise ValueError("comment repair no-progress window must be zero or at least 30 seconds")
        return value

    @model_validator(mode="after")
    def validate_backoff_window(self):
        if self.comment_repair_backoff_max_seconds < self.comment_repair_backoff_seconds:
            raise ValueError("comment repair backoff cap must cover its initial delay")
        return self


def parse_article_settings(raw: str | None) -> ArticleAcquisitionSettings:
    if raw is None:
        return ArticleAcquisitionSettings()
    try:
        return ArticleAcquisitionSettings.model_validate_json(raw, strict=True)
    except (ValidationError, TypeError, ValueError) as exc:
        raise DataSourcePolicyFailure("sa_article_settings_invalid") from exc


def load_article_settings(dal=None) -> ArticleAcquisitionSettings:
    return parse_article_settings(read_setting(ARTICLE_SETTINGS_KEY, dal))


def article_settings_view(raw: str | None) -> dict:
    view = {"values": None, "defaults": ArticleAcquisitionSettings().model_dump(),
            "setting_source": "profile" if raw is not None else "default", "error_code": None}
    try:
        view["values"] = parse_article_settings(raw).model_dump()
    except DataSourcePolicyFailure as exc:
        view["error_code"] = exc.code
    return view
