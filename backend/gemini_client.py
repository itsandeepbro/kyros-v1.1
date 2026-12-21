"""Compatibility facade delegating Gemini & multi-provider calls to backend.providers."""

from __future__ import annotations

from typing import Any, Dict, List

from .config import SecretStore, validate_endpoint_url as validate_custom_endpoint
from .providers import (
    fetch_provider_models,
    stream_anthropic_chat,
    stream_gemini_chat,
    stream_openai_compat_chat,
    stream_provider_chat,
)

GEMINI_MODELS = [
    {"id": "gemini-3.5-flash-lite", "provider": "gemini", "label": "Gemini 3.5 Flash-Lite", "note": "Fast free-tier · high reliability"},
    {"id": "gemini-3.1-flash-lite", "provider": "gemini", "label": "Gemini 3.1 Flash-Lite", "note": "High RPM free-tier"},
    {"id": "gemini-3-flash-preview", "provider": "gemini", "label": "Gemini 3 Flash Preview", "note": "Balanced reasoning & speed"},
    {"id": "gemini-4-helium", "provider": "gemini", "label": "Gemini 4 Helium", "note": "Free-tier conversational model"},
]


def list_available_models(secrets: SecretStore, openai_base_url: str) -> List[Dict[str, Any]]:
    has_gemini = bool(secrets.get_key("gemini_api_key"))
    has_openai = bool(secrets.get_key("openai_api_key"))
    models: List[Dict[str, Any]] = []
    for m in GEMINI_MODELS:
        models.append({
            **m,
            "available": has_gemini,
            "supports_research": True,
            "status_text": "Ready" if has_gemini else "Gemini API key missing",
        })
    models.append({
        "id": "llama3.2",
        "provider": "openai",
        "label": "Local / OpenAI-Compatible",
        "note": "Custom or loopback Ollama endpoint",
        "available": has_openai,
        "supports_research": True,
        "status_text": f"Endpoint: {openai_base_url}" if has_openai else "Configure endpoint/key",
    })
    return models


__all__ = [
    "fetch_provider_models",
    "list_available_models",
    "stream_anthropic_chat",
    "stream_gemini_chat",
    "stream_openai_compat_chat",
    "stream_provider_chat",
    "validate_custom_endpoint",
]
