from typing import Literal

from pydantic import BaseModel, Field


class ExamplePair(BaseModel):
    de: str
    en: str


class CardData(BaseModel):
    word: str
    ipa: str = Field(
        min_length=1, description="Standard German IPA transcription, e.g. tɪʃ"
    )
    part_of_speech: Literal[
        "noun",
        "verb",
        "adjective",
        "adverb",
        "preposition",
        "phrase",
    ]
    meanings: list[str] = Field(min_length=1)
    examples: list[ExamplePair] = Field(default_factory=list)
    article: Literal["der", "die", "das"] | None = None
    plural: str | None = None
    conjugation_present: str | None = None
    auxiliary: str | None = None
    prateritum: str | None = None
    perfekt: str | None = None
    comparative: str | None = None
    superlative: str | None = None
    government: str | None = None
    notes: str | None = None
