from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from german_cards.config import DeckMode, Settings
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer

logger = logging.getLogger(__name__)

_SOUND_TAG_RE = re.compile(r"\[sound:[^\]]+\]")


class AnkiConnectError(RuntimeError):
    pass


@dataclass(frozen=True)
class AnkiNote:
    note_id: int
    model_name: str
    word: str
    front_field: str
    back_field: str | None
    tags: tuple[str, ...] = ()


def extract_word_from_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    text = _SOUND_TAG_RE.sub("", text)
    return " ".join(text.split())


def normalize_word(word: str) -> str:
    return " ".join(word.strip().lower().split())


def word_match_keys(word: str) -> set[str]:
    norm = normalize_word(word)
    if not norm:
        return set()
    keys = {norm}
    parts = norm.split(maxsplit=1)
    if len(parts) == 2 and parts[0] in {"der", "die", "das"}:
        keys.add(parts[1])
    return keys


def _card_tag(card: CardData, settings: Settings) -> str | None:
    tag_val = card.tag_value(settings.style.tag_field)
    if not tag_val:
        return None
    prefix = settings.style.tag_prefix.strip()
    return f"{prefix}::{tag_val}" if prefix else tag_val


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

    def ping(self) -> int:
        return int(self.invoke("version") or 0)

    def fetch_deck_names(self) -> list[str]:
        return sorted(self.invoke("deckNames") or [])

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

    def fetch_deck_notes(self, deck_name: str) -> list[AnkiNote]:
        note_ids = self.invoke("findNotes", query=f'deck:"{deck_name}"') or []
        if not note_ids:
            return []
        infos = self.invoke("notesInfo", notes=note_ids) or []
        notes: list[AnkiNote] = []
        for info in infos:
            fields: dict[str, dict[str, Any]] = info.get("fields") or {}
            if not fields:
                continue
            field_names = list(fields.keys())
            front_field = "Front" if "Front" in fields else field_names[0]
            back_field = (
                "Back"
                if "Back" in fields
                else (field_names[1] if len(field_names) > 1 else None)
            )
            front_html = str(fields[front_field].get("value", ""))
            word = extract_word_from_html(front_html)
            notes.append(
                AnkiNote(
                    note_id=int(info["noteId"]),
                    model_name=str(info.get("modelName", "")),
                    word=word,
                    front_field=front_field,
                    back_field=back_field,
                    tags=tuple(info.get("tags") or ()),
                )
            )
        return notes

    def update_note_fields(self, note_id: int, fields: dict[str, str]) -> None:
        self.invoke("updateNoteFields", note={"id": note_id, "fields": fields})

    def sync_category_tag(
        self,
        note: AnkiNote,
        target_tag: str | None,
        tag_prefix: str = "",
    ) -> None:
        if not target_tag:
            return
        if tag_prefix:
            prefix_sep = f"{tag_prefix}::"
            old_tags = [
                tag for tag in note.tags if tag.startswith(prefix_sep) and tag != target_tag
            ]
            if old_tags:
                self.invoke(
                    "removeTags",
                    notes=[note.note_id],
                    tags=" ".join(old_tags),
                )
        if target_tag not in note.tags:
            self.invoke("addTags", notes=[note.note_id], tags=target_tag)

    def clear_deck(self, deck_name: str) -> int:
        note_ids = self.invoke("findNotes", query=f'deck:"{deck_name}"') or []
        if note_ids:
            self.invoke("deleteNotes", notes=note_ids)
        return len(note_ids)

    def store_media_file(self, filename: str, data: bytes) -> str | None:
        encoded = base64.b64encode(data).decode("ascii")
        return self.invoke("storeMediaFile", filename=filename, data=encoded)

    def add_notes(self, notes: list[dict[str, Any]]) -> list[int | None]:
        if not notes:
            return []
        return self.invoke("addNotes", notes=notes) or []


def _build_note_payload(
    card: CardData,
    deck_name: str,
    model_name: str,
    renderer: TemplateRenderer,
    settings: Settings,
) -> dict[str, Any]:
    tag = _card_tag(card, settings)
    return {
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
        "tags": [tag] if tag else [],
    }


def _index_existing_notes(notes: Sequence[AnkiNote]) -> dict[str, list[AnkiNote]]:
    index: dict[str, list[AnkiNote]] = {}
    for note in notes:
        for key in word_match_keys(note.word):
            index.setdefault(key, []).append(note)
    return index


