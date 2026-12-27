from __future__ import annotations

import flet as ft

from german_cards.gui.app import main


def launch() -> None:
    """Launch the German Cards Flet desktop application."""
    ft.run(main)


__all__ = ["launch", "main"]
