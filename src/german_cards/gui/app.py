from __future__ import annotations

import asyncio
import datetime
import logging
import threading
from pathlib import Path

import flet as ft
from enum import Enum
from typing import Any
from pydantic import BaseModel, SecretStr

from german_cards.anki_connect import (
    AnkiConnectClient,
    AnkiNote,
    normalize_word,
    push_to_anki,
    word_match_keys,
)
from german_cards.apkg import generate_apkg
from german_cards.cache import JsonlCache
from german_cards.config import DeckMode, Settings, load_settings, save_settings_to_toml
from german_cards.fetcher import create_fetcher, list_fetchers
from german_cards.llm_filter import filter_words_with_llm
from german_cards.gui.card_preview import (
    build_back_face,
    build_front_face,
    build_raw_html_face,
)
from german_cards.gui.theme import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    Palette,
    accent_gradient,
    glass_card,
    hero_gradient,
    input_border,
    pill_badge,
    pos_colors,
    stat_tile,
)
from german_cards.models import CardData, load_card_schema
from german_cards.renderer import TemplateRenderer


MODE_DESCRIPTIONS: dict[DeckMode, str] = {
    DeckMode.APPEND: "Don't touch existing cards — only add new words from your list.",
    DeckMode.REPLACE_DECK: "Fetch every card in the target Anki deck, regenerate & update in-place.",
    DeckMode.REPLACE_WORDS: "Update matching words in-place, add missing ones, leave others untouched.",
    DeckMode.MIGRATE: "Fetch words from an old source deck, regenerate & write into the new target deck (source untouched).",
}



class _GuiLogHandler(logging.Handler):
    def __init__(self, sink) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._sink(ts, record.levelname, record.getMessage())


def _parse_words_text(raw: str) -> list[str]:
    return list(
        dict.fromkeys(
            line.strip()
            for line in raw.splitlines()
            if line.strip() and not line.strip().startswith("#")
        )
    )


def _extract_unique_deck_words(notes: list[AnkiNote]) -> list[str]:
    words: list[str] = []
    seen: set[str] = set()
    for note in notes:
        if not note.word:
            continue
        norm = normalize_word(note.word)
        if norm not in seen:
            seen.add(norm)
            words.append(note.word)
    return words


