import argparse
import logging
from pathlib import Path

from german_cards.anki_connect import push_to_anki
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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", help="Path to word list file")
    parser.add_argument("-o", "--output", default=None)
    parser.add_argument("-d", "--deck", default=None)
    parser.add_argument("-p", "--prompt", default=None)
    parser.add_argument("-c", "--css", default=None)
    parser.add_argument("-f", "--front", default=None)
    parser.add_argument("-b", "--back", default=None)
    parser.add_argument("-w", "--workers", type=int, default=None)
    parser.add_argument("--cache-file", default=None)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--sync", action="store_true")
    parser.add_argument(
        "--deck-mode",
        choices=[m.value for m in DeckMode],
        default=None,
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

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

    word_file = Path(args.input) if args.input is not None else settings.words.file
    if word_file is None:
        raise ValueError("No word list file specified")

    logger.info(
        "Loaded settings: method=%s model=%s workers=%d deck=%s",
        settings.method.method,
        settings.llm.model,
        settings.method.workers,
        settings.anki.deck,
    )
    words = read_word_list(word_file)
    logger.info("Read %d words from %s", len(words), word_file)

    cache = JsonlCache(settings.cache.file) if settings.cache.enabled else None
    renderer = TemplateRenderer(settings)
    fetcher = create_fetcher(settings, renderer=renderer)
    cards = fetcher.fetch_many(
        words,
        workers=settings.method.workers,
        cache=cache,
    )

    if args.sync:
        push_to_anki(cards, settings=settings, renderer=renderer)

    output_path = args.output or (None if args.sync else "deck.apkg")
    if output_path is not None:
        out = generate_apkg(cards, output_path, settings=settings, renderer=renderer)
        logger.info("Wrote %d cards to %s", len(cards), out)


if __name__ == "__main__":
    main()
