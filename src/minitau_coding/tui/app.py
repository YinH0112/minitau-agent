"""Tau-inspired Textual TUI application for MiniTau coding sessions."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from typing import Any, ClassVar

from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.timer import Timer
from textual.widgets import Input, Label, ListItem, ListView, Static, TextArea

from minitau_agent.async_iterators import closing_async_iterator
from minitau_agent.events import AgentEvent
from minitau_coding.commands import CommandContext, dispatch_input
from minitau_coding.provider_runtime import ProviderRuntime
from minitau_coding.session import CodingSession, TreeChoice
from minitau_coding.session_manager import SessionManager, SessionSummary
from minitau_coding.tui.adapter import TuiEventAdapter
from minitau_coding.tui.autocomplete import (
    CompletionItem,
    CompletionState,
    all_command_specs,
    build_completion_state,
)
from minitau_coding.tui.state import TuiState
from minitau_coding.tui.themes import (
    BUILTIN_TUI_THEME_NAMES,
    MINITAU_DARK_THEME,
    TuiTheme,
    get_tui_theme,
    next_tui_theme_name,
)
from minitau_coding.tui.widgets import (
    CompactSessionInfo,
    ControlToggled,
    SessionSidebar,
    TranscriptView,
    render_completion_suggestions,
)

SIDEBAR_MIN_WIDTH = 96
ACTIVITY_TICK_SECONDS = 0.12
PROMPT_PLACEHOLDER = "Ask MiniTau…  Enter submits, Shift+Enter inserts a newline"


def _build_textual_theme(theme: TuiTheme) -> Theme:
    return Theme(
        name=theme.name,
        primary=theme.accent,
        secondary=theme.muted_text,
        accent=theme.accent,
        background=theme.screen_background,
        surface=theme.chrome_background,
        panel=theme.sidebar_background,
        foreground=theme.screen_text,
        success=theme.success,
        warning=theme.warning,
        error=theme.error,
        dark=theme.dark,
        variables={
            "mt-screen-background": theme.screen_background,
            "mt-screen-text": theme.screen_text,
            "mt-chrome-background": theme.chrome_background,
            "mt-chrome-text": theme.chrome_text,
            "mt-muted-text": theme.muted_text,
            "mt-sidebar-background": theme.sidebar_background,
            "mt-border": theme.border,
            "mt-transcript-background": theme.transcript_background,
            "mt-prompt-background": theme.prompt_background,
            "mt-prompt-text": theme.prompt_text,
            "mt-prompt-border": theme.prompt_border,
            "mt-autocomplete-background": theme.autocomplete_background,
            "mt-accent": theme.accent,
            "mt-success": theme.success,
            "mt-warning": theme.warning,
            "mt-error": theme.error,
        },
    )


class PromptInput(TextArea):
    """Multiline prompt input where Enter submits and Shift+Enter adds a newline."""

    async def _on_key(self, event: events.Key) -> None:
        app = self.app
        if isinstance(app, MiniTauTuiApp) and app._handle_prompt_key(event):
            event.prevent_default()
            event.stop()
            return
        if event.key == "enter":
            event.prevent_default()
            event.stop()
            if isinstance(app, MiniTauTuiApp):
                await app.action_submit_prompt()
            return
        if event.key in {"shift+enter", "ctrl+j"}:
            event.prevent_default()
            event.stop()
            self.insert("\n")
            return
        await super()._on_key(event)


class _PickerListItem(ListItem):
    def __init__(self, value: str, label: str, description: str = "") -> None:
        super().__init__()
        self.value = value
        self.label_text = label
        self.description_text = description

    def compose(self) -> ComposeResult:
        if self.description_text:
            yield Label(f"{self.label_text}  [dim]{self.description_text}[/dim]")
        else:
            yield Label(self.label_text)


class CommandPaletteScreen(ModalScreen[str | None]):
    """Searchable modal picker for slash commands."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Close"),
    ]

    def __init__(self, commands: list[CompletionItem]) -> None:
        super().__init__()
        self._commands = commands

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-card"):
            yield Label("Commands", id="modal-title")
            yield Input(placeholder="Filter commands…", id="modal-search")
            yield ListView(id="modal-list")

    def on_mount(self) -> None:
        self._populate("")
        self.query_one("#modal-search", Input).focus()

    def _populate(self, query: str) -> None:
        lv = self.query_one("#modal-list", ListView)
        lv.clear()
        q = query.strip().lower()
        for item in self._commands:
            hay = f"{item.value} {item.label} {item.description}".lower()
            if not q or q in hay:
                lv.append(_PickerListItem(item.value, item.label, item.description))

    @on(Input.Changed, "#modal-search")
    def _on_search(self, event: Input.Changed) -> None:
        self._populate(event.value)

    @on(Input.Submitted, "#modal-search")
    def _on_submit(self) -> None:
        lv = self.query_one("#modal-list", ListView)
        highlighted = lv.highlighted_child
        if isinstance(highlighted, _PickerListItem):
            self.dismiss(highlighted.value)
        elif lv.children and isinstance(lv.children[0], _PickerListItem):
            self.dismiss(lv.children[0].value)

    @on(ListView.Selected, "#modal-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _PickerListItem):
            self.dismiss(event.item.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SessionPickerScreen(ModalScreen[str | None]):
    """Searchable modal picker for saved project sessions."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Close"),
    ]

    def __init__(self, sessions: tuple[SessionSummary, ...]) -> None:
        super().__init__()
        self._sessions = sessions

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-card"):
            yield Label("Sessions", id="modal-title")
            yield Input(placeholder="Filter by ID or title…", id="modal-search")
            yield ListView(id="modal-list")

    def on_mount(self) -> None:
        self._populate("")
        self.query_one("#modal-search", Input).focus()

    def _populate(self, query: str) -> None:
        lv = self.query_one("#modal-list", ListView)
        lv.clear()
        q = query.strip().lower()
        for item in self._sessions:
            marker = "*" if item.is_current else " "
            updated = datetime.fromtimestamp(item.updated_at_ns / 1_000_000_000).strftime(
                "%Y-%m-%d %H:%M"
            )
            label = f"{marker} {item.session_id}"
            desc = f"{updated}  {item.title or '(untitled)'}"
            if not q or q in f"{label} {desc}".lower():
                lv.append(_PickerListItem(item.session_id, label, desc))

    @on(Input.Changed, "#modal-search")
    def _on_search(self, event: Input.Changed) -> None:
        self._populate(event.value)

    @on(Input.Submitted, "#modal-search")
    def _on_submit(self) -> None:
        lv = self.query_one("#modal-list", ListView)
        highlighted = lv.highlighted_child
        if isinstance(highlighted, _PickerListItem):
            self.dismiss(highlighted.value)
        elif lv.children and isinstance(lv.children[0], _PickerListItem):
            self.dismiss(lv.children[0].value)

    @on(ListView.Selected, "#modal-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _PickerListItem):
            self.dismiss(event.item.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class TreePickerScreen(ModalScreen[str | None]):
    """Interactive modal picker for safe conversation branch points."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Close"),
    ]

    def __init__(self, choices: tuple[TreeChoice, ...]) -> None:
        super().__init__()
        self._choices = choices

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-card"):
            yield Label("Session Tree (select branch point)", id="modal-title")
            yield ListView(id="modal-list")

    def on_mount(self) -> None:
        lv = self.query_one("#modal-list", ListView)
        for choice in self._choices:
            marker = "*" if choice.active else " "
            parent = choice.branch_parent_id[:8] if choice.branch_parent_id else "root"
            label = f"{marker} {choice.entry_id[:10]} ← {parent}"
            lv.append(_PickerListItem(choice.entry_id, label, choice.label))
        lv.focus()

    @on(ListView.Selected, "#modal-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _PickerListItem):
            self.dismiss(event.item.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class MiniTauTuiApp(App[None]):
    """Interactive Textual frontend for a :class:`CodingSession`."""

    TITLE = "MiniTau"
    CSS = """
    Screen {
        layout: vertical;
        background: $mt-screen-background;
        color: $mt-screen-text;
    }

    Toast {
        background: $mt-chrome-background;
        color: $mt-chrome-text;
    }

    Toast .toast--title {
        color: $mt-accent;
    }

    #workspace {
        height: 1fr;
    }

    #sidebar {
        width: 34;
        min-width: 30;
        height: 1fr;
        padding: 1 2 1 2;
        background: $mt-sidebar-background;
        border-right: tall $mt-border;
    }

    #sidebar-top {
        height: auto;
    }

    #sidebar-controls {
        height: auto;
        margin-top: 1;
    }

    .control-row {
        height: 1;
        width: 1fr;
    }

    .control-row:hover {
        background: $mt-chrome-background;
    }

    #sidebar-keys {
        height: 1fr;
    }

    #sidebar-brand {
        height: auto;
        color: $mt-prompt-text;
    }

    MiniTauTuiApp.-hide-sidebar #sidebar {
        display: none;
    }

    #main-pane {
        width: 1fr;
        padding: 1 1 0 1;
        background: $mt-transcript-background;
    }

    #transcript {
        height: 1fr;
        border: none;
        background: $mt-transcript-background;
        padding: 0 1 0 1;
        overflow-x: hidden;
        scrollbar-size-vertical: 1;
    }

    #transcript-body {
        width: 1fr;
    }

    #prompt-row {
        height: auto;
        margin: 0 1 0 1;
    }

    #prompt-prefix {
        width: 3;
        height: 3;
        content-align: center middle;
        color: $mt-accent;
        background: $mt-prompt-background;
        text-style: bold;
    }

    #prompt {
        width: 1fr;
        height: auto;
        min-height: 3;
        max-height: 8;
        background: $mt-prompt-background;
        color: $mt-prompt-text;
        border: none;
        border-left: tall transparent;
        padding: 1 1;
    }

    #prompt:focus {
        border-left: tall $mt-accent;
    }

    #compact-session-info {
        display: none;
        height: 1;
        margin: 0 1 1 1;
        padding: 0 1;
        color: $mt-muted-text;
    }

    MiniTauTuiApp.-hide-sidebar #compact-session-info {
        display: block;
    }

    #autocomplete {
        display: none;
        height: auto;
        max-height: 12;
        margin: 0 1 1 1;
        padding: 0 1;
        background: $mt-autocomplete-background;
        color: $mt-screen-text;
        border: tall $mt-border;
        overflow-y: auto;
    }

    #autocomplete.-visible {
        display: block;
    }

    CommandPaletteScreen,
    SessionPickerScreen,
    TreePickerScreen {
        align: center middle;
    }

    #modal-card {
        width: 78;
        max-width: 90%;
        height: auto;
        max-height: 70%;
        padding: 1 2;
        background: $mt-chrome-background;
        border: tall $mt-border;
    }

    #modal-title {
        height: 1;
        color: $mt-accent;
        text-style: bold;
        margin-bottom: 1;
    }

    #modal-search {
        height: 3;
        margin-bottom: 1;
        background: $mt-prompt-background;
        color: $mt-prompt-text;
        border: tall $mt-prompt-border;
    }

    #modal-list {
        height: auto;
        max-height: 16;
        background: $mt-transcript-background;
        border: tall $mt-border;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+p", "open_command_palette", "Commands", priority=True),
        Binding("ctrl+s", "open_session_picker", "Sessions", priority=True),
        Binding("ctrl+o", "toggle_tool_results", "Tool output", priority=True),
        Binding("ctrl+b", "toggle_sidebar", "Sidebar", priority=True),
        Binding("ctrl+t", "cycle_theme", "Theme", priority=True),
        Binding("ctrl+l", "clear_view", "Clear", priority=True),
        Binding("escape", "cancel_or_close", "Cancel", priority=True),
        Binding("ctrl+q", "quit", "Quit", priority=True),
    ]

    def __init__(
        self,
        session: CodingSession,
        manager: SessionManager,
        *,
        provider_runtime: ProviderRuntime | None = None,
        initial_prompt: str | None = None,
        theme_name: str = "minitau-dark",
    ) -> None:
        super().__init__()
        self.session = session
        self.manager = manager
        self.provider_runtime = provider_runtime
        self.initial_prompt = initial_prompt
        self.state = TuiState()
        self.adapter = TuiEventAdapter(
            self.state,
            defer_final_text=bool(getattr(session, "verification_enabled", False)),
        )
        self._theme_obj: TuiTheme = (
            get_tui_theme(theme_name)
            if theme_name in BUILTIN_TUI_THEME_NAMES
            else MINITAU_DARK_THEME
        )
        self._completion: CompletionState | None = None
        self._sidebar_manual_hidden = False
        self._activity_frame = 0
        self._activity_timer: Timer | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._last_ctrl_c: float = 0.0

        for name in BUILTIN_TUI_THEME_NAMES:
            self.register_theme(_build_textual_theme(get_tui_theme(name)))
        self.theme = self._theme_obj.name

        if session.messages:
            self.state.load_messages(session.messages)

    def compose(self) -> ComposeResult:
        with Horizontal(id="workspace"):
            yield SessionSidebar(id="sidebar")
            with Vertical(id="main-pane"):
                yield TranscriptView(id="transcript")
                with Horizontal(id="prompt-row"):
                    yield Static("τ", id="prompt-prefix")
                    yield PromptInput(id="prompt")
                yield CompactSessionInfo(id="compact-session-info")
                yield Static("", id="autocomplete")

    async def on_mount(self) -> None:
        prompt = self.query_one("#prompt", PromptInput)
        prompt.show_line_numbers = False
        prompt.soft_wrap = True
        prompt.tooltip = PROMPT_PLACEHOLDER
        prompt.focus()
        self._apply_responsive_sidebar(self.size.width)
        self._refresh_all()
        if self.initial_prompt and self.initial_prompt.strip():
            self._start_turn(self.initial_prompt.strip())

    def on_unmount(self) -> None:
        if self._activity_timer is not None:
            self._activity_timer.stop()
            self._activity_timer = None
        if self._active_task is not None and not self._active_task.done():
            self.session.cancel()
            self._active_task.cancel()

    def on_resize(self, event: events.Resize) -> None:
        self._apply_responsive_sidebar(event.size.width)

    @on(TextArea.Changed, "#prompt")
    def _on_prompt_changed(self) -> None:
        self._refresh_completions()

    @on(ControlToggled)
    def _on_control_toggled(self, event: ControlToggled) -> None:
        self._toggle_control(event.control_key)

    def _toggle_control(self, key: str, *, explicit: bool | None = None) -> None:
        key = key.lower()
        if key == "tools":
            current = self.state.show_tool_results
            target = (not current) if explicit is None else explicit
            if target != current:
                self.state.show_tool_results = target
            label = "ON" if self.state.show_tool_results else "OFF"
            self.notify(f"Tool Detail: {label}", severity="information")
            self._refresh_all(follow_tail=False)
            return

        if self._active_task is not None and not self._active_task.done():
            self.notify("Wait for the current turn to finish before toggling.", severity="warning")
            return

        si = self.session.self_improvement
        if key == "guard":
            target = (not si.loop_guard_enabled) if explicit is None else explicit
            updated = replace(si, loop_guard_enabled=target)
            display = "Loop Guard"
        elif key == "memory":
            target = (not si.memory_enabled) if explicit is None else explicit
            updated = replace(si, memory_enabled=target)
            display = "Memory"
        elif key == "verify":
            target = (not si.verification_enabled) if explicit is None else explicit
            updated = replace(si, verification_enabled=target)
            display = "Verify"
        else:
            self.notify(
                f"Unknown control {key!r}. Use guard, memory, verify, or tools.",
                severity="error",
            )
            return

        try:
            self.session.set_self_improvement(updated)
        except RuntimeError as exc:
            self.notify(str(exc), severity="warning")
            return

        self.adapter.set_defer_final_text(updated.verification_enabled)
        self.notify(f"{display}: {'ON' if target else 'OFF'}", severity="information")
        self._refresh_chrome()

    def _apply_responsive_sidebar(self, width: int) -> None:
        hide = self._sidebar_manual_hidden or width < SIDEBAR_MIN_WIDTH
        self.set_class(hide, "-hide-sidebar")

    def _handle_prompt_key(self, event: events.Key) -> bool:
        if event.key == "ctrl+c":
            if self._active_task is not None and not self._active_task.done():
                self.session.cancel()
                self.notify("Cancelling current run…", severity="warning")
            else:
                now = asyncio.get_running_loop().time()
                if now - self._last_ctrl_c <= 2.0:
                    self.exit()
                else:
                    self._last_ctrl_c = now
                    self.notify("Press Ctrl+C again to quit, or Ctrl+Q.", severity="information")
            return True

        if self._completion is None:
            return False

        if event.key == "down":
            self._completion = self._completion.move(1)
            self._render_completions()
            return True
        if event.key == "up":
            self._completion = self._completion.move(-1)
            self._render_completions()
            return True
        if event.key == "tab":
            self._accept_completion()
            return True
        return False

    def _refresh_completions(self) -> None:
        text = self.query_one("#prompt", PromptInput).text
        prev_idx = self._completion.selected_index if self._completion is not None else 0
        self._completion = build_completion_state(text, previous_index=prev_idx)
        self._render_completions()

    def _render_completions(self) -> None:
        widget = self.query_one("#autocomplete", Static)
        if self._completion is None:
            widget.remove_class("-visible")
            widget.update("")
            return
        widget.add_class("-visible")
        widget.update(render_completion_suggestions(self._completion, theme=self._theme_obj))

    def _accept_completion(self) -> None:
        if self._completion is None or self._completion.selected is None:
            return
        prompt = self.query_one("#prompt", PromptInput)
        prompt.text = self._completion.selected.value
        prompt.move_cursor((0, len(prompt.text)))
        self._completion = None
        self._render_completions()

    def _refresh_all(self, *, follow_tail: bool = True) -> None:
        self.query_one("#transcript", TranscriptView).render_state(
            self.state,
            self.session,
            theme=self._theme_obj,
            follow_tail=follow_tail,
        )
        self._refresh_chrome()

    def _refresh_chrome(self) -> None:
        self.query_one("#sidebar", SessionSidebar).update_from_session(
            self.session,
            theme=self._theme_obj,
            running=self.state.running,
            activity_label=self.state.activity_label,
            frame=self._activity_frame,
            show_tool_results=self.state.show_tool_results,
        )
        self.query_one("#compact-session-info", CompactSessionInfo).update_from_session(
            self.session,
            theme=self._theme_obj,
            running=self.state.running,
            activity_label=self.state.activity_label,
            frame=self._activity_frame,
        )

    def _start_activity_timer(self) -> None:
        if self._activity_timer is None:
            self._activity_timer = self.set_interval(
                ACTIVITY_TICK_SECONDS,
                self._tick_activity,
            )

    def _stop_activity_timer(self) -> None:
        if self._activity_timer is not None:
            self._activity_timer.stop()
            self._activity_timer = None

    def _tick_activity(self) -> None:
        if not self.state.running:
            self._stop_activity_timer()
            self._refresh_chrome()
            return
        self._activity_frame += 1
        self._refresh_chrome()

    def _set_theme(self, name: str) -> None:
        self._theme_obj = get_tui_theme(name)
        self.theme = self._theme_obj.name
        self._refresh_all(follow_tail=False)
        self._render_completions()

    async def action_submit_prompt(self) -> None:
        prompt = self.query_one("#prompt", PromptInput)
        text = prompt.text.strip()
        if not text:
            return
        if self._active_task is not None and not self._active_task.done():
            self.notify(
                "Agent is still running. Press Escape or Ctrl+C to cancel.",
                severity="warning",
            )
            return
        prompt.text = ""
        self._completion = None
        self._render_completions()
        self._start_turn(text)

    def _start_turn(self, raw_input: str) -> None:
        self._active_task = asyncio.create_task(self._process_input(raw_input))

    async def _process_input(self, raw_input: str) -> None:
        if await self._handle_local_command(raw_input):
            return

        async def on_event(event: AgentEvent) -> None:
            self.adapter.apply(event)
            self._refresh_all()

        context = CommandContext(
            session=self.session,
            manager=self.manager,
            on_event=on_event,
            provider_runtime=self.provider_runtime,
        )

        self.state.running = True
        self.state.activity_label = "Thinking"
        self._start_activity_timer()
        self._refresh_chrome()

        try:
            result = await dispatch_input(raw_input, context)
            if not result.handled and result.prompt is not None:
                stream = self.session.prompt(result.prompt)
                async with closing_async_iterator(stream):
                    async for event in stream:
                        await on_event(event)
                return

            if result.configuration_requested:
                self.state.add_item(
                    "status",
                    "Interactive /config uses terminal secret prompts. "
                    "Please run `minitau` (CLI mode) to configure API keys, "
                    "or use `/provider <name>` to switch configured providers.",
                    badge="CONFIG",
                )
            elif result.error is not None:
                self.state.add_item("error", result.error, badge="CMD")
            elif result.message is not None:
                self.state.add_item("status", result.message, badge="INFO")
                if raw_input.strip().lower().startswith(("/new", "/resume", "/branch")):
                    self._reload_from_session()
            if result.exit_requested:
                self.exit()
        except asyncio.CancelledError:
            self.state.add_item("status", "Operation cancelled.", badge="CANCEL")
        except Exception as exc:  # noqa: BLE001
            self.state.add_item("error", str(exc), badge="ERROR")
        finally:
            self.state.running = False
            self.state.activity_label = "Idle"
            self._stop_activity_timer()
            self.adapter.set_defer_final_text(
                bool(getattr(self.session, "verification_enabled", False))
            )
            self._refresh_all()

    async def _handle_local_command(self, raw_input: str) -> bool:
        stripped = raw_input.strip()
        if not stripped.startswith("/") or stripped.startswith("//"):
            return False
        parts = stripped[1:].split(maxsplit=1)
        name = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if name == "clear":
            self.action_clear_view()
            return True
        if name == "sidebar":
            self.action_toggle_sidebar()
            return True
        if name == "tools":
            explicit = _parse_bool_arg(arg)
            self._toggle_control("tools", explicit=explicit)
            return True
        if name in {"guard", "verify"}:
            explicit = _parse_bool_arg(arg)
            self._toggle_control(name, explicit=explicit)
            return True
        if name == "toggle":
            tokens = arg.split()
            if not tokens:
                self.state.add_item(
                    "error",
                    "Usage: /toggle <guard|memory|verify|tools> [on|off]",
                    badge="CMD",
                )
                self._refresh_all()
                return True
            explicit = _parse_bool_arg(tokens[1]) if len(tokens) > 1 else None
            self._toggle_control(tokens[0], explicit=explicit)
            return True
        if name == "theme":
            if not arg:
                self.action_cycle_theme()
            elif arg in BUILTIN_TUI_THEME_NAMES:
                self._set_theme(arg)
                self.notify(f"Theme set to {arg}", severity="information")
            else:
                names = ", ".join(BUILTIN_TUI_THEME_NAMES)
                self.state.add_item(
                    "error",
                    f"Unknown theme {arg!r}. Available: {names}",
                    badge="THEME",
                )
                self._refresh_all()
            return True
        if name == "tree" and not arg:
            try:
                choices = await self.session.tree_choices()
            except (RuntimeError, ValueError, OSError) as exc:
                self.state.add_item("error", str(exc), badge="TREE")
                self._refresh_all()
                return True
            if not choices:
                self.state.add_item("status", "No safe branch points yet.", badge="TREE")
                self._refresh_all()
                return True
            self.push_screen(TreePickerScreen(choices), self._on_branch_selected)
            return True
        return False

    def _reload_from_session(self) -> None:
        self.state.clear()
        if self.session.messages:
            self.state.load_messages(self.session.messages)

    def _on_branch_selected(self, entry_id: str | None) -> None:
        if entry_id is not None:
            self._start_turn(f"/branch {entry_id}")

    def action_toggle_tool_results(self) -> None:
        expanded = self.state.toggle_tool_results()
        label = "expanded" if expanded else "collapsed"
        self.notify(f"Tool output {label}", severity="information")
        self._refresh_all(follow_tail=False)

    def action_toggle_sidebar(self) -> None:
        self._sidebar_manual_hidden = not self._sidebar_manual_hidden
        self._apply_responsive_sidebar(self.size.width)
        self._refresh_chrome()

    def action_cycle_theme(self) -> None:
        next_name = next_tui_theme_name(self._theme_obj.name)
        self._set_theme(next_name)
        self.notify(f"Theme: {next_name}", severity="information")

    def action_clear_view(self) -> None:
        self.state.clear()
        self._refresh_all(follow_tail=False)

    def action_cancel_or_close(self) -> None:
        if self._completion is not None:
            self._completion = None
            self._render_completions()
            return
        if self._active_task is not None and not self._active_task.done():
            self.session.cancel()
            self.notify("Cancelling current run…", severity="warning")

    def action_open_command_palette(self) -> None:
        self.push_screen(CommandPaletteScreen(all_command_specs()), self._on_palette_choice)

    def _on_palette_choice(self, value: str | None) -> None:
        if not value:
            return
        prompt = self.query_one("#prompt", PromptInput)
        prompt.text = value
        prompt.move_cursor((0, len(value)))
        prompt.focus()
        quick_commands = {
            "/help",
            "/status",
            "/sessions",
            "/tree",
            "/clear",
            "/sidebar",
            "/tools",
            "/theme",
        }
        if value in quick_commands:
            prompt.text = ""
            self._start_turn(value)

    def action_open_session_picker(self) -> None:
        asyncio.create_task(self._show_session_picker())

    async def _show_session_picker(self) -> None:
        summaries = tuple(
            await self.manager.list_sessions(current_session_id=self.session.session_id)
        )
        if not summaries:
            self.notify("No saved sessions found.", severity="information")
            return
        self.push_screen(SessionPickerScreen(summaries), self._on_session_picked)

    def _on_session_picked(self, session_id: str | None) -> None:
        if session_id and session_id != self.session.session_id:
            self._start_turn(f"/resume {session_id}")


def _parse_bool_arg(raw: str) -> bool | None:
    token = raw.strip().lower()
    if token in {"on", "true", "1", "enable", "enabled"}:
        return True
    if token in {"off", "false", "0", "disable", "disabled"}:
        return False
    return None


async def run_tui_app(
    session: CodingSession,
    manager: SessionManager,
    *,
    provider_runtime: ProviderRuntime | None = None,
    initial_prompt: str | None = None,
    theme_name: str = "minitau-dark",
) -> None:
    """Launch MiniTau's interactive Textual TUI."""
    app: Any = MiniTauTuiApp(
        session,
        manager,
        provider_runtime=provider_runtime,
        initial_prompt=initial_prompt,
        theme_name=theme_name,
    )
    await app.run_async()
