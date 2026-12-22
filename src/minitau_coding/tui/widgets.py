"""Reusable Rich/Textual widgets for MiniTau's Tau-inspired TUI."""

from __future__ import annotations

import time
from typing import Any, ClassVar, Literal

from rich.console import Console, Group, RenderableType
from rich.markdown import CodeBlock, Heading, Markdown
from rich.padding import Padding
from rich.rule import Rule
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from textual import events
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Static

from minitau_coding import __version__
from minitau_coding.session import CodingSession
from minitau_coding.tui.autocomplete import CompletionState
from minitau_coding.tui.state import (
    TOOL_TIMER_MIN_SECONDS,
    ChatItem,
    TuiState,
    format_elapsed,
)
from minitau_coding.tui.themes import MINITAU_DARK_THEME, TuiTheme

SIDEBAR_LOGO = "τ"
SIDEBAR_WORDMARK = "MiniTau"
_BORDERLESS_ROLES = frozenset({"assistant"})
_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


class LeftAlignedHeading(Heading):
    """Rich Markdown heading aligned left at all levels."""

    LEVEL_ALIGN: ClassVar[dict[str, Literal["default", "left", "center", "right", "full"]]] = {
        "h1": "left",
        "h2": "left",
        "h3": "left",
        "h4": "left",
        "h5": "left",
        "h6": "left",
    }


class ThemedCodeBlock(CodeBlock):
    """Rich Markdown code block with themed background and comfortable padding."""

    @classmethod
    def create(cls, markdown: Markdown, token: Any) -> ThemedCodeBlock:
        node_info = token.info or ""
        lexer_name = node_info.partition(" ")[0]
        bg = getattr(markdown, "code_block_background", "default")
        return cls(lexer_name or "text", markdown.code_theme, bg)

    def __init__(self, lexer_name: str, theme: str, code_block_background: str) -> None:
        super().__init__(lexer_name, theme)
        self.code_block_background = code_block_background

    def __rich_console__(self, console: Console, options: Any) -> Any:
        code = str(self.text).rstrip()
        yield Syntax(
            code,
            self.lexer_name,
            theme=self.theme,
            word_wrap=True,
            padding=1,
            background_color=self.code_block_background,
        )


class ThemedMarkdown(Markdown):
    """Markdown renderer tuned for Tau-inspired dark/light contrast."""

    elements = {
        **Markdown.elements,
        "heading_open": LeftAlignedHeading,
        "fence": ThemedCodeBlock,
        "code_block": ThemedCodeBlock,
    }

    def __init__(
        self,
        markup: str,
        *,
        theme: TuiTheme,
        body_style: str,
    ) -> None:
        self.code_block_background = theme.markdown_code_block_background
        super().__init__(
            markup,
            style=body_style,
            code_theme=theme.syntax_theme,
            inline_code_theme=theme.syntax_theme,
        )


def _format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _context_meter(used: int, limit: int, *, width: int, theme: TuiTheme) -> Text:
    ratio = 0.0 if limit <= 0 else min(1.0, max(0.0, used / limit))
    filled = round(ratio * width)
    empty = max(0, width - filled)
    pct = round(ratio * 100)
    bar_color = theme.success if ratio < 0.65 else (theme.warning if ratio < 0.85 else theme.error)

    line = Text()
    line.append("█" * filled, style=bar_color)
    line.append("░" * empty, style=theme.muted_text)
    line.append(f"  {pct}%", style=Style(color=bar_color, bold=True))
    return line


def _feature_flags(session: CodingSession) -> tuple[bool, bool, bool]:
    si = getattr(session, "self_improvement", None)
    if si is None:
        return (False, False, bool(getattr(session, "verification_enabled", False)))
    return (
        bool(getattr(si, "loop_guard_enabled", False)),
        bool(getattr(si, "memory_enabled", False)),
        bool(getattr(si, "verification_enabled", False)),
    )


class ControlToggled(Message):
    """Emitted when a user clicks a control toggle row in the sidebar."""

    def __init__(self, control_key: str) -> None:
        super().__init__()
        self.control_key = control_key


