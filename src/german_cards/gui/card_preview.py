from __future__ import annotations

from typing import Any

import flet as ft

from german_cards.config import Settings
from german_cards.gui.theme import (
    Palette,
    accent_gradient,
    glass_card,
    pill_badge,
    pos_colors,
)
from german_cards.models import CardData, CardNode
from german_cards.renderer import TemplateRenderer


def _human_label(field_name: str) -> str:
    return field_name.replace("_", " ").strip().upper()


def _render_list_item_object(idx: int, item: CardNode, p: Palette) -> ft.Container:
    scalars: list[tuple[str, str]] = []
    nested_lists: list[tuple[str, list[Any]]] = []
    nested_dicts: list[tuple[str, CardNode]] = []

    for k, v in item.items():
        if v is None or v == "" or v == []:
            continue
        if isinstance(v, list):
            nested_lists.append((k, v))
        elif isinstance(v, CardNode):
            nested_dicts.append((k, v))
        else:
            scalars.append((k, str(v)))

    title_text = scalars[0][1] if scalars else f"Item {idx}"
    extra_badges = scalars[1:]

    header_row_controls: list[ft.Control] = [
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
            title_text,
            size=16,
            weight=ft.FontWeight.W_700,
            color=p.text,
            expand=True,
        ),
    ]
    for _, badge_val in extra_badges:
        header_row_controls.append(
            pill_badge(badge_val, fg=p.accent, bg=p.accent_soft, size=11)
        )

    sub_controls: list[ft.Control] = [
        ft.Row(
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=header_row_controls,
        )
    ]

    for _, sub_list in nested_lists:
        for elem in sub_list:
            if isinstance(elem, CardNode):
                vals = [
                    (ek, str(ev))
                    for ek, ev in elem.items()
                    if ev is not None and str(ev).strip()
                ]
                if len(vals) == 2:
                    sub_controls.append(
                        ft.Container(
                            padding=ft.Padding.only(left=12, top=4, bottom=4),
                            border=ft.Border.only(left=ft.BorderSide(2, p.accent)),
                            content=ft.Text(
                                size=14,
                                spans=[
                                    ft.TextSpan(
                                        vals[0][1],
                                        style=ft.TextStyle(
                                            color=p.text,
                                            weight=ft.FontWeight.W_500,
                                        ),
                                    ),
                                    ft.TextSpan(
                                        f"  =  {vals[1][1]}",
                                        style=ft.TextStyle(color=p.text_muted),
                                    ),
                                ],
                            ),
                        )
                    )
                elif vals:
                    sub_controls.append(
                        ft.Container(
                            padding=ft.Padding.only(left=12, top=4, bottom=4),
                            border=ft.Border.only(left=ft.BorderSide(2, p.accent)),
                            content=ft.Text(
                                "  ·  ".join(f"{k}: {v}" for k, v in vals),
                                size=14,
                                color=p.text,
                            ),
                        )
                    )
            elif elem is not None and str(elem).strip():
                sub_controls.append(
                    ft.Container(
                        padding=ft.Padding.only(left=12, top=3, bottom=3),
                        border=ft.Border.only(left=ft.BorderSide(2, p.accent)),
                        content=ft.Text(str(elem), size=14, color=p.text),
                    )
                )

    for nk, nd in nested_dicts:
        kv_lines = [
            f"{_human_label(dk)}: {dv}"
            for dk, dv in nd.items()
            if dv is not None and str(dv).strip()
        ]
        if kv_lines:
            sub_controls.append(
                ft.Text(
                    f"{_human_label(nk)} — " + " · ".join(kv_lines),
                    size=13,
                    color=p.text_muted,
                )
            )

    return ft.Container(
        margin=ft.Margin.only(top=6),
        padding=ft.Padding.all(12),
        bgcolor=p.surface_alt,
        border=ft.Border.all(1, p.border),
        border_radius=ft.BorderRadius.all(12),
        content=ft.Column(spacing=6, controls=sub_controls),
    )


