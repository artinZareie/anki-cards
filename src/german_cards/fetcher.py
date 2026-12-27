from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from german_cards.cache import JsonlCache
from german_cards.config import Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str, bool, CardData], None]
FetcherFactory = Callable[[Settings, TemplateRenderer | None], "WordFetcher"]


@dataclass(frozen=True)
class FetcherSpec:
    id: str
    label: str
    factory: FetcherFactory


_FETCHER_REGISTRY: dict[str, FetcherSpec] = {}
_BUILTINS_LOADED = False


def register_fetcher(engine_id: str, label: str, factory: FetcherFactory) -> None:
    """Register a fetch engine so both CLI and GUI discover it automatically."""
    key = engine_id.strip().lower()
    _FETCHER_REGISTRY[key] = FetcherSpec(id=key, label=label, factory=factory)


def _ensure_builtin_fetchers() -> None:
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    _BUILTINS_LOADED = True
    from german_cards.llm_fetcher import (
        CambridgeLLMWordFetcher,
        DWDSLLMWordFetcher,
        LLMWordFetcher,
    )

    register_fetcher("dwds", "DWDS Scrape + LLM", lambda s, r: DWDSLLMWordFetcher(s, renderer=r))
    register_fetcher("cambridge", "Cambridge Dictionary + LLM", lambda s, r: CambridgeLLMWordFetcher(s, renderer=r))
    register_fetcher("llm", "Direct LLM Only", lambda s, r: LLMWordFetcher(s, renderer=r))


def list_fetchers() -> list[FetcherSpec]:
    _ensure_builtin_fetchers()
    return list(_FETCHER_REGISTRY.values())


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
    _ensure_builtin_fetchers()
    engine_id = settings.method.engine.strip().lower()
    spec = _FETCHER_REGISTRY.get(engine_id)
    if spec is None:
        available = ", ".join(sorted(_FETCHER_REGISTRY))
        raise NotImplementedError(
            f"Unknown fetch engine '{engine_id}'. Registered engines: {available}"
        )
    return spec.factory(settings, renderer)
