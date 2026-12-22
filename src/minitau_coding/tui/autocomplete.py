"""Slash-command autocomplete model for MiniTau's Textual TUI."""

from __future__ import annotations

from dataclasses import dataclass

from minitau_coding.commands import COMMANDS
from minitau_coding.tui.themes import BUILTIN_TUI_THEME_NAMES


@dataclass(frozen=True, slots=True)
class CompletionItem:
    """One selectable autocomplete suggestion."""

    value: str
    label: str
    description: str


@dataclass(frozen=True, slots=True)
class CompletionState:
    """Active completion popup state."""

    items: tuple[CompletionItem, ...]
    selected_index: int = 0

    @property
    def selected(self) -> CompletionItem | None:
        if not self.items:
            return None
        return self.items[self.selected_index % len(self.items)]

    def move(self, delta: int) -> CompletionState:
        if not self.items:
            return self
        return CompletionState(
            items=self.items,
            selected_index=(self.selected_index + delta) % len(self.items),
        )


TUI_LOCAL_COMMANDS: tuple[tuple[str, str, str], ...] = (
    ("theme", "/theme [name]", "Switch or cycle TUI color theme."),
    ("clear", "/clear", "Clear visible transcript (history preserved)."),
    ("sidebar", "/sidebar", "Toggle the session sidebar."),
    ("tools", "/tools [on|off]", "Expand or collapse tool results."),
    ("guard", "/guard [on|off]", "Toggle Loop Guard protection."),
    ("verify", "/verify [on|off]", "Toggle Task Verification checks."),
    ("toggle", "/toggle <guard|memory|verify|tools>", "Toggle a sidebar control."),
)


def all_command_specs() -> list[CompletionItem]:
    """Return completion items for built-in and TUI-local slash commands."""
    items: list[CompletionItem] = [
        CompletionItem(
            value=f"/{spec.name}",
            label=spec.usage,
            description=spec.help,
        )
        for spec in COMMANDS.values()
    ]
    for name, usage, desc in TUI_LOCAL_COMMANDS:
        items.append(CompletionItem(value=f"/{name}", label=usage, description=desc))
    items.sort(key=lambda item: item.value)
    return items


def build_completion_state(text: str, *, previous_index: int = 0) -> CompletionState | None:
    """Build slash-command completions for the current prompt text."""
    stripped = text.lstrip()
    if not stripped.startswith("/") or stripped.startswith("//"):
        return None
    if "\n" in stripped:
        return None

    token, sep, arg = stripped[1:].partition(" ")
    if sep and token.lower() == "theme":
        prefix = arg.strip().lower()
        matches = tuple(
            CompletionItem(
                value=f"/theme {name}",
                label=f"/theme {name}",
                description="Apply built-in color theme.",
            )
            for name in BUILTIN_TUI_THEME_NAMES
            if name.startswith(prefix)
        )
        if not matches:
            return None
        return CompletionState(items=matches, selected_index=previous_index % len(matches))

    if sep:
        return None

    query = token.lower()
    all_items = all_command_specs()
    if not query:
        matches = tuple(all_items)
    else:
        prefix_matches = [item for item in all_items if item.value[1:].startswith(query)]
        substring_matches = [
            item
            for item in all_items
            if item not in prefix_matches and query in item.value[1:]
        ]
        matches = tuple(prefix_matches + substring_matches)

    if not matches:
        return None
    return CompletionState(items=matches, selected_index=previous_index % len(matches))