class ControlToggleRow(Static):
    """One clickable ON/OFF toggle row inside the sidebar CONTROLS section."""

    def __init__(self, control_key: str, label: str) -> None:
        super().__init__("", id=f"control-{control_key}", classes="control-row")
        self.control_key = control_key
        self._label = label

    def set_enabled(self, enabled: bool, *, theme: TuiTheme) -> None:
        line = Text()
        line.append(self._label, style=theme.chrome_text if enabled else theme.muted_text)
        badge_text = "● ON" if enabled else "○ OFF"
        pad = max(1, 25 - len(self._label) - len(badge_text))
        line.append(" " * pad)
        if enabled:
            line.append(badge_text, style=Style(color=theme.success, bold=True))
        else:
            line.append(badge_text, style=Style(color=theme.muted_text))
        self.update(line)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(ControlToggled(self.control_key))


def render_session_sidebar(
    session: CodingSession,
    *,
    theme: TuiTheme = MINITAU_DARK_THEME,
    running: bool = False,
    activity_label: str = "Idle",
    frame: int = 0,
    show_tool_results: bool = False,
) -> RenderableType:
    """Render the rich left sidebar inspired by Tau's clean obsidian aesthetic."""
    status = session.status
    project_name = status.cwd.name or str(status.cwd)
    guard_on, memory_on, verify_on = _feature_flags(session)

    parts: list[RenderableType] = []

    # Status header
    header = Text()
    if running:
        spinner = _SPINNER_FRAMES[frame % len(_SPINNER_FRAMES)]
        header.append(f"{spinner} ", style=Style(color=theme.accent, bold=True))
        header.append(activity_label, style=Style(color=theme.accent, bold=True))
    else:
        header.append("● ", style=Style(color=theme.success))
        header.append("Ready", style=Style(color=theme.chrome_text, bold=True))
    parts.append(header)
    parts.append(Rule(style=theme.border))

    # Session & Project info
    meta = Table.grid(padding=(0, 1))
    meta.add_column(style=theme.muted_text, no_wrap=True)
    meta.add_column(style=theme.chrome_text, overflow="ellipsis")
    meta.add_row("Project", Text(project_name, style=Style(color=theme.chrome_text, bold=True)))
    session_short = (
        status.session_id[-12:] if len(status.session_id) > 12 else status.session_id
    )
    meta.add_row("Session", session_short)
    meta.add_row("Provider", session.provider_name)
    meta.add_row("Model", Text(status.model, style=Style(color=theme.accent)))
    parts.append(meta)

    parts.append(Text(""))
    parts.append(Text("CONTEXT", style=Style(color=theme.muted_text, bold=True)))
    parts.append(
        _context_meter(
            status.estimated_tokens,
            status.context_window_tokens,
            width=20,
            theme=theme,
        )
    )
    parts.append(
        Text(
            f"~{_format_tokens(status.estimated_tokens)} / "
            f"{_format_tokens(status.context_window_tokens)} tokens",
            style=theme.muted_text,
        )
    )

    # Theme & Shortcuts
    parts.append(Text(""))
    parts.append(Text("KEYS", style=Style(color=theme.muted_text, bold=True)))
    keys = Table.grid(padding=(0, 1))
    keys.add_column(style=Style(color=theme.accent, bold=True), no_wrap=True)
    keys.add_column(style=theme.muted_text)
    keys.add_row("Ctrl+P", "Commands")
    keys.add_row("Ctrl+S", "Sessions")
    keys.add_row("Ctrl+O", "Tool output")
    keys.add_row("Ctrl+T", f"Theme ({theme.name})")
    keys.add_row("Ctrl+B", "Hide sidebar")
    keys.add_row("Ctrl+L", "Clear view")
    parts.append(keys)

    return Group(*parts)


def render_sidebar_brand(*, theme: TuiTheme = MINITAU_DARK_THEME) -> RenderableType:
    """Bottom-aligned Tau-style brand mark."""
    text = Text()
    text.append(f"{SIDEBAR_LOGO} ", style=Style(color=theme.accent, bold=True))
    text.append(SIDEBAR_WORDMARK, style=Style(color=theme.chrome_text, bold=True))
    text.append(f"  v{__version__}", style=Style(color=theme.muted_text))
    return Group(Rule(style=theme.border), text)


