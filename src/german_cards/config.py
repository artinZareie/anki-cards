from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import AliasChoices, BaseModel, Field, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)


class DeckMode(StrEnum):
    APPEND = "append"
    REPLACE_DECK = "replace-deck"
    REPLACE_WORDS = "replace-words"
    MIGRATE = "migrate"


class PromptConfig(BaseModel):
    template_file: Path = Path("prompts/german/system.md")
    scrape_template_file: Path = Path("prompts/german/dwds.md")


class TemplateOverride(BaseModel):
    front_file: Path | None = None
    back_file: Path | None = None


class StyleConfig(BaseModel):
    schema_file: Path = Path("templates/german/schema.json")
    css_file: Path = Path("templates/german/card.css")
    front_file: Path = Path("templates/german/front.html")
    back_file: Path = Path("templates/german/back.html")
    key_field: str = "word"
    tag_field: str | None = "part_of_speech"
    tag_prefix: str = "pos"
    pos_overrides: dict[str, TemplateOverride] = Field(default_factory=dict)
    word_overrides: dict[str, TemplateOverride] = Field(default_factory=dict)


class WordsConfig(BaseModel):
    file: Path | None = Path("words.txt")


class AnkiConfig(BaseModel):
    url: str = "http://localhost:8765"
    port: int = 8765
    username: str = ""
    password: SecretStr = SecretStr("")
    deck: str = "German::Vocab"
    source_deck: str = ""
    deck_mode: DeckMode = DeckMode.APPEND
    dry_run: bool = False
    note_type: str = "GermanCard"
    timeout: float = 10.0


class LLMConfig(BaseModel):
    base_url: str = "http://localhost:8080/v1"
    model: str = "gemma-4-E4B-it-UD-Q4_K_XL.gguf"
    temperature: float = 0.7
    max_tokens: int | None = None


class DWDSConfig(BaseModel):
    base_url: str = "https://www.dwds.de/wb"
    timeout: float = 10.0
    max_examples: int = 5


class CambridgeConfig(BaseModel):
    base_url: str = "https://dictionary.cambridge.org/dictionary/english"
    pronunciation_url: str = "https://dictionary.cambridge.org/pronunciation/english"
    timeout: float = 10.0
    max_examples: int = 4


class CacheConfig(BaseModel):
    enabled: bool = True
    file: Path = Path(".cache/german_cards.jsonl")


class MethodConfig(BaseModel):
    engine: str = "dwds"
    workers: int = Field(default=4, ge=1)


class ProfileConfig(BaseModel):
    engine: str = "dwds"
    template_file: Path = Path("prompts/german/system.md")
    scrape_template_file: Path = Path("prompts/german/dwds.md")
    schema_file: Path = Path("templates/german/schema.json")
    css_file: Path = Path("templates/german/card.css")
    front_file: Path = Path("templates/german/front.html")
    back_file: Path = Path("templates/german/back.html")
    key_field: str = "word"
    tag_field: str | None = "part_of_speech"
    tag_prefix: str = "pos"
    words_file: Path = Path("words.txt")
    deck: str = "German::Vocab"
    source_deck: str = ""
    note_type: str = "GermanCard"
    cache_file: Path = Path(".cache/german_cards.jsonl")


def _default_profiles() -> dict[str, ProfileConfig]:
    return {
        "german": ProfileConfig(
            engine="dwds",
            template_file=Path("prompts/german/system.md"),
            scrape_template_file=Path("prompts/german/dwds.md"),
            schema_file=Path("templates/german/schema.json"),
            css_file=Path("templates/german/card.css"),
            front_file=Path("templates/german/front.html"),
            back_file=Path("templates/german/back.html"),
            key_field="word",
            tag_field="part_of_speech",
            tag_prefix="pos",
            words_file=Path("words.txt"),
            deck="German::Vocab",
            source_deck="",
            note_type="GermanCard",
            cache_file=Path(".cache/german_cards.jsonl"),
        ),
        "english": ProfileConfig(
            engine="cambridge",
            template_file=Path("prompts/english/system.md"),
            scrape_template_file=Path("prompts/english/cambridge.md"),
            schema_file=Path("templates/english/schema.json"),
            css_file=Path("templates/english/card.css"),
            front_file=Path("templates/english/front.html"),
            back_file=Path("templates/english/back.html"),
            key_field="word",
            tag_field="part_of_speech",
            tag_prefix="pos",
            words_file=Path("wordlist.txt"),
            deck="English::Vocab",
            source_deck="English LN words",
            note_type="EnglishCard",
            cache_file=Path(".cache/english_cards.jsonl"),
        ),
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CARDS_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        toml_file="cards.toml",
        extra="ignore",
    )

    profile: str = "german"
    profiles: dict[str, ProfileConfig] = Field(default_factory=_default_profiles)
    prompt: PromptConfig = PromptConfig()
    style: StyleConfig = StyleConfig()
    words: WordsConfig = WordsConfig()
    anki: AnkiConfig = AnkiConfig()
    llm: LLMConfig = LLMConfig()
    dwds: DWDSConfig = DWDSConfig()
    cambridge: CambridgeConfig = CambridgeConfig()
    cache: CacheConfig = CacheConfig()
    method: MethodConfig = MethodConfig()

    llm_api_token: SecretStr = Field(
        default=SecretStr("llama-cpp"),
        validation_alias=AliasChoices(
            "OPENAI_API_KEY",
            "LLM_API_TOKEN",
            "CARDS_LLM_API_TOKEN",
        ),
    )

    def apply_profile(self, name: str) -> None:
        key = name.strip().lower()
        if key not in self.profiles:
            available = ", ".join(sorted(self.profiles))
            raise ValueError(f"Unknown profile '{name}'. Available profiles: {available}")
        prof = self.profiles[key]
        self.profile = key
        self.method.engine = prof.engine
        self.prompt.template_file = prof.template_file
        self.prompt.scrape_template_file = prof.scrape_template_file
        self.style.schema_file = prof.schema_file
        self.style.css_file = prof.css_file
        self.style.front_file = prof.front_file
        self.style.back_file = prof.back_file
        self.style.key_field = prof.key_field
        self.style.tag_field = prof.tag_field
        self.style.tag_prefix = prof.tag_prefix
        self.words.file = prof.words_file
        self.anki.deck = prof.deck
        self.anki.source_deck = prof.source_deck
        self.anki.note_type = prof.note_type
        self.cache.file = prof.cache_file

    def sync_active_profile_from_current(self) -> None:
        if self.profile not in self.profiles:
            return
        prof = self.profiles[self.profile]
        prof.engine = self.method.engine
        prof.template_file = self.prompt.template_file
        prof.scrape_template_file = self.prompt.scrape_template_file
        prof.schema_file = self.style.schema_file
        prof.css_file = self.style.css_file
        prof.front_file = self.style.front_file
        prof.back_file = self.style.back_file
        prof.key_field = self.style.key_field
        prof.tag_field = self.style.tag_field
        prof.tag_prefix = self.style.tag_prefix
        if self.words.file is not None:
            prof.words_file = self.words.file
        prof.deck = self.anki.deck
        prof.source_deck = self.anki.source_deck
        prof.note_type = self.anki.note_type
        prof.cache_file = self.cache.file

    def active_template_files(self) -> dict[str, Path]:
        """Return all editable template/prompt/schema files for the active profile."""
        return {
            "schema_file": self.style.schema_file,
            "scrape_template_file": self.prompt.scrape_template_file,
            "template_file": self.prompt.template_file,
            "front_file": self.style.front_file,
            "back_file": self.style.back_file,
            "css_file": self.style.css_file,
        }

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            TomlConfigSettingsSource(settings_cls),
        )


