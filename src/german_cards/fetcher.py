from abc import ABC, abstractmethod
from collections.abc import Sequence

from german_cards.config import FetchMode, Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer


class WordFetcher(ABC):
    @abstractmethod
    def fetch(self, word: str) -> CardData:
        raise NotImplementedError

    def fetch_many(self, words: Sequence[str]) -> list[CardData]:
        return [self.fetch(word) for word in words]


def create_fetcher(
    settings: Settings,
    renderer: TemplateRenderer | None = None,
) -> WordFetcher:
    if settings.method.method == FetchMode.LLM_FETCH:
        from german_cards.llm_fetcher import LLMWordFetcher

        return LLMWordFetcher(settings, renderer=renderer)
    raise NotImplementedError(f"Unsupported fetch method: {settings.method.method}")