def render_compact_session_info(
    session: CodingSession,
    *,
    theme: TuiTheme = MINITAU_DARK_THEME,
    running: bool = False,
    activity_label: str = "Idle",
    frame: int = 0,
) -> RenderableType:
    """Single-line status strip used when the sidebar is collapsed or narrow."""
    status = session.status
    pct = (
        0
        if status.context_window_tokens <= 0
        else round(min(1.0, status.estimated_tokens / status.context_window_tokens) * 100)
    )
    line = Text(no_wrap=True, overflow="ellipsis")
    if running:
        spinner = _SPINNER_FRAMES[frame % len(_SPINNER_FRAMES)]
        line.append(f"{spinner} {activity_label}", style=Style(color=theme.accent, bold=True))
    else:
        line.append("● Ready", style=Style(color=theme.success))
    line.append("  ·  ", style=theme.muted_text)
    line.append(f"{session.provider_name}/{status.model}", style=theme.chrome_text)
    line.append("  ·  ", style=theme.muted_text)
    line.append(
        f"ctx {pct}% ({_format_tokens(status.estimated_tokens)})",
        style=theme.muted_text,
    )
    line.append("  ·  ", style=theme.muted_text)
    line.append("Ctrl+B sidebar · Ctrl+P commands", style=theme.muted_text)
    return line


def render_welcome_banner(
    session: CodingSession,
    *,
    theme: TuiTheme = MINITAU_DARK_THEME,
) -> RenderableType:
    """Clean empty-state welcome card before the first message."""
    status = session.status
    title = Text()
    title.append(f"{SIDEBAR_LOGO}  ", style=Style(color=theme.accent, bold=True))
    title.append("MiniTau", style=Style(color=theme.screen_text, bold=True))
    title.append(f"  v{__version__}", style=Style(color=theme.muted_text))

    subtitle = Text(
        f"{status.cwd.name or status.cwd}  ·  {session.provider_name}/{status.model}",
        style=theme.muted_text,
    )

    tips = Table.grid(padding=(0, 2))
    tips.add_column(style=Style(color=theme.accent, bold=True), no_wrap=True)
    tips.add_column(style=theme.muted_text)
    tips.add_row("/help", "List all slash commands")
    tips.add_row("/sessions", "Browse or resume saved sessions")
    tips.add_row("/tree", "Inspect and switch safe branch points")
    tips.add_row("/theme", f"Switch theme (current: {theme.name})")
    tips.add_row("Enter", "Submit prompt  ·  Shift+Enter newline")

    content = Group(title, subtitle, Text(""), tips)
    card = Table.grid(expand=True)
    card.add_column(ratio=1)
    card.add_row(Padding(content, (1, 2)))
    return Padding(card, (2, 1))


def render_chat_item(
    item: ChatItem,
    *,
    theme: TuiTheme = MINITAU_DARK_THEME,
    show_tool_results: bool = False,
) -> RenderableType:
    """Render one transcript ChatItem with Tau-style left accent borders."""
    role_style = theme.role_styles.get(item.role, theme.role_styles["status"])
    body_style = role_style.body

    if item.role in _BORDERLESS_ROLES:
        body: RenderableType = _render_markdown_safe(item.text, theme=theme, body_style=body_style)
        return Padding(body, (0, 1, 1, 1))

    if item.role == "user":
        text = Text(item.text, style=body_style)
        return _left_border_block(text, border_color=role_style.border, bg_style=body_style)

    if item.role == "tool":
        body = _render_tool_item(item, theme=theme, show_tool_results=show_tool_results)
        border_color = theme.error if item.tool_is_error else (
            theme.success if item.tool_result_text is not None else role_style.border
        )
        return _left_border_block(body, border_color=border_color, bg_style=body_style)

    text = Text()
    if item.badge:
        text.append(f"[{item.badge}] ", style=Style(color=role_style.border, bold=True))
    text.append(item.text, style=body_style)
    return _left_border_block(text, border_color=role_style.border, bg_style=body_style)


