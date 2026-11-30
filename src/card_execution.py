"""One fixed-card selection; only its closed receipt may leave memory."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from src.auth_drivers.runtime_binding import RuntimeAuthBinding, capture_runtime_auth
from src.model_routing import TaskRoute, task_route_admission_detail


class ExecutionReceipt(BaseModel):
    """ArkScope's sent selection, not provider-attested identity. Nulls are legacy."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    auth_mode: Literal["api_key", "chatgpt_oauth", "claude_code_oauth"] | None = None


class CardExecutionAdmissionError(ValueError):
    """Preserve the closed model/task/auth admission detail through HTTP mapping."""

    def __init__(self, detail: dict[str, str]):
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class CardExecution:
    task: str
    provider: str
    model: str
    effort: str
    auth: RuntimeAuthBinding = field(repr=False, compare=False)

    @property
    def receipt(self) -> ExecutionReceipt:
        return ExecutionReceipt(
            provider=self.provider, model=self.model, effort=self.effort,
            auth_mode=self.auth.auth_mode,
        )


def capture_card_execution(
    task: str, route: TaskRoute, *, provider: str | None = None,
    model: str | None = None,
) -> CardExecution:
    """Snapshot the supplied complete route and auth, before gathering/scheduling.

    Overrides may repeat the saved selection, never substitute a different route.
    """
    provider = (provider or route.provider).lower()
    if provider not in ("openai", "anthropic"):
        raise CardExecutionAdmissionError({"code": "unknown_provider", "field": "provider"})
    if not route.model or route.source != "db":
        raise CardExecutionAdmissionError({"code": "model_required", "field": "model"})
    if provider != route.provider or (model is not None and model != route.model):
        raise CardExecutionAdmissionError({"code": "model_route_mismatch", "field": "model"})
    model, effort = route.model, route.effort
    detail = task_route_admission_detail(provider, model, effort, task=task)
    if detail is not None:
        raise CardExecutionAdmissionError(detail)
    return CardExecution(task, provider, model, effort, capture_runtime_auth(provider))
