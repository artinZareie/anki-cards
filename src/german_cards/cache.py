import json
import logging
import threading
from pathlib import Path

from pydantic import ValidationError

from german_cards.models import CardData

logger = logging.getLogger(__name__)


class JsonlCache:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._entries: dict[str, CardData] = {}
        self._load()

    def _normalize(self, key: str) -> str:
        return " ".join(key.strip().lower().split())

    def _load(self) -> None:
        if not self._path.exists():
            return
        skipped = 0
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                card = CardData.model_validate(record["card"])
                self._entries[self._normalize(record["key"])] = card
            except (json.JSONDecodeError, KeyError, ValidationError):
                skipped += 1
        if skipped:
            logger.warning(
                "Skipped %d incompatible/stale cache entries in %s",
                skipped,
                self._path,
            )

    def get(self, key: str) -> CardData | None:
        with self._lock:
            return self._entries.get(self._normalize(key))

    def set(self, key: str, card: CardData) -> None:
        norm = self._normalize(key)
        payload = json.dumps(
            {"key": norm, "card": card.model_dump(mode="json")},
            ensure_ascii=False,
        )
        with self._lock:
            self._entries[norm] = card
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(payload + "\n")
                handle.flush()

    def all_cards(self) -> list[CardData]:
        with self._lock:
            return list(self._entries.values())

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            if self._path.exists():
                self._path.unlink()
            return count

    def __len__(self) -> int:
        return len(self._entries)