def build_front_face(card: CardData, settings: Settings, p: Palette) -> ft.Container:
    title = card.key(settings.style.key_field) or "(untitled)"
    tag_val = card.tag_value(settings.style.tag_field)
    controls: list[ft.Control] = []
    if tag_val:
        fg, bg = pos_colors(tag_val.lower(), p)
        controls.append(pill_badge(tag_val.upper(), fg=fg, bg=bg, size=11))
    controls.append(
        ft.Text(
            title,
            size=40,
            weight=ft.FontWeight.W_800,
            color=p.text,
            text_align=ft.TextAlign.CENTER,
        )
    )
    controls.append(
        ft.Text(
            "Click Show Back to inspect card fields",
            size=13,
            color=p.text_subtle,
        )
    )
    return glass_card(
        p,
        padding=36,
        radius=20,
        height=440,
        content=ft.Column(
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=14,
            controls=controls,
        ),
    )


def build_back_face(card: CardData, settings: Settings, p: Palette) -> ft.Container:
    key_field = settings.style.key_field
    tag_field = settings.style.tag_field
    title = card.key(key_field) or "(untitled)"
    tag_val = card.tag_value(tag_field)

    header_controls: list[ft.Control] = [
        ft.Text(
            title,
            size=26,
            weight=ft.FontWeight.W_800,
            color=p.text,
            expand=True,
        )
    ]
    if tag_val:
        fg, bg = pos_colors(tag_val.lower(), p)
        header_controls.append(pill_badge(tag_val.upper(), fg=fg, bg=bg, size=11))

    body_controls: list[ft.Control] = [
        ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=header_controls,
        )
    ]

    skip_fields = {key_field}
    if tag_field:
        skip_fields.add(tag_field)

    scalar_rows: list[ft.Control] = []
    structured_sections: list[ft.Control] = []

    for field_name, value in card.items():
        if field_name in skip_fields or value is None or value == "" or value == []:
            continue

        if isinstance(value, list):
            section_items: list[ft.Control] = [
                ft.Container(
                    margin=ft.Margin.only(top=12),
                    content=ft.Text(
                        _human_label(field_name),
                        size=11,
                        weight=ft.FontWeight.W_700,
                        color=p.text_subtle,
                    ),
                )
            ]
            for idx, elem in enumerate(value, start=1):
                if isinstance(elem, CardNode):
                    section_items.append(_render_list_item_object(idx, elem, p))
                elif elem is not None and str(elem).strip():
                    section_items.append(
                        ft.Container(
                            margin=ft.Margin.only(top=4),
                            padding=ft.Padding.only(left=12, top=4, bottom=4),
                            border=ft.Border.only(left=ft.BorderSide(2, p.accent)),
                            content=ft.Text(str(elem), size=14, color=p.text),
                        )
                    )
            structured_sections.extend(section_items)

        elif isinstance(value, CardNode):
            kv_controls = [
                ft.Text(
                    size=14,
                    spans=[
                        ft.TextSpan(
                            f"{_human_label(k)}: ",
                            style=ft.TextStyle(
                                color=p.text_muted,
                                weight=ft.FontWeight.W_600,
                            ),
                        ),
                        ft.TextSpan(str(v), style=ft.TextStyle(color=p.text)),
                    ],
                )
                for k, v in value.items()
                if v is not None and str(v).strip()
            ]
            if kv_controls:
                structured_sections.append(
                    ft.Container(
                        margin=ft.Margin.only(top=10),
                        padding=ft.Padding.all(12),
                        bgcolor=p.surface_alt,
                        border=ft.Border.all(1, p.border),
                        border_radius=ft.BorderRadius.all(12),
                        content=ft.Column(
                            spacing=4,
                            controls=[
                                ft.Text(
                                    _human_label(field_name),
                                    size=11,
                                    weight=ft.FontWeight.W_700,
                                    color=p.text_subtle,
                                ),
                                *kv_controls,
                            ],
                        ),
                    )
                )
        else:
            scalar_rows.append(
                ft.Text(
                    size=14,
                    spans=[
                        ft.TextSpan(
                            f"{_human_label(field_name)}: ",
                            style=ft.TextStyle(
                                color=p.text_muted,
                                weight=ft.FontWeight.W_600,
                            ),
                        ),
                        ft.TextSpan(str(value), style=ft.TextStyle(color=p.text)),
                    ],
                )
            )

    if scalar_rows:
        body_controls.append(
            ft.Container(
                margin=ft.Margin.only(top=10),
                padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                bgcolor=p.surface_alt,
                border=ft.Border.all(1, p.border),
                border_radius=ft.BorderRadius.all(12),
                content=ft.Column(spacing=4, controls=scalar_rows),
            )
        )

    body_controls.extend(structured_sections)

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
