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
    REPLACE = "replace"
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
    css_file: Path = Path("templates/card.css")
    front_file: Path = Path("templates/front.html")
    back_file: Path = Path("templates/back.html")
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
