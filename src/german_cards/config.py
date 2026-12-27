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
    DRY_RUN = "dry-run"


class FetchMode(StrEnum):
    LLM_FETCH = "llm"
    DICTIONARY_FETCH = "scrape"


class PromptConfig(BaseModel):
    template_file: Path = Path("prompts/system.md")
    dwds_template_file: Path = Path("prompts/dwds.md")


class TemplateOverride(BaseModel):
    front_file: Path | None = None
    back_file: Path | None = None


class StyleConfig(BaseModel):
    schema_file: Path = Path("templates/schema.json")
    css_file: Path = Path("templates/card.css")
    front_file: Path = Path("templates/front.html")
    back_file: Path = Path("templates/back.html")
    key_field: str = "word"
    tag_field: str | None = "part_of_speech"
    tag_prefix: str = "pos"
    pos_overrides: dict[str, TemplateOverride] = Field(default_factory=dict)
    word_overrides: dict[str, TemplateOverride] = Field(default_factory=dict)


class WordsConfig(BaseModel):
    file: Path | None = None


class AnkiConfig(BaseModel):
    url: str = "http://localhost:8765"
    port: int = 8765
    username: str = ""
    password: SecretStr = SecretStr("")
    deck: str = "Default"
    deck_mode: DeckMode = DeckMode.APPEND
    note_type: str = "GermanCard"
    timeout: float = 10.0


class LLMConfig(BaseModel):
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    temperature: float = 0.7
    max_tokens: int | None = None


class DWDSConfig(BaseModel):
    base_url: str = "https://www.dwds.de/wb"
    timeout: float = 10.0
    max_examples: int = 5


class CacheConfig(BaseModel):
    enabled: bool = True
    file: Path = Path(".cache/cards.jsonl")


class MethodConfig(BaseModel):
    method: FetchMode = FetchMode.LLM_FETCH
    workers: int = Field(default=4, ge=1)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CARDS_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        toml_file="cards.toml",
        extra="ignore",
    )

    prompt: PromptConfig = PromptConfig()
    style: StyleConfig = StyleConfig()
    words: WordsConfig = WordsConfig()
    anki: AnkiConfig = AnkiConfig()
    llm: LLMConfig = LLMConfig()
    dwds: DWDSConfig = DWDSConfig()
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


def load_settings(**overrides) -> Settings:
    return Settings(**overrides)


def _toml_str(value: str | Path) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def save_settings_to_toml(settings: Settings, path: str | Path = "cards.toml") -> Path:
    lines = [
        "[prompt]",
        f"template_file = {_toml_str(settings.prompt.template_file)}",
        f"dwds_template_file = {_toml_str(settings.prompt.dwds_template_file)}",
        "",
        "[style]",
        f"schema_file = {_toml_str(settings.style.schema_file)}",
        f"css_file = {_toml_str(settings.style.css_file)}",
        f"front_file = {_toml_str(settings.style.front_file)}",
        f"back_file = {_toml_str(settings.style.back_file)}",
        f"key_field = {_toml_str(settings.style.key_field)}",
    ]
    if settings.style.tag_field:
        lines.append(f"tag_field = {_toml_str(settings.style.tag_field)}")
    lines.extend([
        f"tag_prefix = {_toml_str(settings.style.tag_prefix)}",
        "",
        "[words]",
        f"file = {_toml_str(settings.words.file or Path('words.txt'))}",
        "",
        "[anki]",
        f"url = {_toml_str(settings.anki.url)}",
        f"port = {settings.anki.port}",
        f"username = {_toml_str(settings.anki.username)}",
        f"password = {_toml_str(settings.anki.password.get_secret_value())}",
        f"deck = {_toml_str(settings.anki.deck)}",
        '# Modes: "append", "replace-deck", "replace-words", "dry-run"',
        f"deck_mode = {_toml_str(settings.anki.deck_mode.value)}",
        f"note_type = {_toml_str(settings.anki.note_type)}",
        f"timeout = {settings.anki.timeout}",
        "",
        "[llm]",
        f"base_url = {_toml_str(settings.llm.base_url)}",
        f"model = {_toml_str(settings.llm.model)}",
        f"temperature = {settings.llm.temperature}",
    ])
    if settings.llm.max_tokens is not None:
        lines.append(f"max_tokens = {settings.llm.max_tokens}")
    lines.extend([
        "",
        "[dwds]",
        f"base_url = {_toml_str(settings.dwds.base_url)}",
        f"timeout = {settings.dwds.timeout}",
        f"max_examples = {settings.dwds.max_examples}",
        "",
        "[cache]",
        f"enabled = {'true' if settings.cache.enabled else 'false'}",
        f"file = {_toml_str(settings.cache.file)}",
        "",
        "[method]",
        f"method = {_toml_str(settings.method.method.value)}",
        f"workers = {settings.method.workers}",
        "",
    ])
    out = Path(path)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