def _render_tool_item(
    item: ChatItem,
    *,
    theme: TuiTheme,
    show_tool_results: bool,
) -> RenderableType:
    header = Text()
    if item.tool_result_text is None:
        header.append("● ", style=Style(color=theme.warning, bold=True))
    elif item.tool_is_error:
        header.append("✗ ", style=Style(color=theme.error, bold=True))
    else:
        header.append("✓ ", style=Style(color=theme.success, bold=True))

    header.append(item.text, style=Style(color=theme.screen_text))

    elapsed: float | None = item.duration_seconds
    if elapsed is None and item.tool_result_text is None and item.started_at is not None:
        current = time.monotonic() - item.started_at
        if current >= TOOL_TIMER_MIN_SECONDS:
            elapsed = current
    if elapsed is not None and elapsed >= TOOL_TIMER_MIN_SECONDS:
        header.append(f"  ({format_elapsed(elapsed)})", style=theme.muted_text)

    blocks: list[RenderableType] = [header]
    if show_tool_results and item.tool_result_text:
        blocks.append(Text(""))
        blocks.append(
            Syntax(
                item.tool_result_text,
                "text",
                theme=theme.syntax_theme,
                word_wrap=True,
                background_color=theme.markdown_code_block_background,
            )
        )
    elif item.update_text and item.tool_result_text is None:
        blocks.append(Text(f"  … {item.update_text}", style=theme.muted_text))
    return Group(*blocks)


def _render_markdown_safe(text: str, *, theme: TuiTheme, body_style: str) -> RenderableType:
    if _has_unclosed_fence(text):
        return Text(text, style=body_style)
    return ThemedMarkdown(text, theme=theme, body_style=body_style)


def _has_unclosed_fence(text: str) -> bool:
    return text.count("```") % 2 == 1


def _left_border_block(
    renderable: RenderableType,
    *,
    border_color: str,
    bg_style: str,
) -> RenderableType:
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(width=1, no_wrap=True)
    table.add_column(ratio=1)
    bar = Text("▎", style=Style(color=border_color))
    table.add_row(bar, Padding(renderable, (0, 1)))
    return Padding(table, (0, 0, 1, 0), style=bg_style)


def render_completion_suggestions(
    state: CompletionState,
    *,
    theme: TuiTheme = MINITAU_DARK_THEME,
    max_visible: int = 8,
) -> RenderableType:
    """Render the slash-command completion menu."""
    total = len(state.items)
    selected = state.selected_index % max(1, total)
    start = max(0, min(selected - max_visible + 1, total - max_visible))
    end = min(total, start + max_visible)

    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(ratio=2, no_wrap=True)
    table.add_column(ratio=3, overflow="ellipsis")

    for index in range(start, end):
        item = state.items[index]
        is_selected = index == selected
        label_style = theme.completion_selected if is_selected else theme.accent
        desc_style = (
            theme.completion_selected_description if is_selected else theme.completion_description
        )
        prefix = "▸ " if is_selected else "  "
        table.add_row(
            Text(f"{prefix}{item.label}", style=label_style),
            Text(item.description, style=desc_style),
        )
    return table


class SessionSidebar(Vertical):
    """Left sidebar displaying session metadata, context bar, and clickable controls."""

    def compose(self) -> Any:
        yield Static("", id="sidebar-top")
        with Vertical(id="sidebar-controls"):
            yield Static("CONTROLS (click)", id="controls-heading")
            yield ControlToggleRow("guard", "Loop Guard")
            yield ControlToggleRow("memory", "Memory")
            yield ControlToggleRow("verify", "Verify")
            yield ControlToggleRow("tools", "Tool Detail")
        yield Static("", id="sidebar-keys")
        yield Static("", id="sidebar-brand")

    def update_from_session(
        self,
        session: CodingSession,
        *,
        theme: TuiTheme,
        running: bool,
        activity_label: str,
        frame: int,
        show_tool_results: bool,
    ) -> None:
        guard_on, memory_on, verify_on = _feature_flags(session)
        self.query_one("#sidebar-top", Static).update(
            _render_sidebar_top(
                session,
                theme=theme,
                running=running,
                activity_label=activity_label,
                frame=frame,
            )
        )
        self.query_one("#controls-heading", Static).update(
            Text("CONTROLS", style=Style(color=theme.muted_text, bold=True))
            + Text("  (click)", style=Style(color=theme.muted_text, dim=True))
        )
        self.query_one("#control-guard", ControlToggleRow).set_enabled(guard_on, theme=theme)
        self.query_one("#control-memory", ControlToggleRow).set_enabled(memory_on, theme=theme)
        self.query_one("#control-verify", ControlToggleRow).set_enabled(verify_on, theme=theme)
        self.query_one("#control-tools", ControlToggleRow).set_enabled(
            show_tool_results, theme=theme
        )
        self.query_one("#sidebar-keys", Static).update(_render_sidebar_keys(theme=theme))
        self.query_one("#sidebar-brand", Static).update(render_sidebar_brand(theme=theme))


