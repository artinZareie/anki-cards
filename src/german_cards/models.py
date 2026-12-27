from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any


class SchemaValidationError(ValueError):
    """Raised when a card dictionary does not satisfy the active card schema."""


def load_card_schema(path: str | Path) -> dict[str, Any]:
    """Load a card JSON Schema from a .json (or optional .yaml/.yml) file."""
    schema_path = Path(path)
    raw = schema_path.read_text(encoding="utf-8")
    suffix = schema_path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                f"Cannot load YAML schema '{schema_path}': install PyYAML or use a .json schema file."
            ) from exc
        loaded = yaml.safe_load(raw)
    else:
        loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise SchemaValidationError(f"Schema in '{schema_path}' must be a JSON object")
    return loaded


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def validate_against_schema(
    data: Any,
    schema: dict[str, Any],
    *,
    path: str = "$",
) -> None:
    """Lightweight JSON Schema validator (no external dependency required)."""
    expected_type = schema.get("type")
    if expected_type is not None:
        types = expected_type if isinstance(expected_type, list) else [expected_type]
        if not any(_matches_type(data, t) for t in types):
            raise SchemaValidationError(
                f"{path}: expected type {types}, got {type(data).__name__}"
            )

    if "enum" in schema and data not in schema["enum"]:
        raise SchemaValidationError(
            f"{path}: value {data!r} not in allowed enum {schema['enum']!r}"
        )

    if isinstance(data, str):
        min_len = schema.get("minLength")
        if min_len is not None and len(data) < min_len:
            raise SchemaValidationError(
                f"{path}: string shorter than minLength={min_len}"
            )

    elif isinstance(data, list):
        min_items = schema.get("minItems")
        if min_items is not None and len(data) < min_items:
            raise SchemaValidationError(
                f"{path}: array has {len(data)} items, expected at least {min_items}"
            )
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(data):
                validate_against_schema(item, item_schema, path=f"{path}[{idx}]")

    elif isinstance(data, dict):
        for req_key in schema.get("required", ()):
            if req_key not in data:
                raise SchemaValidationError(f"{path}: missing required key '{req_key}'")
        props = schema.get("properties") or {}
        for key, val in data.items():
            if key in props and isinstance(props[key], dict):
                validate_against_schema(val, props[key], path=f"{path}.{key}")


def _wrap(value: Any) -> Any:
    if isinstance(value, CardNode):
        return value
    if isinstance(value, dict):
        return CardNode(value)
    if isinstance(value, list):
        return [_wrap(v) for v in value]
    return value


def _unwrap(value: Any) -> Any:
    if isinstance(value, CardNode):
        return value.to_dict()
    if isinstance(value, dict):
        return {k: _unwrap(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unwrap(v) for v in value]
    return value


def _collect_strings(value: Any, out: list[str]) -> None:
    if isinstance(value, str):
        if value.strip():
            out.append(value.strip())
    elif isinstance(value, CardNode):
        for v in value.values():
            _collect_strings(v, out)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_strings(v, out)
    elif isinstance(value, list):
        for item in value:
            _collect_strings(item, out)


class CardNode(Mapping[str, Any]):
    """Recursive dict wrapper giving safe attribute & mapping access for Jinja2 and Python."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data: dict[str, Any] = {k: _wrap(v) for k, v in data.items()}

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._data.get(name, None)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return {k: _unwrap(v) for k, v in self._data.items()}

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.to_dict()!r})"


class CardData(CardNode):
    """Fully schema-agnostic flashcard data container driven by templates/schema.json."""

    def key(self, key_field: str = "word") -> str:
        val = self._data.get(key_field)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if val is not None and not isinstance(val, (dict, list, CardNode)):
            return str(val).strip()
        for v in self._data.values():
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    def tag_value(self, tag_field: str | None = None) -> str | None:
        if not tag_field:
            return None
        val = self._data.get(tag_field)
        if val is None or isinstance(val, (dict, list, CardNode)):
            return None
        text = str(val).strip()
        return text or None

    def searchable_text(self) -> str:
        parts: list[str] = []
        _collect_strings(self, parts)
        return " ".join(parts).lower()

    def summary_text(self, *, exclude: set[str] | None = None) -> str:
        skip = exclude or set()
        # Prefer first item of a list field if present, else first non-excluded string
        for k, v in self._data.items():
            if k in skip or v is None:
                continue
            if isinstance(v, list) and v:
                first = v[0]
                if isinstance(first, str) and first.strip():
                    suffix = f" (+{len(v) - 1})" if len(v) > 1 else ""
                    return f"{first.strip()}{suffix}"
                if isinstance(first, CardNode):
                    for fv in first.values():
                        if isinstance(fv, str) and fv.strip():
                            suffix = f" ({len(v)} items)" if len(v) > 1 else ""
                            return f"{fv.strip()}{suffix}"
        for k, v in self._data.items():
            if k in skip or v is None:
                continue
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        schema: dict[str, Any] | None = None,
    ) -> CardData:
        if not isinstance(data, dict):
            raise SchemaValidationError(f"Card data must be an object, got {type(data).__name__}")
        if schema is not None:
            validate_against_schema(data, schema)
        return cls(data)

    @classmethod
    def model_validate(
        cls,
        data: dict[str, Any],
        *,
        schema: dict[str, Any] | None = None,
    ) -> CardData:
        return cls.from_dict(data, schema=schema)

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        return self.to_dict()
