"""Tenant-scoped, non-secret communication and action policy configuration."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.models.conversation import Language

SUPPORTED_ACTIONS = frozenset(
    {"address_update", "reattempt", "prepaid", "rto"}
)
SUPPORTED_TONES = frozenset({"friendly", "formal"})


@dataclass(frozen=True)
class BrandSettings:
    brand_name: str | None = None
    tone: str = "friendly"
    allowed_actions: frozenset[str] = SUPPORTED_ACTIONS
    supported_languages: frozenset[Language] = frozenset(Language)
    default_language: Language = Language.EN


class BrandConfigProvider:
    def __init__(self, configs: dict[tuple[str, str], BrandSettings] | None = None) -> None:
        self._configs = dict(configs or {})

    @classmethod
    def from_json(cls, raw: str | None) -> BrandConfigProvider:
        if not raw:
            return cls()
        try:
            values = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("NDR_TENANT_BRAND_CONFIG_JSON must be valid JSON") from exc
        if not isinstance(values, dict):
            raise ValueError("brand configuration must be an object keyed by tenant")

        configs: dict[tuple[str, str], BrandSettings] = {}
        for tenant_id, brands in values.items():
            if not isinstance(tenant_id, str) or not tenant_id.strip():
                raise ValueError("brand configuration tenant IDs must be non-empty strings")
            if not isinstance(brands, dict):
                raise ValueError("each tenant brand configuration must be an object")
            for brand_key, settings in brands.items():
                if not isinstance(brand_key, str) or not brand_key.strip():
                    raise ValueError("brand configuration keys must be non-empty strings")
                if not isinstance(settings, dict):
                    raise ValueError("brand settings must be an object")
                configs[(tenant_id, brand_key.casefold())] = cls._parse_settings(settings)
        return cls(configs)

    @staticmethod
    def _parse_settings(values: dict[str, Any]) -> BrandSettings:
        allowed_fields = {
            "brand_name",
            "tone",
            "allowed_actions",
            "supported_languages",
            "default_language",
        }
        unknown = set(values) - allowed_fields
        if unknown:
            raise ValueError(f"unknown brand configuration fields: {', '.join(sorted(unknown))}")

        brand_name = values.get("brand_name")
        if brand_name is not None and (
            not isinstance(brand_name, str)
            or not brand_name.strip()
            or len(brand_name) > 100
        ):
            raise ValueError("brand_name must contain 1 to 100 characters")
        tone = values.get("tone", "friendly")
        if not isinstance(tone, str) or tone not in SUPPORTED_TONES:
            raise ValueError("tone must be friendly or formal")

        actions = values.get("allowed_actions", sorted(SUPPORTED_ACTIONS))
        if (
            not isinstance(actions, list)
            or any(not isinstance(action, str) for action in actions)
            or not set(actions).issubset(SUPPORTED_ACTIONS)
        ):
            raise ValueError("allowed_actions contains an unsupported action")
        language_values = values.get("supported_languages", [item.value for item in Language])
        if (
            not isinstance(language_values, list)
            or any(not isinstance(language, str) for language in language_values)
        ):
            raise ValueError("supported_languages must be a list of language codes")
        default_value = values.get("default_language", Language.EN.value)
        if not isinstance(default_value, str):
            raise ValueError("default_language must be a language code")
        try:
            languages = frozenset(Language(language) for language in language_values)
            default_language = Language(default_value)
        except ValueError as exc:
            raise ValueError("brand configuration contains an unsupported language") from exc
        if not languages or default_language not in languages:
            raise ValueError("default_language must be included in supported_languages")
        return BrandSettings(
            brand_name=brand_name.strip() if brand_name else None,
            tone=tone,
            allowed_actions=frozenset(actions),
            supported_languages=languages,
            default_language=default_language,
        )

    def get(self, tenant_id: str, brand: str | None) -> BrandSettings:
        if brand:
            configured = self._configs.get((tenant_id, brand.casefold()))
            if configured is not None:
                return configured
        return BrandSettings()


def apply_brand_tone(text: str, language: Language, tone: str) -> str:
    if tone != "formal":
        return text
    greetings = {
        Language.EN: ("Hi!", "Hello,"),
        Language.HI: ("नमस्ते!", "नमस्कार,"),
        Language.HINGLISH: ("Hi!", "Namaste,"),
        Language.TA: ("வணக்கம்!", "வணக்கம்."),
    }
    greeting, formal_greeting = greetings[language]
    return formal_greeting + text[len(greeting) :] if text.startswith(greeting) else text
