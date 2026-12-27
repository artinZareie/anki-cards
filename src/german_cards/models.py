from typing import Literal

from pydantic import BaseModel, Field


class ExamplePair(BaseModel):
    de: str = Field(
        min_length=1,
        description="Complete, natural German example sentence with proper punctuation",
    )
    en: str = Field(
        min_length=1,
        description="Natural English translation of the German sentence",
    )


class MeaningEntry(BaseModel):
    meaning: str = Field(
        min_length=1,
        description="Concise English meaning (1-4 words)",
    )
    examples: list[ExamplePair] = Field(
        min_length=1,
        description="2-3 short, complete German example sentences illustrating this specific meaning",
    )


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
    meanings: list[MeaningEntry] = Field(
        min_length=1,
        description="Distinct English meanings ordered by frequency, each with its own examples",
    )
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
