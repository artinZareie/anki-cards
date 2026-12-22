import json
import logging
from collections.abc import Sequence
from typing import Any
from urllib.request import Request, urlopen

from german_cards.config import DeckMode, Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)


class AnkiConnectError(RuntimeError):
    pass


class AnkiConnectClient:
    def __init__(self, settings: Settings) -> None:
        self._url = settings.anki.url
        self._timeout = settings.anki.timeout

    def invoke(self, action: str, **params: Any) -> Any:
        payload = json.dumps({
            "action": action,
            "version": 6,
            "params": params,
        }).encode("utf-8")
        req = Request(
            self._url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=self._timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("error"):
            raise AnkiConnectError(f"{action}: {data['error']}")
        return data.get("result")

    def ensure_deck(self, deck_name: str) -> None:
        self.invoke("createDeck", deck=deck_name)

    def ensure_model(self, model_name: str, css: str) -> None:
        existing = self.invoke("modelNames") or []
        if model_name not in existing:
            logger.info("Creating Anki note type '%s'", model_name)
            self.invoke(
                "createModel",
                modelName=model_name,
                inOrderFields=["Front", "Back"],
                css=css,
                cardTemplates=[
                    {
                        "Name": "Card 1",
                        "Front": "{{Front}}",
                        "Back": "{{Back}}",
                    }
                ],
            )
        else:
            self.invoke(
                "updateModelStyling",
                model={"name": model_name, "css": css},
            )

    def clear_deck(self, deck_name: str) -> int:
        note_ids = self.invoke("findNotes", query=f'deck:"{deck_name}"') or []
        if note_ids:
            self.invoke("deleteNotes", notes=note_ids)
        return len(note_ids)

    def add_notes(self, notes: list[dict[str, Any]]) -> list[int | None]:
        return self.invoke("addNotes", notes=notes) or []


def push_to_anki(
    cards: Sequence[CardData],
    settings: Settings,
    renderer: TemplateRenderer,
) -> list[int | None]:
    deck_name = settings.anki.deck
    model_name = settings.anki.note_type
    mode = settings.anki.deck_mode

    notes = [
        {
            "deckName": deck_name,
            "modelName": model_name,
            "fields": {
                "Front": renderer.render_front(card),
                "Back": renderer.render_back(card),
            },
            "options": {
                "allowDuplicate": False,
                "duplicateScope": "deck",
            },
            "tags": [f"pos::{card.part_of_speech}"],
        }
        for card in cards
    ]

    if mode == DeckMode.DRY_RUN:
        logger.info("Dry run: would push %d notes to '%s'", len(notes), deck_name)
        return []

    client = AnkiConnectClient(settings)
    client.ensure_deck(deck_name)
    client.ensure_model(model_name, renderer.css)

    if mode == DeckMode.REPLACE:
        deleted = client.clear_deck(deck_name)
        logger.info("Cleared %d existing notes from '%s'", deleted, deck_name)

    results = client.add_notes(notes)
    added = sum(1 for r in results if r is not None)
    skipped = len(results) - added
    logger.info(
        "Synced to Anki deck '%s': %d added, %d skipped",
        deck_name,
        added,
        skipped,
    )
    return results
