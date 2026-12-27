from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup, Tag

logger = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class CambridgeSense:
    definition: str
    examples: list[str] = field(default_factory=list)
    phrase_prefix: str = ""
    image_url: str = ""


@dataclass(frozen=True)
class CambridgeEntry:
    query: str
    lemma: str
    part_of_speech: str = ""
    uk_ipa: str = ""
    us_ipa: str = ""
    senses: list[CambridgeSense] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    found: bool = True

    def to_prompt_text(self) -> str:
        lines = [f"Query: {self.query}", f"Lemma: {self.lemma}"]
        if not self.found:
            lines.append(
                "Note: No exact Cambridge Dictionary page was found "
                "(may be a typo, inflected form, or multi-word idiom). "
                "Correct the spelling if needed and generate an accurate entry."
            )
            return "\n".join(lines)
        if self.part_of_speech:
            lines.append(f"Part of speech: {self.part_of_speech}")
        if self.us_ipa:
            lines.append(f"US IPA: {self.us_ipa}")
        if self.uk_ipa:
            lines.append(f"UK IPA: {self.uk_ipa}")
        if self.senses:
            lines.append("Senses (Cambridge Dictionary):")
            for idx, sense in enumerate(self.senses, start=1):
                prefix = f"[{sense.phrase_prefix}] " if sense.phrase_prefix else ""
                lines.append(f"{idx}. {prefix}{sense.definition}")
                for ex in sense.examples:
                    lines.append(f"   - {ex}")
        return "\n".join(lines)


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _url_slug(word: str) -> str:
    slug = _clean_text(word).lower()
    slug = re.sub(r"[\s/]+", "-", slug)
    return quote(slug, safe="-")


