"""Compatibility facade re-exporting AI adapters and services."""

from __future__ import annotations

from photo_organizer.adapters.ai_agy_client import (
    DEFAULT_AGY_MODEL,
    classify_with_agy,
    heuristic_classify,
)
from photo_organizer.adapters.ai_gemini_client import (
    GeminiClassifier,
    TokenBucket,
    mask_api_key,
)
from photo_organizer.adapters.ai_people_context import resolve_folder_whitelisted_people
from photo_organizer.config import is_standard_agy_binary, resolve_cli_binary
from photo_organizer.services.ai_debate_service import debate_folder_batch_with_agy
from photo_organizer.services.ai_tree_optimizer import (
    generate_tree_ai_suggestions,
    suggest_tree_optimizations,
)

__all__ = [
    "DEFAULT_AGY_MODEL",
    "GeminiClassifier",
    "TokenBucket",
    "classify_with_agy",
    "debate_folder_batch_with_agy",
    "generate_tree_ai_suggestions",
    "heuristic_classify",
    "is_standard_agy_binary",
    "mask_api_key",
    "resolve_cli_binary",
    "resolve_folder_whitelisted_people",
    "suggest_tree_optimizations",
]
