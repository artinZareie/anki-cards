from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from typing import Any

from openai import OpenAI

from german_cards.config import Settings

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)

_FILTER_SCHEMA: dict[str, Any] = {
    "title": "FilteredWords",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "selected": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Exact strings copied from the input list that satisfy the user's filter criteria.",
        }
    },
    "required": ["selected"],
}

FilterProgressCallback = Callable[[int, int, int], None]


def _normalize(word: str) -> str:
    return " ".join(word.strip().lower().split())


def filter_words_with_llm(
    words: Sequence[str],
    criteria: str,
    settings: Settings,
    *,
    batch_size: int = 120,
    on_batch: FilterProgressCallback | None = None,
) -> list[str]:
    """Use the configured LLM to filter a word list by natural-language criteria.

    Processes words in batches to stay well within local context limits, and
    only returns words that actually exist in the input list (preserving order).
    """
    clean_criteria = criteria.strip()
    if not clean_criteria or not words:
        return list(words)

    client = OpenAI(
        api_key=settings.llm_api_token.get_secret_value(),
        base_url=settings.llm.base_url,
    )

    system_prompt = (
        "You are a precise linguistic filter. "
        "You will receive a numbered list of words/phrases and a filter criterion. "
        "Return a JSON object with a single key `selected` containing ONLY the exact "
        "words/phrases from the input list that match the criterion. "
        "Do NOT invent new words, do NOT translate or alter spelling, and omit anything that does not match."
    )

    # Map normalized -> original for strict membership check
    selected_norms: set[str] = set()
    total_batches = (len(words) + batch_size - 1) // batch_size

    for batch_idx in range(total_batches):
        start = batch_idx * batch_size
        chunk = list(words[start : start + batch_size])
        chunk_norms = {_normalize(w) for w in chunk}

        numbered = "\n".join(f"{i}. {w}" for i, w in enumerate(chunk, start=1))
        user_prompt = (
            f"Profile/Language: {settings.profile}\n"
            f"Filter criterion: {clean_criteria}\n\n"
            f"Input list ({len(chunk)} items):\n{numbered}"
        )

        logger.info(
            "LLM filter batch %d/%d (%d words)...",
            batch_idx + 1,
            total_batches,
            len(chunk),
        )
        response = client.chat.completions.create(
            model=settings.llm.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "FilteredWords",
                    "strict": True,
                    "schema": _FILTER_SCHEMA,
                },
            },
            temperature=0.0,
        )
        raw = response.choices[0].message.content or "{}"
        cleaned = _CODE_FENCE_RE.sub("", raw).strip()
        parsed = json.loads(cleaned)
        picked = parsed.get("selected") if isinstance(parsed, dict) else []
        if isinstance(picked, list):
            for item in picked:
                if isinstance(item, str):
                    norm = _normalize(item)
                    if norm in chunk_norms:
                        selected_norms.add(norm)

        if on_batch is not None:
            on_batch(batch_idx + 1, total_batches, len(selected_norms))

    # Preserve original ordering & exact spelling
    result = [w for w in words if _normalize(w) in selected_norms]
    logger.info(
        "LLM filter matched %d/%d words for criteria: %s",
        len(result),
        len(words),
        clean_criteria,
    )
    return result
