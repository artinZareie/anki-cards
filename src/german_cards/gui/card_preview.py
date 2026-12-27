from __future__ import annotations

import flet as ft

from german_cards.gui.theme import Palette, accent_gradient, glass_card, pill_badge, pos_colors
from german_cards.models import CardData
from german_cards.renderer import TemplateRenderer


def _article_color(article: str | None, p: Palette) -> str:
    if article == "der":
        return p.der_color
    if article == "die":
        return p.die_color
    if article == "das":
        return p.das_color
    return p.text


def build_front_face(card: CardData, p: Palette) -> ft.Container:
    fg, bg = pos_colors(card.part_of_speech, p)
    return glass_card(
        p,
        padding=36,
        radius=20,
        height=440,
        content=ft.Column(
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=14,
            controls=[
                pill_badge(card.part_of_speech.upper(), fg=fg, bg=bg, size=11),
                ft.Text(
                    card.word,
                    size=40,
                    weight=ft.FontWeight.W_800,
                    color=p.text,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "Click Flip to inspect meanings & examples",
                    size=13,
                    color=p.text_subtle,
                ),
            ],
        ),
    )


def build_back_face(card: CardData, p: Palette) -> ft.Container:
    fg, bg = pos_colors(card.part_of_speech, p)

    # Header spans matching templates/back.html
    header_spans: list[ft.TextSpan] = []
    if card.part_of_speech == "noun":
        if card.article:
            header_spans.append(
                ft.TextSpan(
                    f"{card.article} ",
                    style=ft.TextStyle(
                        color=_article_color(card.article, p),
                        weight=ft.FontWeight.W_800,
                    ),
                )
            )
        header_spans.append(
            ft.TextSpan(
                card.word,
                style=ft.TextStyle(color=p.text, weight=ft.FontWeight.W_800),
            )
        )
        if card.plural:
            header_spans.append(
                ft.TextSpan(
                    f"  /  pl. die {card.plural}",
                    style=ft.TextStyle(
                        color=p.text_muted,
                        size=18,
                        weight=ft.FontWeight.W_500,
                    ),
                )
            )
    elif card.part_of_speech == "verb":
        cap_word = card.word[:1].upper() + card.word[1:]
        header_spans.append(
            ft.TextSpan(
                cap_word,
                style=ft.TextStyle(color=p.text, weight=ft.FontWeight.W_800),
            )
        )
    elif card.government:
        header_spans.append(
            ft.TextSpan(
                card.word,
                style=ft.TextStyle(color=p.text, weight=ft.FontWeight.W_800),
            )
        )
        header_spans.append(
            ft.TextSpan(
                f" ({card.government})",
                style=ft.TextStyle(
                    color=p.text_muted,
                    size=18,
                    weight=ft.FontWeight.W_500,
                ),
            )
        )
    else:
        header_spans.append(
            ft.TextSpan(
                card.word,
                style=ft.TextStyle(color=p.text, weight=ft.FontWeight.W_800),
            )
        )

    body_controls: list[ft.Control] = [
        ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Text(spans=header_spans, size=26, expand=True),
                pill_badge(card.part_of_speech.upper(), fg=fg, bg=bg, size=11),
            ],
        )
    ]

    if card.ipa:
        body_controls.append(
            ft.Text(
                f"/{card.ipa.strip('/')}/",
                size=15,
                color=p.text_muted,
                italic=True,
            )
        )

    # Grammar box
    grammar_lines: list[str] = []
    if card.part_of_speech == "verb":
        if card.conjugation_present:
            grammar_lines.append(card.conjugation_present)
        if card.auxiliary:
            grammar_lines.append(f"Auxiliary: {card.auxiliary}")
        forms = [f for f in (card.prateritum, card.perfekt, card.government) if f]
        if forms:
            grammar_lines.append(" · ".join(forms))
    elif card.part_of_speech == "adjective":
        grads = [g for g in (card.comparative, card.superlative) if g]
        if grads:
            grammar_lines.append(" / ".join(grads))
        if card.government:
            grammar_lines.append(card.government)
    elif card.part_of_speech != "noun" and card.government:
        grammar_lines.append(card.government)

    if grammar_lines:
        body_controls.append(
            ft.Container(
                margin=ft.Margin.only(top=8),
                padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                bgcolor=p.surface_alt,
                border=ft.Border.all(1, p.border),
                border_radius=ft.BorderRadius.all(12),
                content=ft.Column(
                    spacing=4,
                    controls=[
                        ft.Text(line, size=14, color=p.text)
                        for line in grammar_lines
                    ],
                ),
            )
        )

    # Meanings & Nested Examples
    body_controls.append(
        ft.Container(
            margin=ft.Margin.only(top=12),
            content=ft.Text(
                "MEANINGS & EXAMPLES",
                size=11,
                weight=ft.FontWeight.W_700,
                color=p.text_subtle,
            ),
        )
    )

    for idx, entry in enumerate(card.meanings, start=1):
        ex_controls: list[ft.Control] = []
        for ex in entry.examples:
            ex_controls.append(
                ft.Container(
                    padding=ft.Padding.only(left=12, top=4, bottom=4),
                    border=ft.Border.only(left=ft.BorderSide(2, p.accent)),
                    content=ft.Text(
                        size=14,
                        spans=[
                            ft.TextSpan(
                                ex.de,
                                style=ft.TextStyle(
                                    color=p.text,
                                    weight=ft.FontWeight.W_500,
                                ),
                            ),
                            ft.TextSpan(
                                f"  =  {ex.en}",
                                style=ft.TextStyle(color=p.text_muted),
                            ),
                        ],
                    ),
                )
            )

        body_controls.append(
            ft.Container(
                margin=ft.Margin.only(top=6),
                padding=ft.Padding.all(12),
                bgcolor=p.surface_alt,
                border=ft.Border.all(1, p.border),
                border_radius=ft.BorderRadius.all(12),
                content=ft.Column(
                    spacing=6,
                    controls=[
                        ft.Row(
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Container(
                                    width=22,
                                    height=22,
                                    border_radius=ft.BorderRadius.all(999),
                                    gradient=accent_gradient(p),
                                    alignment=ft.Alignment.CENTER,
                                    content=ft.Text(
                                        str(idx),
                                        size=12,
                                        weight=ft.FontWeight.W_700,
                                        color=ft.Colors.WHITE,
                                    ),
                                ),
                                ft.Text(
                                    entry.meaning,
                                    size=16,
                                    weight=ft.FontWeight.W_700,
                                    color=p.text,
                                    expand=True,
                                ),
                            ],
                        ),
                        *ex_controls,
                    ],
                ),
            )
        )

    if card.notes:
        body_controls.append(
            ft.Container(
                margin=ft.Margin.only(top=12),
                padding=ft.Padding.only(top=10),
                border=ft.Border.only(top=ft.BorderSide(1, p.border)),
                content=ft.Row(
                    spacing=8,
                    controls=[
                        ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=16, color=p.text_subtle),
                        ft.Text(card.notes, size=13, color=p.text_muted, expand=True),
                    ],
                ),
            )
        )

    return glass_card(
        p,
        padding=24,
        radius=20,
        content=ft.Column(
            spacing=4,
            scroll=ft.ScrollMode.AUTO,
            controls=body_controls,
        ),
    )


def build_raw_html_face(card: CardData, renderer: TemplateRenderer, p: Palette) -> ft.Container:
    front_html = renderer.render_front(card)
    back_html = renderer.render_back(card)
    return glass_card(
        p,
        padding=20,
        radius=20,
        bgcolor=p.terminal_bg,
        content=ft.Column(
            spacing=12,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                ft.Text("FRONT HTML", size=11, weight=ft.FontWeight.W_700, color=p.info),
                ft.Text(
                    front_html,
                    font_family="monospace",
                    size=12,
                    color=p.terminal_text,
                    selectable=True,
                ),
                ft.Divider(color=p.border, height=1),
                ft.Text("BACK HTML", size=11, weight=ft.FontWeight.W_700, color=p.accent_secondary),
                ft.Text(
                    back_html,
                    font_family="monospace",
                    size=12,
                    color=p.terminal_text,
                    selectable=True,
                ),
            ],
        ),
    )
