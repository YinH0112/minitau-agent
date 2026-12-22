"""Textual TUI frontend for MiniTau coding sessions."""

from __future__ import annotations

from minitau_coding.tui.adapter import TuiEventAdapter
from minitau_coding.tui.app import MiniTauTuiApp, run_tui_app
from minitau_coding.tui.autocomplete import CompletionItem, CompletionState, build_completion_state
from minitau_coding.tui.state import ChatItem, TuiState
from minitau_coding.tui.themes import (
    BUILTIN_TUI_THEME_NAMES,
    HIGH_CONTRAST_THEME,
    MINITAU_DARK_THEME,
    MINITAU_LIGHT_THEME,
    TuiRoleStyle,
    TuiTheme,
    TuiThemeError,
    get_tui_theme,
    next_tui_theme_name,
)

__all__ = [
    "BUILTIN_TUI_THEME_NAMES",
    "ChatItem",
    "CompletionItem",
    "CompletionState",
    "HIGH_CONTRAST_THEME",
    "MINITAU_DARK_THEME",
    "MINITAU_LIGHT_THEME",
    "MiniTauTuiApp",
    "TuiEventAdapter",
    "TuiRoleStyle",
    "TuiState",
    "TuiTheme",
    "TuiThemeError",
    "build_completion_state",
    "get_tui_theme",
    "next_tui_theme_name",
    "run_tui_app",
]
