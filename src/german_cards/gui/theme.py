from __future__ import annotations

from dataclasses import dataclass

import flet as ft


@dataclass(frozen=True)
class Palette:
    dark: bool
    canvas: str
    sidebar: str
    surface: str
    surface_alt: str
    surface_hover: str
    border: str
    border_strong: str
    text: str
    text_muted: str
    text_subtle: str
    accent: str
    accent_secondary: str
    accent_soft: str
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    danger: str
    danger_soft: str
    info: str
    info_soft: str
    der_color: str
    die_color: str
    das_color: str
    terminal_bg: str
    terminal_text: str
    shadow: str


DARK_PALETTE = Palette(
    dark=True,
    canvas="#090D16",
    sidebar="#0D1322",
    surface="#121A2B",
    surface_alt="#172036",
    surface_hover="#1D2842",
    border="#23304A",
    border_strong="#334568",
    text="#F1F5F9",
    text_muted="#94A3B8",
    text_subtle="#64748B",
    accent="#6366F1",
    accent_secondary="#8B5CF6",
    accent_soft="#1E1F4B",
    success="#10B981",
    success_soft="#0B2D26",
    warning="#F59E0B",
    warning_soft="#2D220B",
    danger="#F43F5E",
    danger_soft="#33111E",
    info="#38BDF8",
    info_soft="#0C2638",
    der_color="#38BDF8",
    die_color="#FB7185",
    das_color="#34D399",
    terminal_bg="#060911",
    terminal_text="#CBD5E1",
    shadow="#66000000",
)

LIGHT_PALETTE = Palette(
    dark=False,
    canvas="#F4F6FB",
    sidebar="#FFFFFF",
    surface="#FFFFFF",
    surface_alt="#F8FAFC",
    surface_hover="#EEF2FF",
    border="#E2E8F0",
    border_strong="#CBD5E1",
    text="#0F172A",
    text_muted="#475569",
    text_subtle="#94A3B8",
    accent="#4F46E5",
    accent_secondary="#7C3AED",
    accent_soft="#EEF2FF",
    success="#059669",
    success_soft="#ECFDF5",
    warning="#D97706",
    warning_soft="#FFFBEB",
    danger="#E11D48",
    danger_soft="#FFF1F2",
    info="#0284C7",
    info_soft="#F0F9FF",
    der_color="#1D4ED8",
    die_color="#BE123C",
    das_color="#15803D",
    terminal_bg="#0F172A",
    terminal_text="#E2E8F0",
    shadow="#180F172A",
)


def accent_gradient(p: Palette) -> ft.LinearGradient:
    return ft.LinearGradient(
        begin=ft.Alignment.TOP_LEFT,
        end=ft.Alignment.BOTTOM_RIGHT,
        colors=[p.accent, p.accent_secondary],
    )


def hero_gradient(p: Palette) -> ft.LinearGradient:
    if p.dark:
        return ft.LinearGradient(
            begin=ft.Alignment.TOP_LEFT,
            end=ft.Alignment.BOTTOM_RIGHT,
            colors=["#1B2145", "#151934", "#111827"],
        )
    return ft.LinearGradient(
        begin=ft.Alignment.TOP_LEFT,
        end=ft.Alignment.BOTTOM_RIGHT,
        colors=["#EEF2FF", "#F5F3FF", "#FFFFFF"],
    )


def glass_card(
    p: Palette,
    content: ft.Control,
    *,
    padding: ft.Padding | int = 20,
    radius: int = 16,
    bgcolor: str | None = None,
    gradient: ft.Gradient | None = None,
    expand: bool | int = False,
    width: int | None = None,
    height: int | None = None,
) -> ft.Container:
    pad = ft.Padding.all(padding) if isinstance(padding, int) else padding
    return ft.Container(
        content=content,
        padding=pad,
        bgcolor=None if gradient is not None else (bgcolor or p.surface),
        gradient=gradient,
        border=ft.Border.all(1, p.border),
        border_radius=ft.BorderRadius.all(radius),
        shadow=ft.BoxShadow(
            spread_radius=0,
            blur_radius=24,
            color=p.shadow,
            offset=ft.Offset(0, 8),
        ),
        expand=expand,
        width=width,
        height=height,
    )


def pill_badge(
    label: str,
    *,
    fg: str,
    bg: str,
    icon: ft.IconData | None = None,
    size: int = 12,
) -> ft.Container:
    controls: list[ft.Control] = []
    if icon is not None:
        controls.append(ft.Icon(icon, size=size + 2, color=fg))
    controls.append(
        ft.Text(
            label,
            size=size,
            weight=ft.FontWeight.W_600,
            color=fg,
            no_wrap=True,
        )
    )
    return ft.Container(
        content=ft.Row(
            controls=controls,
            spacing=5,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=bg,
        border_radius=ft.BorderRadius.all(999),
        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
    )


def input_border(p: Palette, *, radius: int = 12) -> dict:
    return {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(
            border_radius=radius,
            side=ft.BorderSide(width=1, color=p.border),
        ),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(
            border_radius=radius,
            side=ft.BorderSide(width=1.8, color=p.accent),
        ),
    }


def pos_colors(pos: str, p: Palette) -> tuple[str, str]:
    mapping = {
        "noun": (p.der_color, p.info_soft),
        "verb": (p.accent, p.accent_soft),
        "adjective": (p.das_color, p.success_soft),
        "adverb": (p.warning, p.warning_soft),
        "preposition": (p.die_color, p.danger_soft),
        "phrase": (p.accent_secondary, p.accent_soft),
    }
    return mapping.get(pos, (p.text_muted, p.surface_alt))


def stat_tile(
    p: Palette,
    title: str,
    value_control: ft.Text,
    subtitle: str,
    icon: ft.IconData,
    accent: str,
    soft_bg: str,
) -> ft.Container:
    return glass_card(
        p,
        padding=16,
        radius=16,
        expand=True,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Column(
                    spacing=3,
                    controls=[
                        ft.Text(
                            title,
                            size=12,
                            weight=ft.FontWeight.W_600,
                            color=p.text_muted,
                        ),
                        value_control,
                        ft.Text(subtitle, size=11, color=p.text_subtle),
                    ],
                ),
                ft.Container(
                    width=42,
                    height=42,
                    border_radius=ft.BorderRadius.all(12),
                    bgcolor=soft_bg,
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(icon, size=22, color=accent),
                ),
            ],
        ),
    )
