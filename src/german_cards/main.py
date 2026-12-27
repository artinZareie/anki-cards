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
from german_cards.fetcher import create_fetcher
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


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate and sync German Anki flashcards"
    )
    parser.add_argument("input", nargs="?", help="Path to word list file")
    parser.add_argument("-o", "--output", default=None, help="Output .apkg file path")
    parser.add_argument("-d", "--deck", default=None, help="Target Anki deck name")
    parser.add_argument("-p", "--prompt", default=None, help="Prompt template file")
    parser.add_argument("-c", "--css", default=None, help="Card CSS file")
    parser.add_argument("-f", "--front", default=None, help="Front HTML template")
    parser.add_argument("-b", "--back", default=None, help="Back HTML template")
    parser.add_argument("-w", "--workers", type=int, default=None, help="Parallel workers")
    parser.add_argument("--cache-file", default=None, help="Cache JSONL file path")
    parser.add_argument("--no-cache", action="store_true", help="Disable cache lookup/write")
    parser.add_argument("--sync", action="store_true", help="Sync cards to Anki via AnkiConnect")
    parser.add_argument(
        "--deck-mode",
        choices=[m.value for m in DeckMode],
        default=None,
        help=(
            "Sync mode: 'append' (do not touch existing cards), "
            "'replace-deck' (fetch & replace every card in target deck), "
            "'replace-words' (replace/add all words from word list), "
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

    settings = load_settings()
    if args.prompt is not None:
        settings.prompt.template_file = Path(args.prompt)
    if args.css is not None:
        settings.style.css_file = Path(args.css)
    if args.front is not None:
        settings.style.front_file = Path(args.front)
    if args.back is not None:
        settings.style.back_file = Path(args.back)
    if args.deck is not None:
        settings.anki.deck = args.deck
    if args.deck_mode is not None:
        settings.anki.deck_mode = DeckMode(args.deck_mode)
    if args.workers is not None:
        settings.method.workers = args.workers
    if args.cache_file is not None:
        settings.cache.file = Path(args.cache_file)
    if args.no_cache:
        settings.cache.enabled = False

    mode = settings.anki.deck_mode
    output_path = args.output or (None if args.sync else "deck.apkg")

    logger.info(
        "Loaded settings: method=%s model=%s workers=%d deck=%s mode=%s",
        settings.method.method,
        settings.llm.model,
        settings.method.workers,
        settings.anki.deck,
        mode.value,
    )

    client: AnkiConnectClient | None = None
    existing_notes: list[AnkiNote] | None = None

    if mode == DeckMode.REPLACE_DECK:
        client = AnkiConnectClient(settings)
        existing_notes = client.fetch_deck_notes(settings.anki.deck)
        words = _extract_unique_deck_words(existing_notes)
        logger.info(
            "Fetched %d notes (%d unique words) from Anki deck '%s'",
            len(existing_notes),
            len(words),
            settings.anki.deck,
        )
        if not words:
            logger.warning("No notes found in Anki deck '%s'; nothing to do", settings.anki.deck)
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

    cache = JsonlCache(settings.cache.file) if settings.cache.enabled else None
    renderer = TemplateRenderer(settings)
    fetcher = create_fetcher(settings, renderer=renderer)
    cards = fetcher.fetch_many(
        words,
        workers=settings.method.workers,
        cache=cache,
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