def _update_note_in_place(
    client: AnkiConnectClient,
    note: AnkiNote,
    card: CardData,
    renderer: TemplateRenderer,
    settings: Settings,
) -> None:
    updated_fields: dict[str, str] = {
        note.front_field: renderer.render_front(card),
    }
    if note.back_field is not None:
        updated_fields[note.back_field] = renderer.render_back(card)
    client.update_note_fields(note.note_id, updated_fields)
    client.sync_category_tag(
        note,
        _card_tag(card, settings),
        tag_prefix=settings.style.tag_prefix.strip(),
    )


def push_to_anki(
    cards: Sequence[CardData],
    settings: Settings,
    renderer: TemplateRenderer,
    *,
    source_words: Sequence[str] | None = None,
    existing_notes: Sequence[AnkiNote] | None = None,
    client: AnkiConnectClient | None = None,
) -> dict[str, int]:
    deck_name = settings.anki.deck
    model_name = settings.anki.note_type
    mode = settings.anki.deck_mode
    key_field = settings.style.key_field

    if settings.anki.dry_run:
        logger.info(
            "Dry run (%s): would sync %d cards to '%s' (Anki untouched)",
            mode.value,
            len(cards),
            deck_name,
        )
        return {"added": 0, "updated": 0, "skipped": len(cards)}

    client = client or AnkiConnectClient(settings)
    client.ensure_deck(deck_name)
    client.ensure_model(model_name, renderer.css)

    if existing_notes is None:
        existing_notes = client.fetch_deck_notes(deck_name)

    existing_index = _index_existing_notes(existing_notes)

    if mode == DeckMode.APPEND:
        new_payloads: list[dict[str, Any]] = []
        skipped = 0
        for idx, card in enumerate(cards):
            keys = word_match_keys(card.key(key_field))
            if source_words and idx < len(source_words):
                keys |= word_match_keys(source_words[idx])
            if any(k in existing_index for k in keys):
                skipped += 1
                continue
            new_payloads.append(
                _build_note_payload(card, deck_name, model_name, renderer, settings)
            )
        results = client.add_notes(new_payloads)
        added = sum(1 for r in results if r is not None)
        skipped += len(results) - added
        logger.info(
            "Synced '%s' (append): %d added, %d skipped (existing untouched)",
            deck_name,
            added,
            skipped,
        )
        return {"added": added, "updated": 0, "skipped": skipped}

    if mode == DeckMode.REPLACE_DECK:
        card_by_key: dict[str, CardData] = {}
        for idx, card in enumerate(cards):
            for k in word_match_keys(card.key(key_field)):
                card_by_key[k] = card
            if source_words and idx < len(source_words):
                for k in word_match_keys(source_words[idx]):
                    card_by_key[k] = card

        updated = 0
        skipped = 0
        for note in existing_notes:
            matched_card = None
            for k in word_match_keys(note.word):
                if k in card_by_key:
                    matched_card = card_by_key[k]
                    break
            if matched_card is None:
                logger.warning(
                    "No regenerated card found for note %d ('%s'); skipping",
                    note.note_id,
                    note.word,
                )
                skipped += 1
                continue
            _update_note_in_place(client, note, matched_card, renderer, settings)
            updated += 1

        logger.info(
            "Synced '%s' (replace-deck): %d updated in-place, %d skipped",
            deck_name,
            updated,
            skipped,
        )
        return {"added": 0, "updated": updated, "skipped": skipped}

    if mode in (DeckMode.REPLACE_WORDS, DeckMode.MIGRATE):
        updated = 0
        updated_ids: set[int] = set()
        new_payloads: list[dict[str, Any]] = []

        for idx, card in enumerate(cards):
            keys = word_match_keys(card.key(key_field))
            if source_words and idx < len(source_words):
                keys |= word_match_keys(source_words[idx])

            matched_notes: list[AnkiNote] = []
            seen_ids: set[int] = set()
            for k in keys:
                for note in existing_index.get(k, ()):
                    if note.note_id not in seen_ids:
                        seen_ids.add(note.note_id)
                        matched_notes.append(note)

            if matched_notes:
                for note in matched_notes:
                    if note.note_id not in updated_ids:
                        _update_note_in_place(client, note, card, renderer, settings)
                        updated_ids.add(note.note_id)
                        updated += 1
            else:
                new_payloads.append(
                    _build_note_payload(card, deck_name, model_name, renderer, settings)
                )

        results = client.add_notes(new_payloads)
        added = sum(1 for r in results if r is not None)
        skipped = len(results) - added
        logger.info(
            "Synced '%s' (%s): %d updated in-place, %d added, %d skipped",
            deck_name,
            mode.value,
            updated,
            added,
            skipped,
        )
        return {"added": added, "updated": updated, "skipped": skipped}

    raise ValueError(f"Unsupported deck mode: {mode}")
