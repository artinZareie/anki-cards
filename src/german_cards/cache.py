import json
import threading
from pathlib import Path

from german_cards.models import CardData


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
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            self._entries[self._normalize(record["key"])] = CardData.model_validate(
                record["card"]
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

    def __len__(self) -> int:
        return len(self._entries)
