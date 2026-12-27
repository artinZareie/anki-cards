from pathlib import Path

from jinja2 import Environment, Template

from german_cards.config import Settings, TemplateOverride
from german_cards.models import CardData


class TemplateRenderer:
    def __init__(self, settings: Settings) -> None:
        self._env = Environment(
            autoescape=True,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self._key_field = settings.style.key_field
        self._tag_field = settings.style.tag_field
        self.css = settings.style.css_file.read_text(encoding="utf-8")
        self.front_source = settings.style.front_file.read_text(encoding="utf-8")
        self.back_source = settings.style.back_file.read_text(encoding="utf-8")
        self._default_front = self._env.from_string(self.front_source)
        self._default_back = self._env.from_string(self.back_source)
        self._category_templates = self._load_overrides(settings.style.pos_overrides)
        self._item_templates = {
            key.strip().lower(): pair
            for key, pair in self._load_overrides(settings.style.word_overrides).items()
        }

    def _load_overrides(
        self,
        overrides: dict[str, TemplateOverride],
    ) -> dict[str, tuple[Template | None, Template | None]]:
        loaded: dict[str, tuple[Template | None, Template | None]] = {}
        for key, override in overrides.items():
            front = self._compile(override.front_file) if override.front_file else None
            back = self._compile(override.back_file) if override.back_file else None
            loaded[key] = (front, back)
        return loaded

    def _compile(self, path: Path) -> Template:
        return self._env.from_string(path.read_text(encoding="utf-8"))

    def _resolve(self, card: CardData) -> tuple[Template, Template]:
        front, back = self._default_front, self._default_back
        tag_val = card.tag_value(self._tag_field)
        if tag_val:
            cat_pair = self._category_templates.get(tag_val)
            if cat_pair:
                front = cat_pair[0] or front
                back = cat_pair[1] or back
        item_pair = self._item_templates.get(card.key(self._key_field).lower())
        if item_pair:
            front = item_pair[0] or front
            back = item_pair[1] or back
        return front, back

    def render_front(self, card: CardData) -> str:
        front, _ = self._resolve(card)
        return front.render(card=card).strip()

    def render_back(self, card: CardData) -> str:
        _, back = self._resolve(card)
        return back.render(card=card).strip()

    def prompt_context(self) -> dict[str, str]:
        return {
            "front_template": self.front_source.strip(),
            "back_template": self.back_source.strip(),
            "css": self.css.strip(),
        }
