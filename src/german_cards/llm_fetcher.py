import json

from jinja2 import Environment
from openai import OpenAI

from german_cards.config import Settings
from german_cards.fetcher import WordFetcher
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer


class LLMWordFetcher(WordFetcher):
    def __init__(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None = None,
    ) -> None:
        self._model = settings.llm.model
        self._temperature = settings.llm.temperature
        self._max_tokens = settings.llm.max_tokens
        self._system_prompt = self._build_system_prompt(settings, renderer)
        self._client = OpenAI(
            api_key=settings.llm_api_token.get_secret_value(),
            base_url=settings.llm.base_url,
        )

    def _build_system_prompt(
        self,
        settings: Settings,
        renderer: TemplateRenderer | None,
    ) -> str:
        raw_prompt = settings.prompt.template_file.read_text(encoding="utf-8")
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

    def fetch(self, word: str) -> CardData:
        kwargs = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": self._system_prompt},
                {"role": "user", "content": word},
            ],
            "response_format": CardData,
            "temperature": self._temperature,
        }
        if self._max_tokens is not None:
            kwargs["max_tokens"] = self._max_tokens
        response = self._client.beta.chat.completions.parse(**kwargs)
        parsed = response.choices[0].message.parsed
        if parsed is None:
            raise ValueError(f"No structured output returned for: {word}")
        return parsed