def _fetch_html(url: str, timeout: float) -> str:
    req = Request(url, headers={"User-Agent": _USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _parse_ipa_from_soup(soup: BeautifulSoup) -> tuple[str, str]:
    uk_ipa = ""
    us_ipa = ""
    # Inline dictionary header pronunciation blocks (span.uk / span.us)
    for region, attr in (("uk", "uk"), ("us", "us")):
        region_el = soup.select_one(f"span.{region}.dpron-i span.ipa")
        if region_el:
            val = _clean_text(region_el.get_text(" ", strip=True))
            if attr == "uk":
                uk_ipa = val
            else:
                us_ipa = val

    # Fallback: pronunciation page structure (span.pron-info)
    if not uk_ipa or not us_ipa:
        for block in soup.select("span.pron-info"):
            region_span = block.select_one("span.daud")
            ipa_span = block.select_one("span.ipa")
            if not region_span or not ipa_span:
                continue
            region = _clean_text(region_span.get_text()).upper()
            ipa = _clean_text(ipa_span.get_text())
            if region == "UK" and not uk_ipa:
                uk_ipa = ipa
            elif region == "US" and not us_ipa:
                us_ipa = ipa
    return uk_ipa, us_ipa


def _parse_def_block(
    block: Tag,
    *,
    image_base: str,
    max_examples: int,
    phrase_prefix: str = "",
) -> CambridgeSense | None:
    def_el = block.select_one("div.def")
    definition = _clean_text(def_el.get_text(" ", strip=True)) if def_el else ""
    if not definition:
        return None
    examples: list[str] = []
    for ex_el in block.select("div.examp span.eg"):
        text = _clean_text(ex_el.get_text(" ", strip=True))
        if text and text not in examples:
            examples.append(text)
        if len(examples) >= max_examples:
            break

    image_url = ""
    img_tag = block.select_one("amp-img[src]")
    if img_tag and img_tag.get("src"):
        src = str(img_tag["src"])
        image_url = f"{image_base.rstrip('/')}{src}" if src.startswith("/") else src

    return CambridgeSense(
        definition=definition,
        examples=examples,
        phrase_prefix=phrase_prefix,
        image_url=image_url,
    )


def parse_cambridge_html(
    html: str,
    query: str,
    *,
    max_examples: int = 4,
    image_base: str = "https://dictionary.cambridge.org",
) -> CambridgeEntry:
    soup = BeautifulSoup(html, "html.parser")
    entry = soup.select_one("div.entry") or soup.select_one("div.idiom-block")
    if entry is None:
        return CambridgeEntry(query=query, lemma=_clean_text(query), found=False)

    headword_el = entry.select_one("span.hw.dhw") or entry.select_one("h2.tw-bw")
    lemma = _clean_text(headword_el.get_text(" ", strip=True)) if headword_el else _clean_text(query)

    pos_el = entry.select_one("span.pos.dpos") or entry.select_one("span.pos")
    pos = _clean_text(pos_el.get_text(" ", strip=True)) if pos_el else ""

    uk_ipa, us_ipa = _parse_ipa_from_soup(entry)

    senses: list[CambridgeSense] = []
    seen_defs: set[tuple[str, str]] = set()
    image_urls: list[str] = []

    def _add_sense(sense: CambridgeSense | None) -> None:
        if sense is None:
            return
        key = (sense.phrase_prefix, sense.definition)
        if key in seen_defs:
            return
        seen_defs.add(key)
        senses.append(sense)
        if sense.image_url and sense.image_url not in image_urls:
            image_urls.append(sense.image_url)

    if "idiom-block" in (entry.get("class") or []):
        for db in entry.select("div.def-block"):
            _add_sense(_parse_def_block(db, image_base=image_base, max_examples=max_examples))
    else:
        for body in entry.select("div.sense-body"):
            for phrase in body.select("div.phrase-block"):
                title_el = phrase.select_one("span.phrase-title")
                phrase_text = _clean_text(title_el.get_text(" ", strip=True)) if title_el else ""
                for db in phrase.select("div.def-block"):
                    _add_sense(
                        _parse_def_block(
                            db,
                            image_base=image_base,
                            max_examples=max_examples,
                            phrase_prefix=phrase_text,
                        )
                    )
            for db in body.select("div.def-block"):
                if db.find_parent("div", class_="phrase-block"):
                    continue
                _add_sense(_parse_def_block(db, image_base=image_base, max_examples=max_examples))

        if not senses:
            for db in entry.select("div.ddef_block"):
                _add_sense(_parse_def_block(db, image_base=image_base, max_examples=max_examples))

        # Extra examples from "More examples" accordion if last sense is light on examples
        accordion = entry.select_one("amp-accordion")
        if accordion and senses:
            extra = [
                _clean_text(li.get_text(" ", strip=True))
                for li in accordion.select("li.eg")
            ]
            extra = [e for e in extra if e]
            if extra and len(senses[-1].examples) < max_examples:
                merged = list(dict.fromkeys([*senses[-1].examples, *extra]))[:max_examples]
                last = senses[-1]
                senses[-1] = CambridgeSense(
                    definition=last.definition,
                    examples=merged,
                    phrase_prefix=last.phrase_prefix,
                    image_url=last.image_url,
                )

    return CambridgeEntry(
        query=query,
        lemma=lemma,
        part_of_speech=pos,
        uk_ipa=uk_ipa,
        us_ipa=us_ipa,
        senses=senses,
        image_urls=image_urls,
        found=bool(senses),
    )


def fetch_cambridge_entry(
    word: str,
    *,
    base_url: str = "https://dictionary.cambridge.org/dictionary/english",
    pronunciation_url: str = "https://dictionary.cambridge.org/pronunciation/english",
    timeout: float = 10.0,
    max_examples: int = 4,
) -> CambridgeEntry:
    slug = _url_slug(word)
    url = f"{base_url.rstrip('/')}/{slug}"
    logger.info("Scraping Cambridge Dictionary: %s", url)
    try:
        html = _fetch_html(url, timeout=timeout)
    except (HTTPError, URLError, TimeoutError) as exc:
        logger.warning("Cambridge lookup failed for '%s' (%s); falling back to LLM", word, exc)
        return CambridgeEntry(query=word, lemma=_clean_text(word), found=False)

    entry = parse_cambridge_html(html, query=word, max_examples=max_examples)

    # Fetch dedicated pronunciation page only if inline IPA was missing
    if entry.found and (not entry.uk_ipa and not entry.us_ipa):
        try:
            pron_html = _fetch_html(f"{pronunciation_url.rstrip('/')}/{slug}", timeout=timeout)
            uk_ipa, us_ipa = _parse_ipa_from_soup(BeautifulSoup(pron_html, "html.parser"))
            entry = CambridgeEntry(
                query=entry.query,
                lemma=entry.lemma,
                part_of_speech=entry.part_of_speech,
                uk_ipa=uk_ipa or entry.uk_ipa,
                us_ipa=us_ipa or entry.us_ipa,
                senses=entry.senses,
                image_urls=entry.image_urls,
                found=entry.found,
            )
        except Exception:
            pass

    logger.info(
        "Parsed Cambridge '%s': found=%s, %d senses (US=%s, UK=%s)",
        entry.lemma,
        entry.found,
        len(entry.senses),
        entry.us_ipa or "-",
        entry.uk_ipa or "-",
    )
    return entry
