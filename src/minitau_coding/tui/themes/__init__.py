"""JSON-defined TUI themes for MiniTau, inspired by Tau's design language."""

from __future__ import annotations

from dataclasses import dataclass, fields
from importlib.resources import files
from json import loads
from typing import Literal, get_args

from rich.color import Color, ColorParseError
from rich.errors import StyleSyntaxError
from rich.style import Style
from textual.color import Color as TextualColor
from textual.color import ColorParseError as TextualColorParseError

TranscriptRole = Literal[
    "user",
    "assistant",
    "tool",
    "error",
    "status",
    "guard",
    "memory",
    "verification",
    "compaction",
]
TRANSCRIPT_ROLES: tuple[str, ...] = get_args(TranscriptRole)


class TuiThemeError(ValueError):
    """Raised when a TUI theme definition is invalid."""


@dataclass(frozen=True, slots=True)
class TuiRoleStyle:
    """Border and body colors for one transcript role block."""

    border: str
    body: str


@dataclass(frozen=True, slots=True)
class TuiTheme:
    """Resolved visual theme for MiniTau's Textual frontend."""

    name: str
    dark: bool
    screen_background: str
    screen_text: str
    chrome_background: str
    chrome_text: str
    muted_text: str
    sidebar_background: str
    border: str
    transcript_background: str
    prompt_background: str
    prompt_text: str
    prompt_border: str
    autocomplete_background: str
    accent: str
    success: str
    warning: str
    error: str
    highlight_background: str
    highlight_text: str
    markdown_heading: str
    markdown_table_header: str
    markdown_table_border: str
    markdown_inline_code: str
    markdown_code_block_background: str
    markdown_link: str
    markdown_bullet: str
    completion_selected: str
    completion_selected_description: str
    completion_description: str
    syntax_theme: str
    role_styles: dict[str, TuiRoleStyle]


THEME_COLOR_FIELDS: tuple[str, ...] = tuple(
    theme_field.name
    for theme_field in fields(TuiTheme)
    if theme_field.name not in {"name", "dark", "syntax_theme", "role_styles"}
)

_RICH_STYLE_FIELDS = frozenset(
    {
        "completion_selected",
        "completion_selected_description",
        "completion_description",
    }
)


def _validate_color(value: str, field_name: str) -> None:
    try:
        Color.parse(value)
    except ColorParseError as exc:
        raise TuiThemeError(f"{field_name} is not a valid Rich color: {value!r}") from exc
    try:
        TextualColor.parse(value)
    except TextualColorParseError as exc:
        raise TuiThemeError(f"{field_name} is not a valid Textual color: {value!r}") from exc


def _validate_style(value: str, field_name: str) -> None:
    try:
        Style.parse(value)
    except (StyleSyntaxError, ColorParseError) as exc:
        raise TuiThemeError(f"{field_name} is not a valid Rich style: {value!r}") from exc


def parse_tui_theme_json(data: object) -> TuiTheme:
    """Parse and validate a theme JSON object."""
    if not isinstance(data, dict):
        raise TuiThemeError("Theme definition must be a JSON object")

    raw_name = data.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise TuiThemeError("Theme name must be a non-empty string")
    name = raw_name.strip()

    raw_colors = data.get("colors")
    if not isinstance(raw_colors, dict):
        raise TuiThemeError(f"Theme {name!r}: colors must be an object")

    missing_colors = [key for key in THEME_COLOR_FIELDS if key not in raw_colors]
    if missing_colors:
        raise TuiThemeError(f"Theme {name!r}: missing colors: {', '.join(missing_colors)}")

    colors: dict[str, str] = {}
    for key in THEME_COLOR_FIELDS:
        val = raw_colors[key]
        if not isinstance(val, str) or not val.strip():
            raise TuiThemeError(f"Theme {name!r}: colors.{key} must be a non-empty string")
        resolved = val.strip()
        if key in _RICH_STYLE_FIELDS:
            _validate_style(resolved, f"colors.{key}")
        else:
            _validate_color(resolved, f"colors.{key}")
        colors[key] = resolved

    raw_roles = data.get("roles")
    if not isinstance(raw_roles, dict):
        raise TuiThemeError(f"Theme {name!r}: roles must be an object")

    missing_roles = [role for role in TRANSCRIPT_ROLES if role not in raw_roles]
    if missing_roles:
        raise TuiThemeError(f"Theme {name!r}: missing roles: {', '.join(missing_roles)}")

    role_styles: dict[str, TuiRoleStyle] = {}
    for role in TRANSCRIPT_ROLES:
        entry = raw_roles[role]
        if not isinstance(entry, dict) or set(entry) != {"border", "body"}:
            raise TuiThemeError(
                f"Theme {name!r}: roles.{role} must have 'border' and 'body' keys"
            )
        border = entry["border"]
        body = entry["body"]
        if not isinstance(border, str) or not isinstance(body, str):
            raise TuiThemeError(f"Theme {name!r}: roles.{role} values must be strings")
        _validate_color(border.strip(), f"roles.{role}.border")
        _validate_style(body.strip(), f"roles.{role}.body")
        role_styles[role] = TuiRoleStyle(border=border.strip(), body=body.strip())

    raw_dark = data.get("dark")
    dark = raw_dark if isinstance(raw_dark, bool) else True

    raw_syntax = data.get("syntax_theme")
    if isinstance(raw_syntax, str) and raw_syntax.strip():
        syntax_theme = raw_syntax.strip()
    else:
        syntax_theme = "ansi_dark" if dark else "ansi_light"

    return TuiTheme(
        name=name,
        dark=dark,
        syntax_theme=syntax_theme,
        role_styles=role_styles,
        **colors,
    )


def _load_builtin_theme(filename: str) -> TuiTheme:
    payload = (files(__package__) / filename).read_text(encoding="utf-8")
    return parse_tui_theme_json(loads(payload))


MINITAU_DARK_THEME = _load_builtin_theme("minitau-dark.json")
MINITAU_LIGHT_THEME = _load_builtin_theme("minitau-light.json")
HIGH_CONTRAST_THEME = _load_builtin_theme("high-contrast.json")

_BUILTIN_THEMES: dict[str, TuiTheme] = {
    theme.name: theme
    for theme in (MINITAU_DARK_THEME, MINITAU_LIGHT_THEME, HIGH_CONTRAST_THEME)
}
BUILTIN_TUI_THEME_NAMES: tuple[str, ...] = tuple(_BUILTIN_THEMES)


def get_tui_theme(name: str = "minitau-dark") -> TuiTheme:
    """Return a built-in theme by name, raising KeyError if unknown."""
    return _BUILTIN_THEMES[name]


def next_tui_theme_name(current: str) -> str:
    """Cycle to the next built-in theme name."""
    names = BUILTIN_TUI_THEME_NAMES
    try:
        idx = names.index(current)
    except ValueError:
        return names[0]
    return names[(idx + 1) % len(names)]
