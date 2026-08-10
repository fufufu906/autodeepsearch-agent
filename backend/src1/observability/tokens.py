"""Explicit provider or estimated token and cost accounting."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from src1.observability.logging import log_event

UsageSource = Literal["provider", "estimated", "unavailable"]


@dataclass(frozen=True)
class TokenUsage:
    """One normalized LLM usage record."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    estimated_tokens: int | None = None
    cost_usd: Decimal | None = None
    usage_source: UsageSource = "unavailable"

    def json_safe(self) -> dict[str, Any]:
        """Return a serializable record without conflating estimates."""
        payload = asdict(self)
        payload["cost_usd"] = (
            float(self.cost_usd) if self.cost_usd is not None else None
        )
        return payload


class TokenUsageTracker:
    """Normalize usage and emit bounded per-operation metrics."""

    def __init__(
        self,
        *,
        metrics: Any,
        provider: str,
        model: str,
        pricing_path: Path | None,
        enable_estimation: bool,
    ) -> None:
        """Initialize provider identity, metrics, and optional pricing."""
        self.metrics = metrics
        self.provider = provider
        self.model = model
        self.enable_estimation = enable_estimation
        self._pricing = self._load_pricing(pricing_path)

    @staticmethod
    def _load_pricing(path: Path | None) -> dict[str, dict[str, Decimal]]:
        if path is None or not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            models = raw.get("models", {}) if isinstance(raw, dict) else {}
            return {
                str(model): {
                    str(key): Decimal(str(value))
                    for key, value in values.items()
                    if key in {"prompt_per_million_usd", "completion_per_million_usd"}
                }
                for model, values in models.items()
                if isinstance(values, dict)
            }
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return {}

    def record(
        self,
        *,
        run_id: str,
        operation: str,
        input_text: str = "",
        output_text: str = "",
        provider_usage: dict[str, Any] | None = None,
        status: str = "success",
    ) -> TokenUsage:
        """Record true provider usage when available, otherwise an estimate."""
        usage = self._normalize(provider_usage, input_text, output_text)
        if self.metrics is not None:
            self.metrics.observe_llm_usage(
                run_id=run_id,
                provider=self.provider,
                model=self.model,
                operation=operation,
                status=status,
                usage=usage.json_safe(),
            )
        log_event(
            "llm_usage_recorded",
            run_id=run_id,
            provider=self.provider,
            model=self.model,
            operation=operation,
            status=status,
            **usage.json_safe(),
        )
        return usage

    def _normalize(
        self,
        provider_usage: dict[str, Any] | None,
        input_text: str,
        output_text: str,
    ) -> TokenUsage:
        raw = provider_usage or {}
        prompt = _non_negative_int(raw.get("prompt_tokens"))
        completion = _non_negative_int(raw.get("completion_tokens"))
        total = _non_negative_int(raw.get("total_tokens"))
        if prompt is not None or completion is not None or total is not None:
            if total is None and prompt is not None and completion is not None:
                total = prompt + completion
            return TokenUsage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                cost_usd=self._cost(prompt, completion),
                usage_source="provider",
            )
        if self.enable_estimation:
            estimated = _estimate_tokens(input_text + output_text)
            return TokenUsage(estimated_tokens=estimated, usage_source="estimated")
        return TokenUsage()

    def _cost(
        self, prompt_tokens: int | None, completion_tokens: int | None
    ) -> Decimal | None:
        price = self._pricing.get(self.model)
        if not price or prompt_tokens is None or completion_tokens is None:
            return None
        prompt_rate = price.get("prompt_per_million_usd")
        completion_rate = price.get("completion_per_million_usd")
        if prompt_rate is None or completion_rate is None:
            return None
        million = Decimal(1_000_000)
        return (
            Decimal(prompt_tokens) * prompt_rate
            + Decimal(completion_tokens) * completion_rate
        ) / million


def _non_negative_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _estimate_tokens(text: str) -> int:
    """Apply the frozen CJK-plus-four-characters evaluation estimate."""
    cjk_chars = sum(
        "\u3400" <= character <= "\u9fff" or "\uf900" <= character <= "\ufaff"
        for character in text
    )
    return cjk_chars + math.ceil((len(text) - cjk_chars) / 4)
