from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from jinja2 import Environment
from openai import OpenAI

from german_cards.config import Settings
from german_cards.cambridge import fetch_cambridge_entry
from german_cards.dwds import fetch_dwds_entry
from german_cards.fetcher import WordFetcher
from german_cards.models import CardData, load_card_schema
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _parse_json_content(raw: str) -> dict[str, Any]:
    cleaned = _CODE_FENCE_RE.sub("", raw).strip()
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
    return parsed


class LLMWordFetcher(WordFetcher):
    def __init__(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None = None,
        prompt_path: Path | None = None,
    ) -> None:
        self._model = settings.llm.model
        self._temperature = settings.llm.temperature
        self._max_tokens = settings.llm.max_tokens
        self._schema = load_card_schema(settings.style.schema_file)
        self._key_field = settings.style.key_field
        self._tag_field = settings.style.tag_field
        target_prompt = prompt_path or settings.prompt.template_file
        self._system_prompt = self._build_system_prompt(settings, renderer, target_prompt)
        self._client = OpenAI(
            api_key=settings.llm_api_token.get_secret_value(),
            base_url=settings.llm.base_url,
        )

    def _build_system_prompt(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None,
        prompt_path: Path,
    ) -> str:
        raw_prompt = prompt_path.read_text(encoding="utf-8")
        context = (
            renderer.prompt_context()
            if renderer is not None
            else {
                "front_template": settings.style.front_file.read_text(encoding="utf-8").strip(),
                "back_template": settings.style.back_file.read_text(encoding="utf-8").strip(),
                "css": settings.style.css_file.read_text(encoding="utf-8").strip(),
            }
        )
        context["schema"] = json.dumps(self._schema, indent=2, ensure_ascii=False)
        env = Environment(autoescape=False)
        return env.from_string(raw_prompt).render(**context)

    def _complete(self, user_content: str, label: str) -> CardData:
        logger.info("Querying LLM (%s) for '%s'", self._model, label)
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": user_content},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": str(self._schema.get("title", "CardData")),
                    "strict": True,
                    "schema": self._schema,
                },
            },
            "temperature": self._temperature,
        }
        if self._max_tokens is not None:
            kwargs["max_tokens"] = self._max_tokens
        response = self._client.chat.completions.create(**kwargs)
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise RuntimeError(
                f"LLM response truncated (context/token limit reached) for '{label}'. "
                "Increase llama-server -c (with --kv-unified) or max_tokens."
            )
        raw_content = choice.message.content
        if not raw_content:
            raise ValueError(f"Empty response returned for: {label}")
        data = _parse_json_content(raw_content)
        card = CardData.from_dict(data, schema=self._schema)
        logger.info("Generated %s card for '%s'", card.tag_value(self._tag_field) or "generic", card.key(self._key_field) or label)
        return card

    def fetch(self, word: str) -> CardData:
        return self._complete(word, label=word)


class DWDSLLMWordFetcher(LLMWordFetcher):
    def __init__(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None = None,
    ) -> None:
        super().__init__(
            settings,
            renderer=renderer,
            prompt_path=settings.prompt.scrape_template_file,
        )
        self._dwds_base_url = settings.dwds.base_url
        self._dwds_timeout = settings.dwds.timeout
        self._dwds_max_examples = settings.dwds.max_examples

    def fetch(self, word: str) -> CardData:
        entry = fetch_dwds_entry(
            word,
            base_url=self._dwds_base_url,
            timeout=self._dwds_timeout,
            max_examples=self._dwds_max_examples,
        )
        return self._complete(entry.to_prompt_text(), label=word)


class CambridgeLLMWordFetcher(LLMWordFetcher):
    def __init__(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None = None,
    ) -> None:
        super().__init__(
            settings,
            renderer=renderer,
            prompt_path=settings.prompt.scrape_template_file,
        )
        self._cambridge_base_url = settings.cambridge.base_url
        self._cambridge_pron_url = settings.cambridge.pronunciation_url
        self._cambridge_timeout = settings.cambridge.timeout
        self._cambridge_max_examples = settings.cambridge.max_examples

    def fetch(self, word: str) -> CardData:
        entry = fetch_cambridge_entry(
            word,
            base_url=self._cambridge_base_url,
            pronunciation_url=self._cambridge_pron_url,
            timeout=self._cambridge_timeout,
            max_examples=self._cambridge_max_examples,
        )
        return self._complete(entry.to_prompt_text(), label=word)
