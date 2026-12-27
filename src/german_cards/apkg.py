import hashlib
from collections.abc import Sequence
from pathlib import Path

import genanki

from german_cards.config import Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer


def _stable_id(name: str) -> int:
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return int(digest, 16)


def build_model(model_name: str, css: str) -> genanki.Model:
    return genanki.Model(
        _stable_id(f"model:{model_name}"),
        model_name,
        fields=[
            {"name": "Front"},
            {"name": "Back"},
        ],
        templates=[
            {
                "name": "Card 1",
                "qfmt": "{{Front}}",
                "afmt": "{{Back}}",
            }
        ],
        css=css,
    )


def generate_apkg(
    cards: Sequence[CardData],
    output_path: str | Path,
    settings: Settings,
    renderer: TemplateRenderer,
) -> Path:
    deck_name = settings.anki.deck
    model = build_model(settings.anki.note_type, renderer.css)
    deck = genanki.Deck(_stable_id(f"deck:{deck_name}"), deck_name)
    key_field = settings.style.key_field
    tag_field = settings.style.tag_field
    tag_prefix = settings.style.tag_prefix

    for card in cards:
        card_key = card.key(key_field).lower()
        tag_val = card.tag_value(tag_field)
        tags = [f"{tag_prefix}::{tag_val}"] if (tag_val and tag_prefix) else ([tag_val] if tag_val else [])
        note = genanki.Note(
            model=model,
            fields=[
                renderer.render_front(card),
                renderer.render_back(card),
            ],
            guid=genanki.guid_for(deck_name, tag_val or "", card_key),
            tags=tags,
        )
        deck.add_note(note)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    genanki.Package(deck).write_to_file(str(out))
    return out
