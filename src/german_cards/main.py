import argparse
from pathlib import Path

from german_cards.apkg import generate_apkg
from german_cards.config import load_settings
from german_cards.fetcher import create_fetcher
from german_cards.reader import read_word_list
from german_cards.renderer import TemplateRenderer


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", help="Path to word list file")
    parser.add_argument("-o", "--output", default="deck.apkg")
    parser.add_argument("-d", "--deck", default=None)
    parser.add_argument("-p", "--prompt", default=None)
    parser.add_argument("-c", "--css", default=None)
    parser.add_argument("-f", "--front", default=None)
    parser.add_argument("-b", "--back", default=None)
    args = parser.parse_args()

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

    word_file = Path(args.input) if args.input is not None else settings.words.file
    if word_file is None:
        raise ValueError("No word list file specified")

    words = read_word_list(word_file)
    renderer = TemplateRenderer(settings)
    fetcher = create_fetcher(settings, renderer=renderer)
    cards = fetcher.fetch_many(words)
    generate_apkg(cards, args.output, settings=settings, renderer=renderer)


if __name__ == "__main__":
    main()