def load_settings(*, profile: str | None = None, **overrides) -> Settings:
    settings = Settings(**overrides)
    defaults = _default_profiles()
    for name, prof in defaults.items():
        settings.profiles.setdefault(name, prof)
    target = profile or settings.profile
    if target in settings.profiles:
        settings.apply_profile(target)
    return settings


def _toml_str(value: str | Path) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def save_settings_to_toml(settings: Settings, path: str | Path = "cards.toml") -> Path:
    settings.sync_active_profile_from_current()
    lines = [
        f"profile = {_toml_str(settings.profile)}",
        "",
        "[anki]",
        f"url = {_toml_str(settings.anki.url)}",
        f"port = {settings.anki.port}",
        f"username = {_toml_str(settings.anki.username)}",
        f"password = {_toml_str(settings.anki.password.get_secret_value())}",
        '# Modes: "append", "replace-deck", "replace-words", "migrate"',
        f"deck_mode = {_toml_str(settings.anki.deck_mode.value)}",
        f"dry_run = {'true' if settings.anki.dry_run else 'false'}",
        f"timeout = {settings.anki.timeout}",
        "",
        "[llm]",
        f"base_url = {_toml_str(settings.llm.base_url)}",
        f"model = {_toml_str(settings.llm.model)}",
        f"temperature = {settings.llm.temperature}",
    ]
    if settings.llm.max_tokens is not None:
        lines.append(f"max_tokens = {settings.llm.max_tokens}")
    lines.extend([
        "",
        "[dwds]",
        f"base_url = {_toml_str(settings.dwds.base_url)}",
        f"timeout = {settings.dwds.timeout}",
        f"max_examples = {settings.dwds.max_examples}",
        "",
        "[cambridge]",
        f"base_url = {_toml_str(settings.cambridge.base_url)}",
        f"pronunciation_url = {_toml_str(settings.cambridge.pronunciation_url)}",
        f"timeout = {settings.cambridge.timeout}",
        f"max_examples = {settings.cambridge.max_examples}",
        "",
        "[cache]",
        f"enabled = {'true' if settings.cache.enabled else 'false'}",
        "",
        "[method]",
        f"engine = {_toml_str(settings.method.engine)}",
        f"workers = {settings.method.workers}",
    ])

    for name, prof in settings.profiles.items():
        lines.extend([
            "",
            f"[profiles.{name}]",
            f"engine = {_toml_str(prof.engine)}",
            f"template_file = {_toml_str(prof.template_file)}",
            f"scrape_template_file = {_toml_str(prof.scrape_template_file)}",
            f"schema_file = {_toml_str(prof.schema_file)}",
            f"css_file = {_toml_str(prof.css_file)}",
            f"front_file = {_toml_str(prof.front_file)}",
            f"back_file = {_toml_str(prof.back_file)}",
            f"key_field = {_toml_str(prof.key_field)}",
        ])
        if prof.tag_field:
            lines.append(f"tag_field = {_toml_str(prof.tag_field)}")
        lines.extend([
            f"tag_prefix = {_toml_str(prof.tag_prefix)}",
            f"words_file = {_toml_str(prof.words_file)}",
            f"deck = {_toml_str(prof.deck)}",
            f"source_deck = {_toml_str(prof.source_deck)}",
            f"note_type = {_toml_str(prof.note_type)}",
            f"cache_file = {_toml_str(prof.cache_file)}",
        ])

    lines.append("")
    out = Path(path)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
