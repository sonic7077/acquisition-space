"""Pluggable CostDriver abstraction (reserved with NullCostDriver for Phase 1)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class CostEstimate:
    provider_cost_raw: float | None = None
    provider_unit: str = ''
    cny_cost: float | None = None
    source: str = 'unimplemented'


class CostDriver(Protocol):
    provider: str

    def estimate(self, sub_calls: list[dict], funding_batches: list[dict]) -> CostEstimate | None:
        """Return None when cost conversion is not yet enabled for this provider."""
        ...


class NullCostDriver:
    """Default placeholder driver: preserves raw usage metrics while leaving CNY/USD cost empty."""

    def __init__(self, provider: str):
        self.provider = provider

    def estimate(self, sub_calls: list[dict], funding_batches: list[dict]) -> CostEstimate | None:
        return None


class CostDriverRegistry:
    def __init__(self) -> None:
        self._drivers: dict[str, CostDriver] = {}

    def register(self, driver: CostDriver) -> None:
        self._drivers[driver.provider] = driver

    def get(self, provider: str) -> CostDriver:
        return self._drivers.get(provider) or NullCostDriver(provider)

    def estimate_operation(self, sub_calls: list[dict], funding_batches: list[dict]) -> dict[str, float | None]:
        """Compute reserved AI/external/total CNY cost columns (None when drivers are inactive)."""
        ai_providers = {'apikey_fan_text', 'apikey_fan_image', 'cloud_asr', 'minimax_tts', 'chanjing'}
        ai_sum = 0.0
        ext_sum = 0.0
        has_ai_cost = False
        has_ext_cost = False

        by_provider: dict[str, list[dict]] = {}
        for call in sub_calls:
            by_provider.setdefault(str(call.get('provider') or ''), []).append(call)

        for provider, calls in by_provider.items():
            est = self.get(provider).estimate(calls, [b for b in funding_batches if b.get('provider') == provider])
            if est is None or est.cny_cost is None:
                continue
            if provider in ai_providers:
                ai_sum += float(est.cny_cost)
                has_ai_cost = True
            else:
                ext_sum += float(est.cny_cost)
                has_ext_cost = True

        ai_cny = round(ai_sum, 4) if has_ai_cost else None
        ext_cny = round(ext_sum, 4) if has_ext_cost else None
        total_cny = round((ai_sum if has_ai_cost else 0.0) + (ext_sum if has_ext_cost else 0.0), 4) if (has_ai_cost or has_ext_cost) else None
        return {
            'ai_cost_cny': ai_cny,
            'external_cost_cny': ext_cny,
            'total_cost_cny': total_cny,
        }


default_cost_drivers = CostDriverRegistry()
for _prov in (
    'apikey_fan_text',
    'apikey_fan_image',
    'cloud_asr',
    'minimax_tts',
    'chanjing',
    'tikhub',
    'justoneapi',
    '302ai',
):
    default_cost_drivers.register(NullCostDriver(_prov))