def _render_sidebar_top(
    session: CodingSession,
    *,
    theme: TuiTheme,
    running: bool,
    activity_label: str,
    frame: int,
) -> RenderableType:
    status = session.status
    project_name = status.cwd.name or str(status.cwd)
    parts: list[RenderableType] = []

    header = Text()
    if running:
        spinner = _SPINNER_FRAMES[frame % len(_SPINNER_FRAMES)]
        header.append(f"{spinner} ", style=Style(color=theme.accent, bold=True))
        header.append(activity_label, style=Style(color=theme.accent, bold=True))
    else:
        header.append("● ", style=Style(color=theme.success))
        header.append("Ready", style=Style(color=theme.chrome_text, bold=True))
    parts.append(header)
    parts.append(Rule(style=theme.border))

    meta = Table.grid(padding=(0, 1))
    meta.add_column(style=theme.muted_text, no_wrap=True)
    meta.add_column(style=theme.chrome_text, overflow="ellipsis")
    meta.add_row("Project", Text(project_name, style=Style(color=theme.chrome_text, bold=True)))
    session_short = (
        status.session_id[-12:] if len(status.session_id) > 12 else status.session_id
    )
    meta.add_row("Session", session_short)
    meta.add_row("Provider", session.provider_name)
    meta.add_row("Model", Text(status.model, style=Style(color=theme.accent)))
    parts.append(meta)

    parts.append(Text(""))
    parts.append(Text("CONTEXT", style=Style(color=theme.muted_text, bold=True)))
    parts.append(
        _context_meter(
            status.estimated_tokens,
            status.context_window_tokens,
            width=20,
            theme=theme,
        )
    )
    parts.append(
        Text(
            f"~{_format_tokens(status.estimated_tokens)} / "
            f"{_format_tokens(status.context_window_tokens)} tokens",
            style=theme.muted_text,
        )
    )
    return Group(*parts)


def _render_sidebar_keys(*, theme: TuiTheme) -> RenderableType:
    keys = Table.grid(padding=(0, 1))
    keys.add_column(style=Style(color=theme.accent, bold=True), no_wrap=True)
    keys.add_column(style=theme.muted_text)
    keys.add_row("Ctrl+P", "Commands")
    keys.add_row("Ctrl+S", "Sessions")
    keys.add_row("Ctrl+O", "Tool output")
    keys.add_row("Ctrl+T", f"Theme ({theme.name})")
    keys.add_row("Ctrl+B", "Hide sidebar")
    keys.add_row("Ctrl+L", "Clear view")
    return Group(
        Text(""),
        Text("KEYS", style=Style(color=theme.muted_text, bold=True)),
        keys,
    )


class CompactSessionInfo(Static):
    """Single-line session strip shown when sidebar is hidden or narrow."""

    def update_from_session(
        self,
        session: CodingSession,
        *,
        theme: TuiTheme,
        running: bool,
        activity_label: str,
        frame: int,
    ) -> None:
        self.update(
            render_compact_session_info(
                session,
                theme=theme,
                running=running,
                activity_label=activity_label,
                frame=frame,
            )
        )


class TranscriptView(VerticalScroll):
    """Scrollable conversation transcript displaying welcome banner and messages."""

    def compose(self) -> Any:
        yield Static("", id="transcript-body")

    def render_state(
        self,
        state: TuiState,
        session: CodingSession,
        *,
        theme: TuiTheme,
        follow_tail: bool = True,
    ) -> None:
        body = self.query_one("#transcript-body", Static)
        if not state.items and not state.assistant_buffer:
            body.update(render_welcome_banner(session, theme=theme))
            return

        blocks: list[RenderableType] = [
            render_chat_item(
                item,
                theme=theme,
                show_tool_results=state.show_tool_results,
            )
            for item in state.items
        ]
        if state.assistant_buffer:
            streaming_style = theme.role_styles["assistant"].body
            blocks.append(
                Padding(
                    _render_markdown_safe(
                        state.assistant_buffer,
                        theme=theme,
                        body_style=streaming_style,
                    ),
                    (0, 1, 1, 1),
                )
            )
        body.update(Group(*blocks))
        if follow_tail:
            self.call_after_refresh(self.scroll_end, animate=False)
