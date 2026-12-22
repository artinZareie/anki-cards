import json
import logging
from pathlib import Path

from jinja2 import Environment
from openai import OpenAI

from german_cards.config import Settings
from german_cards.dwds import fetch_dwds_entry
from german_cards.fetcher import WordFetcher
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)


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
        context["schema"] = json.dumps(CardData.model_json_schema(), indent=2)
        env = Environment(autoescape=False)
        return env.from_string(raw_prompt).render(**context)

    def _complete(self, user_content: str, label: str) -> CardData:
        logger.info("Querying LLM (%s) for '%s'", self._model, label)
        kwargs = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": user_content},
            ],
            "response_format": CardData,
            "temperature": self._temperature,
        }
        if self._max_tokens is not None:
            kwargs["max_tokens"] = self._max_tokens
        response = self._client.beta.chat.completions.parse(**kwargs)
        parsed = response.choices[0].message.parsed
        if parsed is None:
            raise ValueError(f"No structured output returned for: {label}")
        logger.info("Generated %s card for '%s'", parsed.part_of_speech, parsed.word)
        return parsed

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
            prompt_path=settings.prompt.dwds_template_file,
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
