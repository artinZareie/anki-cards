from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed

from german_cards.cache import JsonlCache
from german_cards.config import FetchMode, ScraperType, Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str, bool, CardData], None]


class WordFetcher(ABC):
    @abstractmethod
    def fetch(self, word: str) -> CardData:
        raise NotImplementedError

    def fetch_many(
        self,
        words: Sequence[str],
        workers: int = 1,
        cache: JsonlCache | None = None,
        *,
        ignore_cache_reads: bool = False,
        on_progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[CardData]:
        total = len(words)
        results: dict[int, CardData] = {}
        pending: list[tuple[int, str]] = []
        done = 0

        for idx, word in enumerate(words):
            if cancel_event is not None and cancel_event.is_set():
                break
            cached = (
                cache.get(word)
                if (cache is not None and not ignore_cache_reads)
                else None
            )
            if cached is not None:
                results[idx] = cached
                done += 1
                if on_progress is not None:
                    on_progress(done, total, word, True, cached)
            else:
                pending.append((idx, word))

        if results:
            logger.info("Cache hit for %d/%d words", len(results), total)

        if not pending or (cancel_event is not None and cancel_event.is_set()):
            return [results[i] for i in sorted(results)]

        def _run(word: str) -> CardData:
            card = self.fetch(word)
            if cache is not None:
                cache.set(word, card)
            return card

        if workers <= 1:
            for idx, word in pending:
                if cancel_event is not None and cancel_event.is_set():
                    break
                logger.info("[%d/%d] Fetching '%s'", done + 1, total, word)
                card = _run(word)
                results[idx] = card
                done += 1
                if on_progress is not None:
                    on_progress(done, total, word, False, card)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {
                    pool.submit(_run, word): (idx, word)
                    for idx, word in pending
                }
                for future in as_completed(future_map):
                    if cancel_event is not None and cancel_event.is_set():
                        for f in future_map:
                            f.cancel()
                        break
                    idx, word = future_map[future]
                    card = future.result()
                    results[idx] = card
                    done += 1
                    logger.info("[%d/%d] Completed '%s'", done, total, word)
                    if on_progress is not None:
                        on_progress(done, total, word, False, card)

        return [results[i] for i in sorted(results)]


def create_fetcher(
    settings: Settings,
    renderer: TemplateRenderer | None = None,
) -> WordFetcher:
    if settings.method.method == FetchMode.LLM_FETCH:
        from german_cards.llm_fetcher import LLMWordFetcher

        return LLMWordFetcher(settings, renderer=renderer)
    if settings.method.method == FetchMode.DICTIONARY_FETCH:
        if settings.method.scraper == ScraperType.CAMBRIDGE:
            from german_cards.llm_fetcher import CambridgeLLMWordFetcher

            return CambridgeLLMWordFetcher(settings, renderer=renderer)
        from german_cards.llm_fetcher import DWDSLLMWordFetcher

        return DWDSLLMWordFetcher(settings, renderer=renderer)
    raise NotImplementedError(f"Unsupported fetch method: {settings.method.method}")