class GermanCardsApp:
    def __init__(self, page: ft.Page) -> None:
        self.page = page
        self.settings: Settings = load_settings()
        self.dark_mode: bool = True
        self.active_nav: int = 0

        # Data state
        self.words_path: Path = self.settings.words.file or Path("words.txt")
        self.words_raw: str = (
            self.words_path.read_text(encoding="utf-8")
            if self.words_path.exists()
            else ""
        )
        self.cards: list[CardData] = []
        self.card_source_words: list[str] = []
        self.deck_notes: list[AnkiNote] = []
        self.available_decks: list[str] = [self.settings.anki.deck]
        self.anki_connected: bool = False
        self.anki_version: int = 0

        # Cards Inspector state
        self.selected_card_idx: int = 0
        self.card_show_back: bool = True
        self.card_show_raw: bool = False
        self.card_search_query: str = ""
        self.card_pos_filter: str = "all"

        # Anki Explorer state
        self.anki_search_query: str = ""

        # Templates Editor state
        self.active_template_key: str = "schema_file"
        self._settings_bindings: list[tuple[BaseModel, str, ft.Control, type]] = []
        self.force_refresh: bool = False
        self.llm_filter_query: str = ""
        self.template_buffers: dict[str, str] = {}

        # Execution / Progress state
        self.is_running: bool = False
        self.cancel_event: threading.Event | None = None
        self.progress_value: float = 0.0
        self.progress_label: str = "Ready to forge flashcards"
        self.logs: list[tuple[str, str, str]] = []

        # Preload cached cards so Inspector is immediately populated
        self._load_initial_cache()
        self._load_template_buffers()
        self._attach_logger()

        # Configure window & page
        self._configure_page()
        self._build_shell()

        # Kick off silent background AnkiConnect ping
        self.page.run_task(self._check_anki_connection, silent=True)

    @property
    def p(self) -> Palette:
        return DARK_PALETTE if self.dark_mode else LIGHT_PALETTE

    def _configure_page(self) -> None:
        self.page.title = "Flashcard Forge Studio"
        self.page.window.width = 1320
        self.page.window.height = 860
        self.page.window.min_width = 1040
        self.page.window.min_height = 700
        self.page.padding = 0
        self.page.spacing = 0
        self._apply_theme()

    def _apply_theme(self) -> None:
        p = self.p
        self.page.theme_mode = ft.ThemeMode.DARK if p.dark else ft.ThemeMode.LIGHT
        self.page.bgcolor = p.canvas
        self.page.theme = ft.Theme(
            color_scheme_seed=p.accent,
            visual_density=ft.VisualDensity.STANDARD,
        )

    def _attach_logger(self) -> None:
        root_logger = logging.getLogger("german_cards")
        root_logger.setLevel(logging.INFO)
        for h in list(root_logger.handlers):
            if isinstance(h, _GuiLogHandler):
                root_logger.removeHandler(h)
        root_logger.addHandler(_GuiLogHandler(self._append_log_threadsafe))

    def _load_initial_cache(self) -> None:
        if self.settings.cache.enabled and self.settings.cache.file.exists():
            try:
                cache = JsonlCache(self.settings.cache.file)
                self.cards = cache.all_cards()
                self.card_source_words = [c.key(self.settings.style.key_field) for c in self.cards]
            except Exception as exc:
                self._append_log("WARN", f"Cache preload skipped: {exc}")

    def _template_paths(self) -> dict[str, tuple[str, Path]]:
        return {
            key: (f"{key.replace('_file', '').replace('_', ' ').title()} ({path.name})", path)
            for key, path in self.settings.active_template_files().items()
        }

    def _load_template_buffers(self) -> None:
        for key, (_, path) in self._template_paths().items():
            self.template_buffers[key] = (
                path.read_text(encoding="utf-8") if path.exists() else ""
            )

    def _append_log(self, level: str, message: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.logs.append((ts, level, message))
        if len(self.logs) > 250:
            self.logs = self.logs[-250:]

    def _append_log_threadsafe(self, ts: str, level: str, message: str) -> None:
        self.logs.append((ts, level, message))
        if len(self.logs) > 250:
            self.logs = self.logs[-250:]

    def _toast(self, message: str, *, kind: str = "info") -> None:
        p = self.p
        bg = {
            "success": p.success,
            "error": p.danger,
            "warning": p.warning,
            "info": p.accent,
        }.get(kind, p.accent)
        self.page.show_dialog(
            ft.SnackBar(
                content=ft.Text(
                    message,
                    color=ft.Colors.WHITE,
                    weight=ft.FontWeight.W_600,
                ),
                bgcolor=bg,
                duration=3200,
            )
        )

    # ------------------------------------------------------------------
    # Shell & Navigation
    # ------------------------------------------------------------------
    def _build_shell(self) -> None:
        self.page.controls.clear()
        self.main_slot = ft.Container(expand=True, padding=ft.Padding.all(24))
        self.sidebar_container = self._build_sidebar()
        self.main_slot.content = self._build_active_view()

        self.page.add(
            ft.Row(
                expand=True,
                spacing=0,
                controls=[
                    self.sidebar_container,
                    self.main_slot,
                ],
            )
        )
        self.page.update()

    def _rebuild_all(self) -> None:
        self._apply_theme()
        self._build_shell()

    def _refresh_view(self) -> None:
        self.sidebar_container.content = self._build_sidebar_content()
        self.sidebar_container.bgcolor = self.p.sidebar
        self.sidebar_container.border = ft.Border.only(
            right=ft.BorderSide(1, self.p.border)
        )
        self.main_slot.content = self._build_active_view()
        self.page.update()

    def _build_sidebar(self) -> ft.Container:
        p = self.p
        return ft.Container(
            width=244,
            bgcolor=p.sidebar,
            border=ft.Border.only(right=ft.BorderSide(1, p.border)),
            padding=ft.Padding.symmetric(horizontal=14, vertical=20),
            content=self._build_sidebar_content(),
        )

    def _build_sidebar_content(self) -> ft.Column:
        p = self.p
        nav_items = [
            (0, "Studio", ft.Icons.AUTO_AWESOME_ROUNDED, None),
            (1, "Card Inspector", ft.Icons.STYLE_ROUNDED, str(len(self.cards)) if self.cards else None),
            (2, "Anki Deck", ft.Icons.CLOUD_SYNC_ROUNDED, str(len(self.deck_notes)) if self.deck_notes else None),
            (3, "Templates", ft.Icons.CODE_ROUNDED, None),
            (4, "Settings", ft.Icons.TUNE_ROUNDED, None),
        ]

        nav_controls: list[ft.Control] = []
        for idx, label, icon, badge_text in nav_items:
            selected = self.active_nav == idx
            row_items: list[ft.Control] = [
                ft.Icon(
                    icon,
                    size=20,
                    color=ft.Colors.WHITE if selected else p.text_muted,
                ),
                ft.Text(
                    label,
                    size=14,
                    weight=ft.FontWeight.W_600 if selected else ft.FontWeight.W_500,
                    color=ft.Colors.WHITE if selected else p.text,
                    expand=True,
                ),
            ]
            if badge_text is not None:
                row_items.append(
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                        border_radius=ft.BorderRadius.all(999),
                        bgcolor="#33FFFFFF" if selected else p.surface_alt,
                        content=ft.Text(
                            badge_text,
                            size=11,
                            weight=ft.FontWeight.W_700,
                            color=ft.Colors.WHITE if selected else p.text_muted,
                        ),
                    )
                )

            nav_controls.append(
                ft.Container(
                    border_radius=ft.BorderRadius.all(12),
                    padding=ft.Padding.symmetric(horizontal=14, vertical=11),
                    gradient=accent_gradient(p) if selected else None,
                    bgcolor=None if selected else ft.Colors.TRANSPARENT,
                    ink=True,
                    on_click=lambda e, i=idx: self._select_nav(i),
                    content=ft.Row(
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=row_items,
                    ),
                )
            )

        # Brand Header
        brand = ft.Row(
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    width=38,
                    height=38,
                    border_radius=ft.BorderRadius.all(12),
                    gradient=accent_gradient(p),
                    alignment=ft.Alignment.CENTER,
                    shadow=ft.BoxShadow(
                        blur_radius=16,
                        color="#556366F1",
                        offset=ft.Offset(0, 4),
                    ),
                    content=ft.Icon(
                        ft.Icons.BOLT_ROUNDED,
                        size=22,
                        color=ft.Colors.WHITE,
                    ),
                ),
                ft.Column(
                    spacing=1,
                    controls=[
                        ft.Text(
                            "Card Forge",
                            size=16,
                            weight=ft.FontWeight.W_800,
                            color=p.text,
                        ),
                        ft.Text(
                            f"Profile: {self.settings.profile.capitalize()}",
                            size=11,
                            color=p.text_subtle,
                        ),
                    ],
                ),
            ],
        )

        # AnkiConnect live status pill
        status_dot_color = p.success if self.anki_connected else p.danger
        status_label = (
            f"AnkiConnect v{self.anki_version}"
            if self.anki_connected
            else "Anki Offline"
        )
        status_card = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=ft.BorderRadius.all(12),
            bgcolor=p.surface_alt,
            border=ft.Border.all(1, p.border),
            on_click=lambda e: self.page.run_task(self._check_anki_connection, silent=False),
            ink=True,
            tooltip="Click to test AnkiConnect",
            content=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Container(
                        width=9,
                        height=9,
                        border_radius=ft.BorderRadius.all(999),
                        bgcolor=status_dot_color,
                    ),
                    ft.Column(
                        spacing=1,
                        expand=True,
                        controls=[
                            ft.Text(
                                status_label,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=p.text,
                                no_wrap=True,
                            ),
                            ft.Text(
                                self.settings.anki.deck,
                                size=11,
                                color=p.text_subtle,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                max_lines=1,
                            ),
                        ],
                    ),
                    ft.Icon(ft.Icons.REFRESH_ROUNDED, size=15, color=p.text_subtle),
                ],
            ),
        )

        # Theme switcher button
        theme_btn = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=ft.BorderRadius.all(12),
            bgcolor=p.surface_alt,
            border=ft.Border.all(1, p.border),
            ink=True,
            on_click=self._toggle_theme,
            content=ft.Row(
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Icon(
                        ft.Icons.LIGHT_MODE_ROUNDED if self.dark_mode else ft.Icons.DARK_MODE_ROUNDED,
                        size=18,
                        color=p.warning if self.dark_mode else p.accent,
                    ),
                    ft.Text(
                        "Porcelain Light" if self.dark_mode else "Obsidian Dark",
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=p.text,
                    ),
                ],
            ),
        )

        profile_pills: list[ft.Control] = []
        for pname in sorted(self.settings.profiles.keys()):
            is_active = self.settings.profile == pname
            profile_pills.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=7),
                    border_radius=ft.BorderRadius.all(10),
                    gradient=accent_gradient(p) if is_active else None,
                    bgcolor=None if is_active else p.surface_alt,
                    border=None if is_active else ft.Border.all(1, p.border),
                    alignment=ft.Alignment.CENTER,
                    ink=True,
                    on_click=lambda e, n=pname: self._switch_profile(n),
                    content=ft.Text(
                        pname.capitalize(),
                        size=12,
                        weight=ft.FontWeight.W_700 if is_active else ft.FontWeight.W_500,
                        color=ft.Colors.WHITE if is_active else p.text_muted,
                    ),
                )
            )

        return ft.Column(
            expand=True,
            spacing=14,
            controls=[
                ft.Container(padding=ft.Padding.only(left=4, bottom=4), content=brand),
                ft.Row(spacing=6, controls=profile_pills),
                ft.Column(spacing=6, controls=nav_controls),
                ft.Container(expand=True),
                status_card,
                theme_btn,
            ],
        )

    def _select_nav(self, idx: int) -> None:
        self.active_nav = idx
        self._refresh_view()

    def _toggle_theme(self, e: ft.ControlEvent) -> None:
        self.dark_mode = not self.dark_mode
        self._rebuild_all()

    def _build_active_view(self) -> ft.Control:
        if self.active_nav == 0:
            return self._build_studio_view()
        if self.active_nav == 1:
            return self._build_cards_view()
        if self.active_nav == 2:
            return self._build_anki_view()
        if self.active_nav == 3:
            return self._build_templates_view()
        return self._build_settings_view()

    # ------------------------------------------------------------------
    # VIEW 0: STUDIO (Workspace)
    # ------------------------------------------------------------------
    def _build_studio_view(self) -> ft.Control:
        p = self.p
        parsed_words = _parse_words_text(self.words_raw)
        cache_count = self._current_cache_count()

        # Hero Banner
        hero = glass_card(
            p,
            padding=ft.Padding.symmetric(horizontal=24, vertical=18),
            radius=18,
            gradient=hero_gradient(p),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Column(
                        spacing=4,
                        controls=[
                            ft.Row(
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text(
                                        "Flashcard Forge Studio",
                                        size=24,
                                        weight=ft.FontWeight.W_800,
                                        color=p.text,
                                    ),
                                    pill_badge(
                                        self.settings.method.engine.upper(),
                                        fg=p.accent,
                                        bg=p.accent_soft,
                                        icon=ft.Icons.BOLT_ROUNDED,
                                    ),
                                ],
                            ),
                            ft.Text(
                                f"Model: {self.settings.llm.model}  •  Target Deck: {self.settings.anki.deck}",
                                size=13,
                                color=p.text_muted,
                            ),
                        ],
                    ),
                    ft.Row(
                        spacing=10,
                        controls=[
                            ft.OutlinedButton(
                                content="Export .apkg",
                                icon=ft.Icons.DOWNLOAD_ROUNDED,
                                disabled=self.is_running or not self.cards,
                                on_click=self._handle_export_apkg,
                            ),
                            ft.Button(
                                content="Generate Preview",
                                icon=ft.Icons.PLAY_ARROW_ROUNDED,
                                disabled=self.is_running,
                                on_click=lambda e: self.page.run_task(self._run_pipeline, sync_anki=False),
                                style=ft.ButtonStyle(
                                    bgcolor=p.surface_alt,
                                    color=p.text,
                                    shape=ft.RoundedRectangleBorder(radius=12),
                                    padding=ft.Padding.symmetric(horizontal=18, vertical=14),
                                ),
                            ),
                            ft.FilledButton(
                                content="Sync to Anki",
                                icon=ft.Icons.SYNC_ROUNDED,
                                disabled=self.is_running,
                                on_click=lambda e: self.page.run_task(self._run_pipeline, sync_anki=True),
                                style=ft.ButtonStyle(
                                    bgcolor=p.accent,
                                    color=ft.Colors.WHITE,
                                    shape=ft.RoundedRectangleBorder(radius=12),
                                    padding=ft.Padding.symmetric(horizontal=20, vertical=14),
                                ),
                            ),
                            *(
                                [
                                    ft.FilledButton(
                                        content="Cancel",
                                        icon=ft.Icons.STOP_ROUNDED,
                                        on_click=self._handle_cancel,
                                        style=ft.ButtonStyle(
                                            bgcolor=p.danger,
                                            color=ft.Colors.WHITE,
                                            shape=ft.RoundedRectangleBorder(radius=12),
                                            padding=ft.Padding.symmetric(horizontal=16, vertical=14),
                                        ),
                                    )
                                ]
                                if self.is_running
                                else []
                            ),
                        ],
                    ),
                ],
            ),
        )

        # Stats Row
        self.stat_words_val = ft.Text(
            str(len(parsed_words)), size=26, weight=ft.FontWeight.W_800, color=p.text
        )
        self.stat_cached_val = ft.Text(
            str(cache_count), size=26, weight=ft.FontWeight.W_800, color=p.text
        )
        self.stat_cards_val = ft.Text(
            str(len(self.cards)), size=26, weight=ft.FontWeight.W_800, color=p.text
        )
        self.stat_deck_val = ft.Text(
            str(len(self.deck_notes)) if self.anki_connected else "—",
            size=26,
            weight=ft.FontWeight.W_800,
            color=p.text,
        )

        stats_row = ft.Row(
            spacing=14,
            controls=[
                stat_tile(
                    p,
                    "Word List",
                    self.stat_words_val,
                    self.words_path.name,
                    ft.Icons.LIBRARY_BOOKS_ROUNDED,
                    p.info,
                    p.info_soft,
                ),
                stat_tile(
                    p,
                    "Local Cache",
                    self.stat_cached_val,
                    "Instant reuse",
                    ft.Icons.STORAGE_ROUNDED,
                    p.success,
                    p.success_soft,
                ),
                stat_tile(
                    p,
                    "Loaded Cards",
                    self.stat_cards_val,
                    "Ready to inspect",
                    ft.Icons.STYLE_ROUNDED,
                    p.accent,
                    p.accent_soft,
                ),
                stat_tile(
                    p,
                    "Anki Deck Notes",
                    self.stat_deck_val,
                    self.settings.anki.deck,
                    ft.Icons.CLOUD_SYNC_ROUNDED,
                    p.warning,
                    p.warning_soft,
                ),
            ],
        )

        # Left column: Word List Editor
        self.words_field = ft.TextField(
            value=self.words_raw,
            multiline=True,
            min_lines=12,
            max_lines=16,
            hint_text="Enter one item per line...\n# Lines starting with # are ignored",
            text_style=ft.TextStyle(font_family="monospace", size=14, color=p.text),
            bgcolor=p.surface_alt,
            filled=True,
            border=input_border(p),
            expand=True,
            on_change=self._on_words_changed,
        )

        words_card = glass_card(
            p,
            padding=18,
            radius=16,
            expand=5,
            content=ft.Column(
                spacing=12,
                expand=True,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Column(
                                spacing=2,
                                controls=[
                                    ft.Text(
                                        "Word List Editor",
                                        size=16,
                                        weight=ft.FontWeight.W_700,
                                        color=p.text,
                                    ),
                                    ft.Text(
                                        str(self.words_path),
                                        size=12,
                                        color=p.text_subtle,
                                    ),
                                ],
                            ),
                            ft.Row(
                                spacing=4,
                                controls=[
                                    ft.IconButton(
                                        icon=ft.Icons.UPLOAD_FILE_ROUNDED,
                                        tooltip="Open word list file",
                                        icon_color=p.text_muted,
                                        on_click=self._handle_open_words_file,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.CLEANING_SERVICES_ROUNDED,
                                        tooltip="Deduplicate & clean lines",
                                        icon_color=p.text_muted,
                                        on_click=self._handle_dedupe_words,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.SAVE_ROUNDED,
                                        tooltip="Save word list to disk",
                                        icon_color=p.accent,
                                        on_click=self._handle_save_words_file,
                                    ),
                                ],
                            ),
                        ],
                    ),
                    self.words_field,
                ],
            ),
        )

        # Right column: Pipeline Controls + Progress + Console
        mode_buttons: list[ft.Control] = []
        mode_labels = [
            (m, m.value.replace("-", " ").title())
            for m in DeckMode
        ]
        for mode_enum, label in mode_labels:
            active = self.settings.anki.deck_mode == mode_enum
            mode_buttons.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=9),
                    border_radius=ft.BorderRadius.all(10),
                    gradient=accent_gradient(p) if active else None,
                    bgcolor=None if active else p.surface_alt,
                    border=None if active else ft.Border.all(1, p.border),
                    alignment=ft.Alignment.CENTER,
                    ink=True,
                    on_click=lambda e, m=mode_enum: self._set_deck_mode(m),
                    content=ft.Text(
                        label,
                        size=12,
                        weight=ft.FontWeight.W_700 if active else ft.FontWeight.W_500,
                        color=ft.Colors.WHITE if active else p.text_muted,
                        no_wrap=True,
                    ),
                )
            )

        fetchers = list_fetchers()
        method_dd = ft.Dropdown(
            label="Fetch Engine",
            value=self.settings.method.engine,
            options=[
                ft.DropdownOption(key=spec.id, text=spec.label)
                for spec in fetchers
            ],
            border=input_border(p),
            bgcolor=p.surface_alt,
            filled=True,
            expand=True,
            on_select=self._on_engine_select,
        )

        workers_label = ft.Text(
            f"Workers: {self.settings.method.workers}",
            size=13,
            weight=ft.FontWeight.W_600,
            color=p.text,
        )

        def on_workers_change(e: ft.ControlEvent) -> None:
            val = int(round(e.control.value))
            self.settings.method.workers = max(1, val)
            workers_label.value = f"Workers: {self.settings.method.workers}"
            self.page.update()

        workers_slider = ft.Slider(
            min=1,
            max=12,
            divisions=11,
            value=min(12, self.settings.method.workers),
            active_color=p.accent,
            on_change=on_workers_change,
        )

        cache_switch = ft.Switch(
            label="Use Cache",
            value=self.settings.cache.enabled,
            active_color=p.accent,
            on_change=self._on_cache_toggle,
        )

        refresh_switch = ft.Switch(
            label="Force Refresh",
            value=self.force_refresh,
            active_color=p.warning,
            on_change=self._on_refresh_toggle,
        )

        dry_run_switch = ft.Switch(
            label="Dry Run",
            value=self.settings.anki.dry_run,
            active_color=p.info,
            on_change=self._on_dry_run_toggle,
        )

        self.progress_bar = ft.ProgressBar(
            value=self.progress_value if self.is_running or self.progress_value > 0 else 0,
            color=p.accent,
            bgcolor=p.surface_alt,
            height=8,
            border_radius=ft.BorderRadius.all(999),
        )
        self.progress_text = ft.Text(
            self.progress_label,
            size=12,
            color=p.text_muted,
            weight=ft.FontWeight.W_500,
        )
        self.progress_pct_text = ft.Text(
            f"{int(self.progress_value * 100)}%",
            size=12,
            weight=ft.FontWeight.W_700,
            color=p.accent,
        )

        # Terminal-style log output
        log_controls = self._build_log_lines()
        self.log_list = ft.ListView(
            controls=log_controls,
            spacing=3,
            auto_scroll=True,
            expand=True,
        )

        controls_card = glass_card(
            p,
            padding=18,
            radius=16,
            expand=6,
            content=ft.Column(
                spacing=12,
                expand=True,
                controls=[
                    ft.Text("Sync Mode", size=14, weight=ft.FontWeight.W_700, color=p.text),
                    ft.Row(spacing=8, controls=mode_buttons),
                    ft.Container(
                        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                        border_radius=ft.BorderRadius.all(10),
                        bgcolor=p.accent_soft,
                        content=ft.Row(
                            spacing=8,
                            controls=[
                                ft.Icon(ft.Icons.INFO_OUTLINE_ROUNDED, size=16, color=p.accent),
                                ft.Text(
                                    MODE_DESCRIPTIONS[self.settings.anki.deck_mode],
                                    size=12,
                                    color=p.text,
                                    expand=True,
                                ),
                            ],
                        ),
                    ),
                    *(
                        [
                            ft.Row(
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Dropdown(
                                        label="Source Deck (old, untouched)",
                                        value=self.settings.anki.source_deck or None,
                                        options=[
                                            ft.DropdownOption(key=d, text=d)
                                            for d in dict.fromkeys(
                                                ([self.settings.anki.source_deck] if self.settings.anki.source_deck else [])
                                                + self.available_decks
                                            )
                                        ],
                                        border=input_border(p),
                                        bgcolor=p.surface_alt,
                                        filled=True,
                                        expand=True,
                                        on_select=self._on_source_deck_select,
                                    ),
                                    ft.Icon(ft.Icons.ARROW_FORWARD_ROUNDED, size=18, color=p.accent),
                                    ft.TextField(
                                        label="Target Deck (new)",
                                        value=self.settings.anki.deck,
                                        border=input_border(p),
                                        bgcolor=p.surface_alt,
                                        filled=True,
                                        expand=True,
                                        on_change=self._on_target_deck_inline_change,
                                    ),
                                ],
                            )
                        ]
                        if self.settings.anki.deck_mode == DeckMode.MIGRATE
                        else []
                    ),
                    ft.Row(
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[method_dd],
                    ),
                    ft.Row(
                        spacing=18,
                        wrap=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[cache_switch, refresh_switch, dry_run_switch],
                    ),
                    ft.Row(
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.TextField(
                                label="LLM Smart Filter (optional — regenerates only matching words)",
                                value=self.llm_filter_query,
                                hint_text="e.g. words that require a preposition",
                                prefix_icon=ft.Icons.FILTER_ALT_ROUNDED,
                                border=input_border(p),
                                bgcolor=p.surface_alt,
                                filled=True,
                                expand=True,
                                on_change=self._on_llm_filter_change,
                            ),
                            ft.OutlinedButton(
                                content="Filter Only",
                                icon=ft.Icons.FILTER_LIST_ROUNDED,
                                disabled=self.is_running,
                                tooltip="Run LLM filter only and load matched words into the editor (no card regeneration)",
                                on_click=lambda e: self.page.run_task(self._run_filter_only),
                            ),
                        ],
                    ),
                    ft.Row(
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            workers_label,
                            ft.Container(content=workers_slider, expand=True),
                        ],
                    ),
                    ft.Column(
                        spacing=6,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    self.progress_text,
                                    self.progress_pct_text,
                                ],
                            ),
                            self.progress_bar,
                        ],
                    ),
                    ft.Container(
                        expand=True,
                        padding=ft.Padding.all(12),
                        border_radius=ft.BorderRadius.all(12),
                        bgcolor=p.terminal_bg,
                        border=ft.Border.all(1, p.border),
                        content=ft.Column(
                            spacing=6,
                            expand=True,
                            controls=[
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    controls=[
                                        ft.Row(
                                            spacing=6,
                                            controls=[
                                                ft.Icon(
                                                    ft.Icons.TERMINAL_ROUNDED,
                                                    size=14,
                                                    color=p.info,
                                                ),
                                                ft.Text(
                                                    "LIVE ACTIVITY LOG",
                                                    size=11,
                                                    weight=ft.FontWeight.W_700,
                                                    color=p.text_subtle,
                                                ),
                                            ],
                                        ),
                                        ft.TextButton(
                                            content="Clear",
                                            on_click=self._clear_logs,
                                            style=ft.ButtonStyle(
                                                padding=ft.Padding.symmetric(horizontal=8, vertical=2)
                                            ),
                                        ),
                                    ],
                                ),
                                self.log_list,
                            ],
                        ),
                    ),
                ],
            ),
        )

        return ft.Column(
            expand=True,
            spacing=16,
            controls=[
                hero,
                stats_row,
                ft.Row(expand=True, spacing=16, controls=[words_card, controls_card]),
            ],
        )

    def _build_log_lines(self) -> list[ft.Control]:
        p = self.p
        if not self.logs:
            return [
                ft.Text(
                    "Waiting for action — click 'Generate Preview' or 'Sync to Anki'.",
                    font_family="monospace",
                    size=12,
                    color=p.text_subtle,
                )
            ]
        rows: list[ft.Control] = []
        for ts, level, msg in self.logs[-80:]:
            lvl_color = {
                "ERROR": p.danger,
                "WARNING": p.warning,
                "WARN": p.warning,
                "SUCCESS": p.success,
            }.get(level, p.info)
            rows.append(
                ft.Text(
                    font_family="monospace",
                    size=12,
                    spans=[
                        ft.TextSpan(f"[{ts}] ", style=ft.TextStyle(color=p.text_subtle)),
                        ft.TextSpan(
                            f"{level:<7} ",
                            style=ft.TextStyle(color=lvl_color, weight=ft.FontWeight.W_700),
                        ),
                        ft.TextSpan(msg, style=ft.TextStyle(color=p.terminal_text)),
                    ],
                )
            )
        return rows

    # ------------------------------------------------------------------
    # VIEW 1: CARD INSPECTOR
    # ------------------------------------------------------------------
    def _available_category_filters(self) -> list[str]:
        tag_field = self.settings.style.tag_field
        cats: list[str] = ["all"]
        seen: set[str] = {"all"}
        for card in self.cards:
            val = card.tag_value(tag_field)
            if val and val not in seen:
                seen.add(val)
                cats.append(val)
        return cats

    def _filtered_cards(self) -> list[tuple[int, CardData]]:
        q = self.card_search_query.strip().lower()
        tag_field = self.settings.style.tag_field
        out: list[tuple[int, CardData]] = []
        for idx, card in enumerate(self.cards):
            tag_val = card.tag_value(tag_field) or ""
            if self.card_pos_filter != "all" and tag_val != self.card_pos_filter:
                continue
            if q and q not in card.searchable_text():
                continue
            out.append((idx, card))
        return out

    def _build_cards_view(self) -> ft.Control:
        p = self.p
        filtered = self._filtered_cards()

        # Filter chips
        chips: list[ft.Control] = []
        for pos in self._available_category_filters():
            active = self.card_pos_filter == pos
            chips.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                    border_radius=ft.BorderRadius.all(999),
                    gradient=accent_gradient(p) if active else None,
                    bgcolor=None if active else p.surface_alt,
                    border=None if active else ft.Border.all(1, p.border),
                    ink=True,
                    on_click=lambda e, v=pos: self._set_pos_filter(v),
                    content=ft.Text(
                        pos.capitalize(),
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.WHITE if active else p.text_muted,
                    ),
                )
            )

        # Left master list
        list_items: list[ft.Control] = []
        key_field = self.settings.style.key_field
        tag_field = self.settings.style.tag_field
        exclude_summary = {key_field} | ({tag_field} if tag_field else set())
        for orig_idx, card in filtered:
            selected = orig_idx == self.selected_card_idx
            tag_val = card.tag_value(tag_field)
            fg, bg = pos_colors((tag_val or "").lower(), p)
            title = card.key(key_field) or "(untitled)"
            subtitle = card.summary_text(exclude=exclude_summary)
            row_controls: list[ft.Control] = [
                ft.Column(
                    spacing=2,
                    expand=True,
                    controls=[
                        ft.Text(
                            title,
                            size=15,
                            weight=ft.FontWeight.W_700,
                            color=p.text,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                        ft.Text(
                            subtitle,
                            size=12,
                            color=p.text_muted,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS,
                        ),
                    ],
                )
            ]
            if tag_val:
                row_controls.append(pill_badge(tag_val[:6].upper(), fg=fg, bg=bg, size=10))
            list_items.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                    border_radius=ft.BorderRadius.all(12),
                    bgcolor=p.accent_soft if selected else p.surface_alt,
                    border=ft.Border.all(
                        1.5 if selected else 1,
                        p.accent if selected else p.border,
                    ),
                    ink=True,
                    on_click=lambda e, i=orig_idx: self._select_card(i),
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=row_controls,
                    ),
                )
            )

        left_pane = glass_card(
            p,
            padding=16,
            radius=16,
            width=360,
            content=ft.Column(
                spacing=10,
                expand=True,
                controls=[
                    ft.TextField(
                        value=self.card_search_query,
                        hint_text="Search any card field...",
                        prefix_icon=ft.Icons.SEARCH_ROUNDED,
                        bgcolor=p.surface_alt,
                        filled=True,
                        border=input_border(p),
                        on_change=self._on_card_search,
                    ),
                    ft.Row(wrap=True, spacing=6, run_spacing=6, controls=chips),
                    ft.Text(
                        f"Showing {len(filtered)} of {len(self.cards)} cards",
                        size=12,
                        color=p.text_subtle,
                    ),
                    ft.ListView(
                        expand=True,
                        spacing=8,
                        controls=list_items
                        if list_items
                        else [
                            ft.Container(
                                padding=ft.Padding.all(24),
                                alignment=ft.Alignment.CENTER,
                                content=ft.Text(
                                    "No cards yet. Run Generate in Studio!",
                                    color=p.text_subtle,
                                    size=13,
                                ),
                            )
                        ],
                    ),
                ],
            ),
        )

        # Right preview pane
        selected_card: CardData | None = None
        if 0 <= self.selected_card_idx < len(self.cards):
            selected_card = self.cards[self.selected_card_idx]
        elif filtered:
            self.selected_card_idx = filtered[0][0]
            selected_card = filtered[0][1]

        if selected_card is None:
            right_pane = glass_card(
                p,
                padding=32,
                radius=16,
                expand=True,
                content=ft.Column(
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=12,
                    controls=[
                        ft.Icon(ft.Icons.STYLE_ROUNDED, size=56, color=p.text_subtle),
                        ft.Text(
                            "No Card Selected",
                            size=20,
                            weight=ft.FontWeight.W_700,
                            color=p.text,
                        ),
                        ft.Text(
                            "Generate flashcards in Studio or load cached cards to inspect them here.",
                            size=13,
                            color=p.text_muted,
                        ),
                    ],
                ),
            )
        else:
            if self.card_show_raw:
                renderer = TemplateRenderer(self.settings)
                card_face = build_raw_html_face(selected_card, renderer, p)
            elif self.card_show_back:
                card_face = build_back_face(selected_card, self.settings, p)
            else:
                card_face = build_front_face(selected_card, self.settings, p)

            toolbar = ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.FilledButton(
                                content="Show Front" if self.card_show_back else "Show Back",
                                icon=ft.Icons.FLIP_ROUNDED,
                                on_click=self._flip_card,
                                style=ft.ButtonStyle(
                                    bgcolor=p.accent,
                                    color=ft.Colors.WHITE,
                                    shape=ft.RoundedRectangleBorder(radius=10),
                                ),
                            ),
                            ft.OutlinedButton(
                                content="Visual" if self.card_show_raw else "Raw HTML",
                                icon=ft.Icons.CODE_ROUNDED,
                                on_click=self._toggle_raw_html,
                            ),
                        ],
                    ),
                    ft.OutlinedButton(
                        content="Regenerate Card",
                        icon=ft.Icons.REFRESH_ROUNDED,
                        disabled=self.is_running,
                        on_click=lambda e, idx=self.selected_card_idx: self.page.run_task(
                            self._regenerate_single_card, idx
                        ),
                    ),
                ],
            )

            right_pane = ft.Column(
                expand=True,
                spacing=14,
                controls=[
                    toolbar,
                    ft.Container(
                        expand=True,
                        content=ft.AnimatedSwitcher(
                            content=card_face,
                            transition=ft.AnimatedSwitcherTransition.SCALE,
                            duration=220,
                            reverse_duration=160,
                        ),
                    ),
                ],
            )

        return ft.Column(
            expand=True,
            spacing=16,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text(
                                    "Card Inspector",
                                    size=22,
                                    weight=ft.FontWeight.W_800,
                                    color=p.text,
                                ),
                                ft.Text(
                                    "Schema-driven interactive preview and rendered Anki HTML",
                                    size=13,
                                    color=p.text_muted,
                                ),
                            ],
                        ),
                        ft.OutlinedButton(
                            content="Export .apkg",
                            icon=ft.Icons.DOWNLOAD_ROUNDED,
                            disabled=not self.cards,
                            on_click=self._handle_export_apkg,
                        ),
                    ],
                ),
                ft.Row(expand=True, spacing=16, controls=[left_pane, right_pane]),
            ],
        )

    # ------------------------------------------------------------------
    # VIEW 2: ANKI DECK EXPLORER
    # ------------------------------------------------------------------
    def _build_anki_view(self) -> ft.Control:
        p = self.p
        deck_options = [
            ft.DropdownOption(key=d, text=d)
            for d in dict.fromkeys([self.settings.anki.deck, *self.available_decks])
        ]

        q = self.anki_search_query.strip().lower()
        filtered_notes = [
            n
            for n in self.deck_notes
            if not q or q in n.word.lower() or q in " ".join(n.tags).lower()
        ]

        note_rows: list[ft.Control] = []
        for note in filtered_notes[:300]:
            prefix_sep = f"{self.settings.style.tag_prefix}::" if self.settings.style.tag_prefix else ""
            cat_tag = next((t for t in note.tags if prefix_sep and t.startswith(prefix_sep)), note.tags[0] if note.tags else "")
            pos_val = cat_tag[len(prefix_sep):] if (prefix_sep and cat_tag.startswith(prefix_sep)) else (cat_tag or "card")
            fg, bg = pos_colors(pos_val, p)
            note_rows.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=16, vertical=11),
                    border_radius=ft.BorderRadius.all(10),
                    bgcolor=p.surface_alt,
                    border=ft.Border.all(1, p.border),
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Row(
                                spacing=12,
                                expand=True,
                                controls=[
                                    ft.Text(
                                        f"#{note.note_id}",
                                        font_family="monospace",
                                        size=12,
                                        color=p.text_subtle,
                                        width=115,
                                    ),
                                    ft.Text(
                                        note.word or "(empty)",
                                        size=15,
                                        weight=ft.FontWeight.W_600,
                                        color=p.text,
                                        expand=True,
                                    ),
                                ],
                            ),
                            ft.Row(
                                spacing=10,
                                controls=[
                                    ft.Text(note.model_name, size=12, color=p.text_subtle),
                                    pill_badge(pos_val.upper(), fg=fg, bg=bg, size=10),
                                ],
                            ),
                        ],
                    ),
                )
            )

        return ft.Column(
            expand=True,
            spacing=16,
            controls=[
                glass_card(
                    p,
                    padding=20,
                    radius=16,
                    gradient=hero_gradient(p),
                    content=ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Column(
                                spacing=4,
                                controls=[
                                    ft.Row(
                                        spacing=10,
                                        controls=[
                                            ft.Text(
                                                "Anki Deck Explorer",
                                                size=22,
                                                weight=ft.FontWeight.W_800,
                                                color=p.text,
                                            ),
                                            pill_badge(
                                                "CONNECTED" if self.anki_connected else "OFFLINE",
                                                fg=p.success if self.anki_connected else p.danger,
                                                bg=p.success_soft if self.anki_connected else p.danger_soft,
                                                icon=ft.Icons.CHECK_CIRCLE_ROUNDED
                                                if self.anki_connected
                                                else ft.Icons.ERROR_OUTLINE_ROUNDED,
                                            ),
                                        ],
                                    ),
                                    ft.Text(
                                        f"AnkiConnect endpoint: {self.settings.anki.url}  •  {len(self.deck_notes)} notes fetched",
                                        size=13,
                                        color=p.text_muted,
                                    ),
                                ],
                            ),
                            ft.Row(
                                spacing=10,
                                controls=[
                                    ft.OutlinedButton(
                                        content="Refresh Deck",
                                        icon=ft.Icons.REFRESH_ROUNDED,
                                        on_click=lambda e: self.page.run_task(
                                            self._check_anki_connection, silent=False
                                        ),
                                    ),
                                    ft.OutlinedButton(
                                        content="Re-render (0 LLM)",
                                        icon=ft.Icons.BOLT_ROUNDED,
                                        disabled=self.is_running,
                                        on_click=lambda e: self.page.run_task(self._rerender_deck_action),
                                    ),
                                    ft.OutlinedButton(
                                        content="Import Words to Editor",
                                        icon=ft.Icons.UPLOAD_FILE_ROUNDED,
                                        disabled=not self.deck_notes,
                                        on_click=self._import_deck_words_to_editor,
                                    ),
                                    ft.OutlinedButton(
                                        content="Migrate to New Deck",
                                        icon=ft.Icons.DRIVE_FILE_MOVE_ROUNDED,
                                        disabled=self.is_running or not self.deck_notes,
                                        on_click=self._prepare_migrate_from_explorer,
                                    ),
                                    ft.FilledButton(
                                        content="Fix Entire Deck",
                                        icon=ft.Icons.AUTO_AWESOME_ROUNDED,
                                        disabled=self.is_running,
                                        on_click=lambda e: self.page.run_task(
                                            self._fix_entire_deck_action
                                        ),
                                        style=ft.ButtonStyle(
                                            bgcolor=p.accent,
                                            color=ft.Colors.WHITE,
                                            shape=ft.RoundedRectangleBorder(radius=12),
                                        ),
                                    ),
                                ],
                            ),
                        ],
                    ),
                ),
                ft.Row(
                    spacing=12,
                    controls=[
                        ft.Dropdown(
                            label="Target Anki Deck",
                            value=self.settings.anki.deck,
                            options=deck_options,
                            border=input_border(p),
                            bgcolor=p.surface,
                            filled=True,
                            width=320,
                            on_select=self._on_deck_select,
                        ),
                        ft.TextField(
                            value=self.anki_search_query,
                            hint_text="Filter notes by word or tag...",
                            prefix_icon=ft.Icons.SEARCH_ROUNDED,
                            border=input_border(p),
                            bgcolor=p.surface,
                            filled=True,
                            expand=True,
                            on_change=self._on_anki_search,
                        ),
                    ],
                ),
                glass_card(
                    p,
                    padding=16,
                    radius=16,
                    expand=True,
                    content=ft.ListView(
                        expand=True,
                        spacing=8,
                        controls=note_rows
                        if note_rows
                        else [
                            ft.Container(
                                padding=ft.Padding.all(36),
                                alignment=ft.Alignment.CENTER,
                                content=ft.Text(
                                    "No notes fetched yet. Make sure Anki is running with AnkiConnect installed and click Refresh Deck.",
                                    color=p.text_subtle,
                                    size=13,
                                ),
                            )
                        ],
                    ),
                ),
            ],
        )

    # ------------------------------------------------------------------
    # VIEW 3: TEMPLATES & PROMPTS EDITOR
    # ------------------------------------------------------------------
    def _build_templates_view(self) -> ft.Control:
        p = self.p
        tpl_map = self._template_paths()
        tabs: list[ft.Control] = []
        for key, (label, _) in tpl_map.items():
            active = self.active_template_key == key
            tabs.append(
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=14, vertical=9),
                    border_radius=ft.BorderRadius.all(10),
                    gradient=accent_gradient(p) if active else None,
                    bgcolor=None if active else p.surface_alt,
                    border=None if active else ft.Border.all(1, p.border),
                    ink=True,
                    on_click=lambda e, k=key: self._select_template_tab(k),
                    content=ft.Text(
                        label,
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.WHITE if active else p.text_muted,
                    ),
                )
            )

        current_label, current_path = tpl_map[self.active_template_key]
        self.template_editor = ft.TextField(
            value=self.template_buffers.get(self.active_template_key, ""),
            multiline=True,
            min_lines=22,
            max_lines=28,
            text_style=ft.TextStyle(font_family="monospace", size=13, color=p.terminal_text),
            bgcolor=p.terminal_bg,
            filled=True,
            border=input_border(p),
            expand=True,
            on_change=self._on_template_edit,
        )

        return ft.Column(
            expand=True,
            spacing=14,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text(
                                    "Prompts & Card Templates",
                                    size=22,
                                    weight=ft.FontWeight.W_800,
                                    color=p.text,
                                ),
                                ft.Text(
                                    f"Profile: {self.settings.profile.capitalize()}  •  {current_path}",
                                    size=13,
                                    color=p.text_muted,
                                ),
                            ],
                        ),
                        ft.Row(
                            spacing=10,
                            controls=[
                                ft.OutlinedButton(
                                    content="Reload from Disk",
                                    icon=ft.Icons.REFRESH_ROUNDED,
                                    on_click=self._reload_active_template,
                                ),
                                ft.FilledButton(
                                    content=f"Save {current_label}",
                                    icon=ft.Icons.SAVE_ROUNDED,
                                    on_click=self._save_active_template,
                                    style=ft.ButtonStyle(
                                        bgcolor=p.accent,
                                        color=ft.Colors.WHITE,
                                        shape=ft.RoundedRectangleBorder(radius=10),
                                    ),
                                ),
                            ],
                        ),
                    ],
                ),
                ft.Row(spacing=8, wrap=True, controls=tabs),
                glass_card(
                    p,
                    padding=14,
                    radius=16,
                    expand=True,
                    content=self.template_editor,
                ),
            ],
        )

    # ------------------------------------------------------------------
    # VIEW 4: SETTINGS (100% Config-Driven Introspection)
    # ------------------------------------------------------------------
    def _build_model_section_card(
        self,
        title: str,
        model: BaseModel,
        *,
        skip_fields: set[str] | None = None,
        extra_footer: list[ft.Control] | None = None,
    ) -> ft.Container:
        p = self.p
        skip = skip_fields or set()
        controls: list[ft.Control] = [
            ft.Text(title, size=16, weight=ft.FontWeight.W_700, color=p.text)
        ]

        fetcher_ids = [spec.id for spec in list_fetchers()]

        for field_name, field_info in type(model).model_fields.items():
            if field_name in skip:
                continue
            val = getattr(model, field_name)
            # Skip complex nested dicts (like pos_overrides) in flat form
            if isinstance(val, (dict, list)):
                continue

            label = field_name.replace("_", " ").title()

            if isinstance(val, bool):
                ctrl: ft.Control = ft.Switch(
                    label=label,
                    value=val,
                    active_color=p.accent,
                )
                self._settings_bindings.append((model, field_name, ctrl, bool))
            elif isinstance(val, Enum):
                enum_cls = type(val)
                ctrl = ft.Dropdown(
                    label=label,
                    value=val.value,
                    options=[
                        ft.DropdownOption(key=m.value, text=m.value)
                        for m in enum_cls
                    ],
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, enum_cls))
            elif field_name == "engine":
                ctrl = ft.Dropdown(
                    label=label,
                    value=str(val),
                    options=[
                        ft.DropdownOption(key=spec.id, text=f"{spec.label} ({spec.id})")
                        for spec in list_fetchers()
                    ]
                    if str(val) in fetcher_ids
                    else [ft.DropdownOption(key=str(val), text=str(val))],
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, str))
            elif isinstance(val, SecretStr):
                ctrl = ft.TextField(
                    label=label,
                    value=val.get_secret_value(),
                    password=True,
                    can_reveal_password=True,
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, SecretStr))
            elif isinstance(val, Path):
                ctrl = ft.TextField(
                    label=label,
                    value=str(val),
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, Path))
            elif isinstance(val, int):
                ctrl = ft.TextField(
                    label=label,
                    value=str(val),
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, int))
            elif isinstance(val, float):
                ctrl = ft.TextField(
                    label=label,
                    value=str(val),
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                self._settings_bindings.append((model, field_name, ctrl, float))
            else:
                ctrl = ft.TextField(
                    label=label,
                    value="" if val is None else str(val),
                    border=input_border(p),
                    bgcolor=p.surface_alt,
                    filled=True,
                )
                target_type: type = type(val) if val is not None else str
                self._settings_bindings.append((model, field_name, ctrl, target_type))

            controls.append(ctrl)

        if extra_footer:
            controls.extend(extra_footer)

        return glass_card(
            p,
            padding=20,
            radius=16,
            content=ft.Column(spacing=12, controls=controls),
        )

    def _build_settings_view(self) -> ft.Control:
        p = self.p
        s = self.settings
        self._settings_bindings = []

        self.set_llm_token = ft.TextField(
            label="API Key (session)",
            value=s.llm_api_token.get_secret_value(),
            password=True,
            can_reveal_password=True,
            border=input_border(p),
            filled=True,
            bgcolor=p.surface_alt,
        )

        section_cards: list[ft.Control] = [
            self._build_model_section_card(
                f"Active Profile: {s.profile.capitalize()}",
                s.profiles[s.profile],
            ),
            self._build_model_section_card(
                "LLM Provider",
                s.llm,
                extra_footer=[self.set_llm_token],
            ),
            self._build_model_section_card(
                "AnkiConnect",
                s.anki,
                skip_fields={"deck", "source_deck", "note_type"},
            ),
            self._build_model_section_card(
                "Execution & Cache",
                s.method,
                extra_footer=[
                    ft.Row(
                        spacing=12,
                        controls=[
                            ft.OutlinedButton(
                                content=f"Clear Active Cache ({self._current_cache_count()})",
                                icon=ft.Icons.DELETE_OUTLINE_ROUNDED,
                                on_click=self._handle_clear_cache,
                            )
                        ],
                    )
                ],
            ),
            self._build_model_section_card("DWDS Scraper", s.dwds),
            self._build_model_section_card("Cambridge Scraper", s.cambridge),
        ]

        return ft.Column(
            expand=True,
            spacing=16,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Column(
                            spacing=2,
                            controls=[
                                ft.Text("Settings", size=22, weight=ft.FontWeight.W_800, color=p.text),
                                ft.Text(
                                    "Auto-generated from cards.toml & active profile configuration",
                                    size=13,
                                    color=p.text_muted,
                                ),
                            ],
                        ),
                        ft.FilledButton(
                            content="Save to cards.toml",
                            icon=ft.Icons.SAVE_ROUNDED,
                            on_click=self._handle_save_settings,
                            style=ft.ButtonStyle(
                                bgcolor=p.accent,
                                color=ft.Colors.WHITE,
                                shape=ft.RoundedRectangleBorder(radius=12),
                                padding=ft.Padding.symmetric(horizontal=20, vertical=14),
                            ),
                        ),
                    ],
                ),
                ft.ListView(
                    expand=True,
                    spacing=16,
                    controls=section_cards,
                ),
            ],
        )

    # ------------------------------------------------------------------
    # Event Handlers & Async Actions
    # ------------------------------------------------------------------
    def _current_cache_count(self) -> int:
        if not self.settings.cache.file.exists():
            return 0
        try:
            return len(JsonlCache(self.settings.cache.file))
        except Exception:
            return 0

    def _on_words_changed(self, e: ft.ControlEvent) -> None:
        self.words_raw = e.control.value or ""
        self.stat_words_val.value = str(len(_parse_words_text(self.words_raw)))
        self.page.update()

    def _switch_profile(self, name: str) -> None:
        if self.is_running or name == self.settings.profile:
            return
        self.settings.sync_active_profile_from_current()
        self.settings.apply_profile(name)
        self.words_path = self.settings.words.file or Path("words.txt")
        self.words_raw = (
            self.words_path.read_text(encoding="utf-8")
            if self.words_path.exists()
            else ""
        )
        self.cards = []
        self.card_source_words = []
        self.selected_card_idx = 0
        self.card_pos_filter = "all"
        self._load_initial_cache()
        self._load_template_buffers()
        self.active_template_key = next(iter(self._template_paths().keys()), "schema_file")
        self._append_log("INFO", f"Switched profile to '{name}' (deck: {self.settings.anki.deck}, engine: {self.settings.method.engine})")
        self._refresh_view()
        self.page.run_task(self._check_anki_connection, silent=True)

    def _set_deck_mode(self, mode: DeckMode) -> None:
        self.settings.anki.deck_mode = mode
        self._refresh_view()

    def _on_source_deck_select(self, e: ft.ControlEvent) -> None:
        if e.control.value:
            self.settings.anki.source_deck = e.control.value

    def _on_target_deck_inline_change(self, e: ft.ControlEvent) -> None:
        val = (e.control.value or "").strip()
        if val:
            self.settings.anki.deck = val

    def _prepare_migrate_from_explorer(self, e: ft.ControlEvent) -> None:
        old_deck = self.settings.anki.deck
        self.settings.anki.source_deck = old_deck
        if not old_deck.endswith(" (Fixed)"):
            self.settings.anki.deck = f"{old_deck} (Fixed)"
        self.settings.anki.deck_mode = DeckMode.MIGRATE
        self.active_nav = 0
        self._refresh_view()
        self._toast(f"Ready to migrate '{old_deck}' -> '{self.settings.anki.deck}'", kind="info")

    def _on_engine_select(self, e: ft.ControlEvent) -> None:
        if e.control.value:
            self.settings.method.engine = str(e.control.value)
            self._refresh_view()

    def _on_dry_run_toggle(self, e: ft.ControlEvent) -> None:
        self.settings.anki.dry_run = bool(e.control.value)

    def _on_cache_toggle(self, e: ft.ControlEvent) -> None:
        self.settings.cache.enabled = bool(e.control.value)

    def _on_refresh_toggle(self, e: ft.ControlEvent) -> None:
        self.force_refresh = bool(e.control.value)

    def _on_llm_filter_change(self, e: ft.ControlEvent) -> None:
        self.llm_filter_query = e.control.value or ""

    def _clear_logs(self, e: ft.ControlEvent) -> None:
        self.logs.clear()
        self._refresh_view()

    def _handle_dedupe_words(self, e: ft.ControlEvent) -> None:
        cleaned = _parse_words_text(self.words_raw)
        self.words_raw = "\n".join(cleaned)
        self._refresh_view()
        self._toast(f"Cleaned word list: {len(cleaned)} unique entries", kind="info")

    async def _handle_open_words_file(self, e: ft.ControlEvent) -> None:
        files = await ft.FilePicker().pick_files(
            dialog_title="Open Word List",
            allow_multiple=False,
            allowed_extensions=["txt", "md", "csv"],
        )
        if not files:
            return
        picked = files[0]
        if picked.path:
            self.words_path = Path(picked.path)
            self.settings.words.file = self.words_path
            self.words_raw = self.words_path.read_text(encoding="utf-8")
            self._refresh_view()
            self._toast(f"Loaded {self.words_path.name}", kind="success")

    def _handle_save_words_file(self, e: ft.ControlEvent) -> None:
        self.words_path.parent.mkdir(parents=True, exist_ok=True)
        self.words_path.write_text(self.words_raw, encoding="utf-8")
        self._toast(f"Saved word list to {self.words_path}", kind="success")

    async def _handle_export_apkg(self, e: ft.ControlEvent) -> None:
        if not self.cards:
            self._toast("No cards loaded to export", kind="warning")
            return
        save_path = await ft.FilePicker().save_file(
            dialog_title="Export Anki Package (.apkg)",
            file_name=f"{self.settings.profile}_cards.apkg",
            allowed_extensions=["apkg"],
        )
        if not save_path:
            return
        try:
            renderer = TemplateRenderer(self.settings)
            out = await asyncio.to_thread(
                generate_apkg,
                self.cards,
                save_path,
                self.settings,
                renderer,
            )
            self._append_log("SUCCESS", f"Exported {len(self.cards)} cards to {out}")
            self._toast(f"Exported {len(self.cards)} cards to {Path(out).name}", kind="success")
        except Exception as exc:
            self._append_log("ERROR", f"Export failed: {exc}")
            self._toast(f"Export failed: {exc}", kind="error")

    def _handle_cancel(self, e: ft.ControlEvent) -> None:
        if self.cancel_event is not None:
            self.cancel_event.set()
            self._append_log("WARN", "Cancellation requested — finishing active request...")
            self._refresh_view()

    async def _check_anki_connection(self, *, silent: bool = False) -> None:
        try:
            client = AnkiConnectClient(self.settings)
            version = await asyncio.to_thread(client.ping)
            decks = await asyncio.to_thread(client.fetch_deck_names)
            notes = await asyncio.to_thread(
                client.fetch_deck_notes, self.settings.anki.deck
            )
            self.anki_connected = True
            self.anki_version = version
            self.available_decks = decks or [self.settings.anki.deck]
            self.deck_notes = notes
            if not silent:
                self._toast(
                    f"Connected to AnkiConnect v{version} ({len(notes)} notes in '{self.settings.anki.deck}')",
                    kind="success",
                )
        except Exception as exc:
            self.anki_connected = False
            self.anki_version = 0
            if not silent:
                self._toast(f"AnkiConnect unreachable: {exc}", kind="error")
        self._refresh_view()

    async def _run_filter_only(self) -> None:
        if self.is_running:
            return
        criteria = self.llm_filter_query.strip()
        if not criteria:
            self._toast("Enter a filter criterion first!", kind="warning")
            return

        self.is_running = True
        self.progress_value = 0.0
        self.progress_label = "Gathering words for LLM filter..."
        self._refresh_view()

        mode = self.settings.anki.deck_mode
        loop = asyncio.get_running_loop()

        try:
            if mode == DeckMode.MIGRATE:
                source_deck = self.settings.anki.source_deck.strip()
                if not source_deck:
                    self._toast("Select a Source Deck first!", kind="warning")
                    return
                client = AnkiConnectClient(self.settings)
                notes = await asyncio.to_thread(client.fetch_deck_notes, source_deck)
                words = _extract_unique_deck_words(notes)
            elif mode == DeckMode.REPLACE_DECK:
                client = AnkiConnectClient(self.settings)
                notes = await asyncio.to_thread(
                    client.fetch_deck_notes, self.settings.anki.deck
                )
                self.deck_notes = notes
                self.anki_connected = True
                words = _extract_unique_deck_words(notes)
            else:
                words = _parse_words_text(self.words_raw)

            if not words:
                self._toast("No words found to filter!", kind="warning")
                return

            def on_filter_batch(done_b: int, total_b: int, matched_so_far: int) -> None:
                pct = done_b / max(total_b, 1)

                def _tick() -> None:
                    self.progress_value = pct
                    self.progress_label = f"LLM filter batch {done_b}/{total_b} ({matched_so_far} matched)..."
                    if self.active_nav == 0:
                        self.progress_bar.value = pct
                        self.progress_text.value = self.progress_label
                        self.progress_pct_text.value = f"{int(pct * 100)}%"
                        self.log_list.controls = self._build_log_lines()
                        self.page.update()

                loop.call_soon_threadsafe(_tick)

            matched = await asyncio.to_thread(
                filter_words_with_llm,
                words,
                criteria,
                self.settings,
                on_batch=on_filter_batch,
            )

            self.progress_value = 1.0
            self.progress_label = f"Filter matched {len(matched)}/{len(words)} words"
            if not matched:
                self._append_log("WARN", f"Filter Only matched 0/{len(words)} words.")
                self._toast("LLM filter matched 0 words.", kind="warning")
                return

            self.words_raw = "\n".join(matched)
            self._append_log(
                "SUCCESS",
                f"Filter Only matched {len(matched)}/{len(words)} words — loaded into Word List Editor.",
            )
            self._toast(
                f"Matched {len(matched)}/{len(words)} words! Loaded into Word List Editor.",
                kind="success",
            )
        except Exception as exc:
            self._append_log("ERROR", f"Filter Only failed: {exc}")
            self._toast(f"Filter failed: {exc}", kind="error")
            self.progress_label = f"Failed: {exc}"
        finally:
            self.is_running = False
            self._refresh_view()

    async def _run_pipeline(self, *, sync_anki: bool) -> None:
        if self.is_running:
            return
        self.is_running = True
        self.cancel_event = threading.Event()
        self.progress_value = 0.0
        self.progress_label = "Initializing pipeline..."
        self._refresh_view()

        mode = self.settings.anki.deck_mode
        loop = asyncio.get_running_loop()

        try:
            client: AnkiConnectClient | None = None
            existing_notes: list[AnkiNote] | None = None

            if mode == DeckMode.MIGRATE:
                source_deck = self.settings.anki.source_deck.strip()
                if not source_deck:
                    self._toast("Select a Source Deck to migrate from!", kind="warning")
                    return
                if source_deck == self.settings.anki.deck:
                    self._toast("Target deck must be different from Source deck in Migrate mode!", kind="error")
                    return
                self.progress_label = f"Fetching notes from source deck '{source_deck}'..."
                self._refresh_view()
                client = AnkiConnectClient(self.settings)
                source_notes = await asyncio.to_thread(
                    client.fetch_deck_notes, source_deck
                )
                self.anki_connected = True
                words = _extract_unique_deck_words(source_notes)
                self._append_log(
                    "INFO",
                    f"Migrate: fetched {len(source_notes)} notes ({len(words)} unique words) from '{source_deck}' -> '{self.settings.anki.deck}'",
                )
                if not words:
                    self._toast(f"Source deck '{source_deck}' has no notes to migrate.", kind="warning")
                    return
                existing_notes = None
            elif mode == DeckMode.REPLACE_DECK:
                self.progress_label = f"Fetching notes from Anki deck '{self.settings.anki.deck}'..."
                self._refresh_view()
                client = AnkiConnectClient(self.settings)
                existing_notes = await asyncio.to_thread(
                    client.fetch_deck_notes, self.settings.anki.deck
                )
                self.deck_notes = existing_notes
                self.anki_connected = True
                words = _extract_unique_deck_words(existing_notes)
                self._append_log(
                    "INFO",
                    f"Fetched {len(existing_notes)} notes ({len(words)} unique words) from '{self.settings.anki.deck}'",
                )
                if not words:
                    self._toast(f"Deck '{self.settings.anki.deck}' has no notes to replace.", kind="warning")
                    return
            else:
                words = _parse_words_text(self.words_raw)
                if not words:
                    self._toast("Word list is empty!", kind="warning")
                    return

                if sync_anki and mode == DeckMode.APPEND:
                    self.progress_label = "Checking existing notes in Anki..."
                    self._refresh_view()
                    client = AnkiConnectClient(self.settings)
                    existing_notes = await asyncio.to_thread(
                        client.fetch_deck_notes, self.settings.anki.deck
                    )
                    self.deck_notes = existing_notes
                    self.anki_connected = True
                    existing_keys: set[str] = set()
                    for note in existing_notes:
                        existing_keys |= word_match_keys(note.word)
                    before = len(words)
                    words = [w for w in words if not (word_match_keys(w) & existing_keys)]
                    skipped = before - len(words)
                    if skipped:
                        self._append_log(
                            "INFO",
                            f"Append mode: skipping {skipped}/{before} words already in '{self.settings.anki.deck}'",
                        )
                    if not words:
                        self._toast("All words already exist in your Anki deck!", kind="info")
                        return

            llm_criteria = self.llm_filter_query.strip()
            if llm_criteria:
                self.progress_label = f"LLM filtering {len(words)} words..."
                self._refresh_view()

                def on_filter_batch(done_b: int, total_b: int, matched_so_far: int) -> None:
                    def _tick() -> None:
                        self.progress_label = f"LLM filter batch {done_b}/{total_b} ({matched_so_far} matched)..."
                        if self.active_nav == 0:
                            self.progress_text.value = self.progress_label
                            self.log_list.controls = self._build_log_lines()
                            self.page.update()
                    loop.call_soon_threadsafe(_tick)

                words = await asyncio.to_thread(
                    filter_words_with_llm,
                    words,
                    llm_criteria,
                    self.settings,
                    on_batch=on_filter_batch,
                )
                if not words:
                    self._toast("LLM filter matched 0 words.", kind="warning")
                    return
                if existing_notes is not None:
                    matched_keys: set[str] = set()
                    for w in words:
                        matched_keys |= word_match_keys(w)
                    existing_notes = [
                        n for n in existing_notes if (word_match_keys(n.word) & matched_keys)
                    ]

            schema = load_card_schema(self.settings.style.schema_file)
            cache = (
                JsonlCache(self.settings.cache.file, schema=schema)
                if self.settings.cache.enabled
                else None
            )
            renderer = TemplateRenderer(self.settings)
            fetcher = create_fetcher(self.settings, renderer=renderer)

            def on_progress(done: int, total: int, word: str, from_cache: bool, card: CardData) -> None:
                tag = "cache" if from_cache else self.settings.method.engine
                pct = done / max(total, 1)

                def _ui_tick() -> None:
                    self.progress_value = pct
                    self.progress_label = f"[{done}/{total}] {word} ({tag})"
                    if self.active_nav == 0:
                        self.progress_bar.value = pct
                        self.progress_text.value = self.progress_label
                        self.progress_pct_text.value = f"{int(pct * 100)}%"
                        self.log_list.controls = self._build_log_lines()
                        self.page.update()

                loop.call_soon_threadsafe(_ui_tick)

            cards = await asyncio.to_thread(
                fetcher.fetch_many,
                words,
                self.settings.method.workers,
                cache,
                ignore_cache_reads=self.force_refresh or bool(llm_criteria),
                on_progress=on_progress,
                cancel_event=self.cancel_event,
            )

            self.cards = cards
            self.card_source_words = words[: len(cards)]
            self.selected_card_idx = 0

            if self.cancel_event.is_set():
                self._append_log("WARN", f"Cancelled after generating {len(cards)} cards.")
                self._toast(f"Cancelled ({len(cards)} cards completed)", kind="warning")
                return

            if sync_anki:
                self.progress_label = f"Syncing {len(cards)} cards to '{self.settings.anki.deck}'..."
                self._refresh_view()
                summary = await asyncio.to_thread(
                    push_to_anki,
                    cards,
                    self.settings,
                    renderer,
                    source_words=self.card_source_words,
                    existing_notes=existing_notes,
                    client=client,
                )
                msg = (
                    f"Synced ({mode.value}): "
                    f"{summary['added']} added, {summary['updated']} updated, {summary['skipped']} skipped"
                )
                self._append_log("SUCCESS", msg)
                self._toast(msg, kind="success")
                # Refresh deck note cache silently
                if client is not None and not self.settings.anki.dry_run:
                    self.deck_notes = await asyncio.to_thread(
                        client.fetch_deck_notes, self.settings.anki.deck
                    )
            else:
                msg = f"Generated {len(cards)} flashcards — open Card Inspector to preview!"
                self._append_log("SUCCESS", msg)
                self._toast(msg, kind="success")

            self.progress_value = 1.0
            self.progress_label = f"Completed {len(cards)} cards"
        except Exception as exc:
            self._append_log("ERROR", str(exc))
            self._toast(f"Error: {exc}", kind="error")
            self.progress_label = f"Failed: {exc}"
        finally:
            self.is_running = False
            self.cancel_event = None
            self._refresh_view()

    # Card Inspector handlers
    def _set_pos_filter(self, pos: str) -> None:
        self.card_pos_filter = pos
        self._refresh_view()

    def _on_card_search(self, e: ft.ControlEvent) -> None:
        self.card_search_query = e.control.value or ""
        self._refresh_view()

    def _select_card(self, idx: int) -> None:
        self.selected_card_idx = idx
        self._refresh_view()

    def _flip_card(self, e: ft.ControlEvent) -> None:
        self.card_show_raw = False
        self.card_show_back = not self.card_show_back
        self._refresh_view()

    def _toggle_raw_html(self, e: ft.ControlEvent) -> None:
        self.card_show_raw = not self.card_show_raw
        self._refresh_view()

    async def _regenerate_single_card(self, idx: int) -> None:
        if self.is_running or not (0 <= idx < len(self.cards)):
            return
        self.is_running = True
        word = (
            self.card_source_words[idx]
            if idx < len(self.card_source_words)
            else self.cards[idx].key(self.settings.style.key_field)
        )
        self._toast(f"Regenerating '{word}'...", kind="info")
        self._refresh_view()
        try:
            renderer = TemplateRenderer(self.settings)
            fetcher = create_fetcher(self.settings, renderer=renderer)
            new_card = await asyncio.to_thread(fetcher.fetch, word)
            self.cards[idx] = new_card
            if self.settings.cache.enabled:
                cache = JsonlCache(self.settings.cache.file)
                cache.set(word, new_card)
            self._append_log("SUCCESS", f"Regenerated card for '{word}'")
            self._toast(f"Regenerated '{new_card.key(self.settings.style.key_field)}'!", kind="success")
        except Exception as exc:
            self._append_log("ERROR", f"Regenerate '{word}' failed: {exc}")
            self._toast(f"Failed: {exc}", kind="error")
        finally:
            self.is_running = False
            self._refresh_view()

    # Anki Explorer handlers
    def _on_deck_select(self, e: ft.ControlEvent) -> None:
        if e.control.value:
            self.settings.anki.deck = e.control.value
            self.page.run_task(self._check_anki_connection, silent=True)

    def _on_anki_search(self, e: ft.ControlEvent) -> None:
        self.anki_search_query = e.control.value or ""
        self._refresh_view()

    def _import_deck_words_to_editor(self, e: ft.ControlEvent) -> None:
        words = _extract_unique_deck_words(self.deck_notes)
        self.words_raw = "\n".join(words)
        self.active_nav = 0
        self._refresh_view()
        self._toast(f"Imported {len(words)} words from '{self.settings.anki.deck}'", kind="success")

    async def _fix_entire_deck_action(self) -> None:
        self.settings.anki.deck_mode = DeckMode.REPLACE_DECK
        self.active_nav = 0
        self._refresh_view()
        await self._run_pipeline(sync_anki=True)

    async def _rerender_deck_action(self) -> None:
        if self.is_running:
            return
        self.is_running = True
        self._refresh_view()
        try:
            cache = JsonlCache(self.settings.cache.file)
            cached_cards = cache.all_cards()
            if not cached_cards:
                self._toast("No cached cards found to re-render.", kind="warning")
                return
            renderer = TemplateRenderer(self.settings)
            prev_mode = self.settings.anki.deck_mode
            self.settings.anki.deck_mode = DeckMode.REPLACE_DECK
            try:
                summary = await asyncio.to_thread(
                    push_to_anki,
                    cached_cards,
                    self.settings,
                    renderer,
                )
            finally:
                self.settings.anki.deck_mode = prev_mode
            msg = f"Re-rendered in-place (0 LLM): {summary['updated']} updated, {summary['skipped']} skipped"
            self._append_log("SUCCESS", msg)
            self._toast(msg, kind="success")
        except Exception as exc:
            self._append_log("ERROR", f"Re-render failed: {exc}")
            self._toast(f"Re-render failed: {exc}", kind="error")
        finally:
            self.is_running = False
            self._refresh_view()

    # Templates handlers
    def _select_template_tab(self, key: str) -> None:
        self.active_template_key = key
        self._refresh_view()

    def _on_template_edit(self, e: ft.ControlEvent) -> None:
        self.template_buffers[self.active_template_key] = e.control.value or ""

    def _reload_active_template(self, e: ft.ControlEvent) -> None:
        label, path = self._template_paths()[self.active_template_key]
        self.template_buffers[self.active_template_key] = (
            path.read_text(encoding="utf-8") if path.exists() else ""
        )
        self._refresh_view()
        self._toast(f"Reloaded {label}", kind="info")

    def _save_active_template(self, e: ft.ControlEvent) -> None:
        label, path = self._template_paths()[self.active_template_key]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            self.template_buffers.get(self.active_template_key, ""),
            encoding="utf-8",
        )
        self._toast(f"Saved {label}", kind="success")

    # Settings handlers
    def _handle_clear_cache(self, e: ft.ControlEvent) -> None:
        cache = JsonlCache(self.settings.cache.file)
        removed = cache.clear()
        self._refresh_view()
        self._toast(f"Cleared {removed} cached entries", kind="info")

    def _handle_save_settings(self, e: ft.ControlEvent) -> None:
        try:
            for model, field_name, ctrl, target_type in self._settings_bindings:
                raw_val = ctrl.value
                if target_type is bool:
                    parsed: Any = bool(raw_val)
                elif isinstance(target_type, type) and issubclass(target_type, Enum):
                    parsed = target_type(raw_val)
                elif target_type is SecretStr:
                    parsed = SecretStr(str(raw_val or ""))
                elif target_type is Path:
                    parsed = Path(str(raw_val or "").strip())
                elif target_type is int:
                    text = str(raw_val or "").strip()
                    parsed = int(text) if text else None
                elif target_type is float:
                    text = str(raw_val or "").strip()
                    parsed = float(text) if text else 0.0
                else:
                    text = str(raw_val or "").strip()
                    parsed = text if text else None
                setattr(model, field_name, parsed)

            self.settings.llm_api_token = SecretStr(self.set_llm_token.value or "")
            # Re-apply active profile so any edits made in the profile card take effect immediately
            self.settings.apply_profile(self.settings.profile)
            self.words_path = self.settings.words.file or Path("words.txt")
            self._load_template_buffers()

            out = save_settings_to_toml(self.settings, "cards.toml")
            self._toast(f"Saved settings to {out}", kind="success")
            self._refresh_view()
        except Exception as exc:
            self._toast(f"Invalid setting: {exc}", kind="error")


def main(page: ft.Page) -> None:
    GermanCardsApp(page)
