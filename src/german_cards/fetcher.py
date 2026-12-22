import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence

from german_cards.config import FetchMode, Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)


class WordFetcher(ABC):
    @abstractmethod
    def fetch(self, word: str) -> CardData:
        raise NotImplementedError

    def fetch_many(self, words: Sequence[str]) -> list[CardData]:
        total = len(words)
        cards: list[CardData] = []
        for idx, word in enumerate(words, start=1):
            logger.info("[%d/%d] Fetching '%s'", idx, total, word)
            cards.append(self.fetch(word))
        return cards


def create_fetcher(
    settings: Settings,
    renderer: TemplateRenderer | None = None,
) -> WordFetcher:
    if settings.method.method == FetchMode.LLM_FETCH:
        from german_cards.llm_fetcher import LLMWordFetcher

        return LLMWordFetcher(settings, renderer=renderer)
    if settings.method.method == FetchMode.DICTIONARY_FETCH:
        from german_cards.llm_fetcher import DWDSLLMWordFetcher

        return DWDSLLMWordFetcher(settings, renderer=renderer)
    raise NotImplementedError(f"Unsupported fetch method: {settings.method.method}")
