from __future__ import annotations

import argparse
import logging
from pathlib import Path

from german_cards.anki_connect import (
    AnkiConnectClient,
    AnkiNote,
    normalize_word,
    push_to_anki,
    word_match_keys,
)
from german_cards.apkg import generate_apkg
from german_cards.cache import JsonlCache
from german_cards.config import DeckMode, load_settings
from german_cards.fetcher import create_fetcher, list_fetchers
from german_cards.llm_filter import filter_words_with_llm
from german_cards.models import load_card_schema
from german_cards.reader import read_word_list
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)


def _configure_logging(verbose: bool) -> None:
    level = logging.INFO if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if verbose:
        for noisy in ("httpx", "httpx2", "openai"):
            logging.getLogger(noisy).setLevel(logging.WARNING)


def _extract_unique_deck_words(notes: list[AnkiNote]) -> list[str]:
    words: list[str] = []
    seen: set[str] = set()
    for note in notes:
        if not note.word:
            logger.warning("Skipping note %d with empty Front field", note.note_id)
            continue
        norm = normalize_word(note.word)
        if norm not in seen:
            seen.add(norm)
            words.append(note.word)
    return words


def _note_matches_tag(note: AnkiNote, allowed_tags: set[str], tag_prefix: str) -> bool:
    prefix_sep = f"{tag_prefix}::" if tag_prefix else ""
    for tag in note.tags:
        low = tag.lower()
        if low in allowed_tags:
            return True
        if prefix_sep and low.startswith(prefix_sep.lower()) and low[len(prefix_sep):] in allowed_tags:
            return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate and sync Anki flashcards (German, English, or custom schemas)"
    )
    parser.add_argument("input", nargs="?", help="Path to word list file")
    parser.add_argument(
        "--profile",
        default=None,
        help="Language/deck profile defined in cards.toml (e.g. 'german', 'english')",
    )
    parser.add_argument("-o", "--output", default=None, help="Output .apkg file path")
    parser.add_argument("-d", "--deck", default=None, help="Target Anki deck name")
    parser.add_argument(
        "--source-deck",
        default=None,
        help="Old/source Anki deck to read words from when using --deck-mode migrate (never modified)",
    )
    parser.add_argument("-p", "--prompt", default=None, help="Prompt template file")
    parser.add_argument("-s", "--schema", default=None, help="Card JSON/YAML schema file")
    parser.add_argument("-c", "--css", default=None, help="Card CSS file")
    parser.add_argument("-f", "--front", default=None, help="Front HTML template")
    parser.add_argument("-b", "--back", default=None, help="Back HTML template")
    parser.add_argument("-e", "--engine", default=None, help="Fetch engine id (e.g. dwds, cambridge, llm)")
    parser.add_argument("-w", "--workers", type=int, default=None, help="Parallel workers")
    parser.add_argument("--dry-run", action="store_true", help="Run full pipeline without modifying Anki")
    parser.add_argument("--cache-file", default=None, help="Cache JSONL file path")
    parser.add_argument("--no-cache", action="store_true", help="Disable cache lookup/write")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass cache reads and regenerate cards (still updates cache on disk)",
    )
    parser.add_argument(
        "--re-render",
        action="store_true",
        help="Fast path (0 LLM calls): re-render cached cards with current HTML/CSS templates and update Anki in-place",
    )
    parser.add_argument(
        "--filter-tag",
        "--filter-pos",
        dest="filter_tag",
        default=None,
        help="Comma-separated tag filter for replace-deck / migrate mode (e.g. 'verb,preposition,adjective')",
    )
    parser.add_argument(
        "--llm-filter",
        default=None,
        help="Natural-language criterion for the LLM to filter words before regenerating (e.g. 'words that require a preposition')",
    )
    parser.add_argument(
        "--filter-batch-size",
        type=int,
        default=120,
        help="Words per LLM filter batch (default: 120)",
    )
    parser.add_argument(
        "--filter-only",
        action="store_true",
        help="Print the filtered word list and exit without regenerating or syncing",
    )
    parser.add_argument("--sync", action="store_true", help="Sync cards to Anki via AnkiConnect")
    parser.add_argument(
        "--deck-mode",
        choices=[m.value for m in DeckMode],
        default=None,
        help=(
            "Sync mode: 'append' (do not touch existing cards), "
            "'replace-deck' (fetch & replace every card in target deck), "
            "'replace-words' (replace/add all words from word list), "
            "'migrate' (read words from --source-deck, regenerate & write into target --deck without touching source), "
            "'dry-run' (preview without modifying Anki)"
        ),
    )
    parser.add_argument("--gui", action="store_true", help="Launch the modern Flet desktop GUI")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable info logging")
    args = parser.parse_args()

    if args.gui:
        from german_cards.gui import launch

        launch()
        return

    _configure_logging(args.verbose)

    settings = load_settings(profile=args.profile)
    if args.prompt is not None:
        settings.prompt.template_file = Path(args.prompt)
    if args.schema is not None:
        settings.style.schema_file = Path(args.schema)
    if args.css is not None:
        settings.style.css_file = Path(args.css)
    if args.front is not None:
        settings.style.front_file = Path(args.front)
    if args.back is not None:
        settings.style.back_file = Path(args.back)
    if args.deck is not None:
        settings.anki.deck = args.deck
    if args.source_deck is not None:
        settings.anki.source_deck = args.source_deck
    if args.deck_mode is not None:
        settings.anki.deck_mode = DeckMode(args.deck_mode)
    if args.engine is not None:
        settings.method.engine = args.engine
    if args.workers is not None:
        settings.method.workers = args.workers
    if args.dry_run:
        settings.anki.dry_run = True
    if args.cache_file is not None:
        settings.cache.file = Path(args.cache_file)
    if args.no_cache:
        settings.cache.enabled = False

    renderer = TemplateRenderer(settings)

    # Fast 0-LLM path: re-render cached cards with updated HTML/CSS templates
    if args.re_render:
        cache = JsonlCache(settings.cache.file)
        cached_cards = cache.all_cards()
        if not cached_cards:
            logger.warning("No cached cards found in %s; nothing to re-render", settings.cache.file)
            return
        logger.info("Re-rendering %d cached cards (0 LLM calls)", len(cached_cards))
        if args.sync:
            settings.anki.deck_mode = DeckMode.REPLACE_DECK
            push_to_anki(cached_cards, settings=settings, renderer=renderer)
        output_path = args.output or (None if args.sync else "deck.apkg")
        if output_path is not None:
            out = generate_apkg(cached_cards, output_path, settings=settings, renderer=renderer)
            logger.info("Wrote %d re-rendered cards to %s", len(cached_cards), out)
        return

    mode = settings.anki.deck_mode
    output_path = args.output or (None if args.sync else "deck.apkg")
    allowed_tags = (
        {p.strip().lower() for p in args.filter_tag.split(",") if p.strip()}
        if args.filter_tag
        else None
    )

    logger.info(
        "Loaded settings: profile=%s engine=%s model=%s workers=%d deck=%s mode=%s dry_run=%s",
        settings.profile,
        settings.method.engine,
        settings.llm.model,
        settings.method.workers,
        settings.anki.deck,
        mode.value,
        settings.anki.dry_run,
    )

    client: AnkiConnectClient | None = None
    existing_notes: list[AnkiNote] | None = None

    if mode == DeckMode.MIGRATE:
        source_deck = settings.anki.source_deck.strip()
        if not source_deck:
            raise ValueError(
                "Migrate mode requires --source-deck (or source_deck in cards.toml)"
            )
        if source_deck == settings.anki.deck:
            raise ValueError(
                f"Source deck and target deck cannot be the same ('{source_deck}') in migrate mode. "
                "Use --deck to specify a new target deck, or use --deck-mode replace-deck."
            )
        client = AnkiConnectClient(settings)
        source_notes = client.fetch_deck_notes(source_deck)
        if allowed_tags is not None:
            source_notes = [
                n for n in source_notes
                if _note_matches_tag(n, allowed_tags, settings.style.tag_prefix.strip())
            ]
        words = _extract_unique_deck_words(source_notes)
        logger.info(
            "Migrate: fetched %d notes (%d unique words) from '%s' -> target '%s' (source untouched)",
            len(source_notes),
            len(words),
            source_deck,
            settings.anki.deck,
        )
        if not words:
            logger.warning("No matching notes found in source deck '%s'; nothing to migrate", source_deck)
            return
        # existing_notes stays None so push_to_anki fetches the TARGET deck's notes, never touching source_deck
        existing_notes = None

    elif mode == DeckMode.REPLACE_DECK:
        client = AnkiConnectClient(settings)
        all_notes = client.fetch_deck_notes(settings.anki.deck)
        if allowed_tags is not None:
            existing_notes = [
                n for n in all_notes
                if _note_matches_tag(n, allowed_tags, settings.style.tag_prefix.strip())
            ]
            logger.info(
                "Filtered %d/%d notes in '%s' matching tags %s",
                len(existing_notes),
                len(all_notes),
                settings.anki.deck,
                sorted(allowed_tags),
            )
        else:
            existing_notes = all_notes
        words = _extract_unique_deck_words(existing_notes)
        logger.info(
            "Fetched %d target notes (%d unique words) from Anki deck '%s'",
            len(existing_notes),
            len(words),
            settings.anki.deck,
        )
        if not words:
            logger.warning("No matching notes found in Anki deck '%s'; nothing to do", settings.anki.deck)
            return
    else:
        word_file = Path(args.input) if args.input is not None else settings.words.file
        if word_file is None:
            raise ValueError("No word list file specified")
        words = read_word_list(word_file)
        logger.info("Read %d words from %s", len(words), word_file)

        if args.sync and mode == DeckMode.APPEND:
            client = AnkiConnectClient(settings)
            existing_notes = client.fetch_deck_notes(settings.anki.deck)
            existing_keys: set[str] = set()
            for note in existing_notes:
                existing_keys |= word_match_keys(note.word)

            if output_path is None:
                before = len(words)
                words = [
                    w for w in words if not (word_match_keys(w) & existing_keys)
                ]
                skipped = before - len(words)
                if skipped:
                    logger.info(
                        "Skipping %d/%d words already in '%s' (append mode)",
                        skipped,
                        before,
                        settings.anki.deck,
                    )
                if not words:
                    logger.info("All words already exist in '%s'; nothing to add", settings.anki.deck)
                    return

    if args.llm_filter:
        words = filter_words_with_llm(
            words,
            args.llm_filter,
            settings,
            batch_size=max(1, args.filter_batch_size),
        )
        if not words:
            logger.warning("LLM filter matched 0 words; nothing to regenerate")
            return
        if existing_notes is not None:
            matched_keys: set[str] = set()
            for w in words:
                matched_keys |= word_match_keys(w)
            existing_notes = [
                n for n in existing_notes if (word_match_keys(n.word) & matched_keys)
            ]

    if args.filter_only:
        print("\n".join(words))
        return

    # Completely regenerate when --refresh or --llm-filter is used
    force_regenerate = args.refresh or bool(args.llm_filter)
    schema = load_card_schema(settings.style.schema_file)
    cache = JsonlCache(settings.cache.file, schema=schema) if settings.cache.enabled else None
    fetcher = create_fetcher(settings, renderer=renderer)
    cards = fetcher.fetch_many(
        words,
        workers=settings.method.workers,
        cache=cache,
        ignore_cache_reads=force_regenerate,
    )

    if args.sync:
        push_to_anki(
            cards,
            settings=settings,
            renderer=renderer,
            source_words=words,
            existing_notes=existing_notes,
            client=client,
        )

    if output_path is not None:
        out = generate_apkg(cards, output_path, settings=settings, renderer=renderer)
        logger.info("Wrote %d cards to %s", len(cards), out)


if __name__ == "__main__":
    main()
