import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import quote
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DWDSSense:
    definition: str
    examples: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DWDSEntry:
    query: str
    lemma: str
    grammar: str = ""
    cefr: str = ""
    audio_url: str = ""
    senses: list[DWDSSense] = field(default_factory=list)
    definitions: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)

    def to_prompt_text(self) -> str:
        lines = [f"Query: {self.query}", f"Lemma: {self.lemma}"]
        if self.grammar:
            lines.append(f"Grammar: {self.grammar}")
        if self.cefr:
            lines.append(f"CEFR: {self.cefr}")
        if self.senses:
            lines.append("Senses (DE):")
            for idx, sense in enumerate(self.senses, start=1):
                lines.append(f"{idx}. {sense.definition}")
                for ex in sense.examples:
                    lines.append(f"   - {ex}")
        else:
            if self.definitions:
                lines.append("Definitions (DE):")
                lines.extend(f"- {d}" for d in self.definitions)
            if self.examples:
                lines.append("Examples (DE):")
                lines.extend(f"- {e}" for e in self.examples)
        return "\n".join(lines)


def _clean_query(word: str) -> str:
    stripped = word.strip()
    parts = stripped.split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() in {"der", "die", "das"}:
        return parts[1]
    return stripped


def _belongs_to_lesart(el: Tag, lesart: Tag) -> bool:
    parent = el.find_parent("div", class_="dwdswb-lesart")
    return parent is lesart


def parse_dwds_html(html: str, query: str, max_examples: int = 5) -> DWDSEntry:
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one("div.dwdswb-artikel") or soup

    lemma_el = article.select_one("h1.dwdswb-ft-lemmaansatz")
    lemma = lemma_el.get_text(" ", strip=True) if lemma_el else _clean_query(query)

    grammar = ""
    for block in article.select("div.dwdswb-ft-block"):
        label = block.select_one(".dwdswb-ft-blocklabel")
        if label and "Form / Grammatik" in label.get_text():
            text_el = block.select_one(".dwdswb-ft-blocktext")
            if text_el:
                grammar = re.sub(r"\s+", " ", text_el.get_text(" ", strip=True))
            break

    cefr = ""
    goethe_el = soup.select_one("p.goethe a")
    if goethe_el:
        cefr = goethe_el.get_text(" ", strip=True)

    audio_url = ""
    audio_el = article.select_one("a.dwdswb-pronounciation[href]")
    if audio_el:
        audio_url = str(audio_el["href"])

    definitions: list[str] = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.string or "")
        except json.JSONDecodeError:
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("@type")
            if item_type == "DefinedTerm" and item.get("description"):
                desc = str(item["description"]).strip()
                if desc and desc not in definitions:
                    definitions.append(desc)
            elif item_type == "AudioObject" and not audio_url and item.get("contentUrl"):
                audio_url = str(item["contentUrl"])

    senses: list[DWDSSense] = []
    seen_defs: set[str] = set()
    for lesart in article.select("div.dwdswb-lesart"):
        def_texts: list[str] = []
        for def_el in lesart.select("span.dwdswb-definition"):
            if not _belongs_to_lesart(def_el, lesart):
                continue
            text = re.sub(r"\s+", " ", def_el.get_text(" ", strip=True))
            if text and text not in def_texts:
                def_texts.append(text)
        if not def_texts:
            continue
        combined_def = "; ".join(def_texts)
        if combined_def in seen_defs:
            continue
        seen_defs.add(combined_def)

        sense_examples: list[str] = []
        for ex_el in lesart.select("div.dwdswb-kompetenzbeispiel span.dwdswb-belegtext"):
            if not _belongs_to_lesart(ex_el, lesart):
                continue
            text = re.sub(r"\s+", " ", ex_el.get_text(" ", strip=True))
            if text and text not in sense_examples:
                sense_examples.append(text)
            if len(sense_examples) >= max_examples:
                break

        senses.append(DWDSSense(definition=combined_def, examples=sense_examples))

    if not definitions:
        definitions = [s.definition for s in senses]

    examples: list[str] = []
    for ex_el in article.select("div.dwdswb-kompetenzbeispiel span.dwdswb-belegtext"):
        text = re.sub(r"\s+", " ", ex_el.get_text(" ", strip=True))
        if text and text not in examples:
            examples.append(text)
        if len(examples) >= max_examples * max(len(senses), 1):
            break

    return DWDSEntry(
        query=query,
        lemma=lemma,
        grammar=grammar,
        cefr=cefr,
        audio_url=audio_url,
        senses=senses,
        definitions=definitions,
        examples=examples,
    )


def fetch_dwds_entry(
    word: str,
    base_url: str = "https://www.dwds.de/wb",
    timeout: float = 10.0,
    max_examples: int = 5,
) -> DWDSEntry:
    lookup = _clean_query(word)
    url = f"{base_url.rstrip('/')}/{quote(lookup)}"
    logger.info("Scraping DWDS: %s", url)
    req = Request(url, headers={"User-Agent": "german-cards/0.1"})
    with urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    entry = parse_dwds_html(html, query=word, max_examples=max_examples)
    logger.info(
        "Parsed DWDS '%s': %d senses, %d definitions, %d examples",
        entry.lemma,
        len(entry.senses),
        len(entry.definitions),
        len(entry.examples),
    )
    return entry
