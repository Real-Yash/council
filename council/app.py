"""A full-screen Textual TUI for the deliberation council."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Checkbox,
    Footer,
    Header,
    Input,
    Label,
    Markdown,
    ProgressBar,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from .engine import CouncilEngine, EngineEvent
from .models import CouncilConfig, Member, Turn, TurnStatus
from .personas import ALL_MEMBERS, CHAIR, DEFAULT_PRESET, PRESETS, members_for
from .runner import OpencodeRunner, available_models

if TYPE_CHECKING:
    pass

RunnerFactory = Callable[[CouncilConfig], OpencodeRunner]


class EngineMessage(Message):
    """Bridge from the engine worker into the Textual message loop."""

    def __init__(self, event: EngineEvent) -> None:
        self.event = event
        super().__init__()


class MemberCard(Static):
    """One participant with a live status line."""

    def __init__(self, member: Member, **kwargs) -> None:
        super().__init__(**kwargs)
        self.member = member
        self.state = "idle"
        self.detail = ""

    def set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        self.detail = detail
        self.set_class(state == "running", "active")
        self.set_class(state == "done", "done")
        self.set_class(state == "error", "error")
        self.refresh()

    def render(self) -> Text:
        glyph = {"idle": "○", "running": "◉", "done": "✓", "error": "!"}.get(self.state, "○")
        style = {
            "idle": "dim",
            "running": "bold yellow",
            "done": "bold green",
            "error": "bold red",
        }.get(self.state, "dim")
        text = Text()
        text.append(f"{glyph} ", style=style)
        text.append(f"{self.member.glyph}  {self.member.name}\n", style=f"bold {self.member.color}")
        text.append(f"   {self.member.role}\n", style="dim")
        text.append(f"   {self.detail or self.state}", style=style if self.state != "idle" else "dim")
        return text


class TaskScreen(ModalScreen[CouncilConfig | None]):
    """Startup modal: describe the problem and configure the council."""

    CSS = """
    TaskScreen { align: center middle; }
    .task-box {
        width: 88%; height: 88%;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    .modal-title { text-style: bold; color: $accent; height: 2; }
    .hint { color: $text-muted; height: 2; }
    #task-input { height: 1fr; border: round $primary; }
    .row { height: 3; align: center middle; }
    .field-label { width: 14; color: $accent; }
    Select { width: 1fr; }
    Input { width: 1fr; }
    .members-row { height: 3; }
    .members-row Checkbox { width: 1fr; }
    .buttons-row { height: 3; align: center middle; }
    Button { margin: 0 1; }
    """

    def __init__(
        self,
        models: list[str],
        prefs: dict | None = None,
    ) -> None:
        super().__init__()
        self.models = models
        self.prefs = prefs or {}

    def compose(self) -> ComposeResult:
        prefs = self.prefs
        default_model = prefs.get("model") or (self.models[0] if self.models else "")
        model_choices = list(self.models)
        if default_model and default_model not in model_choices:
            model_choices.insert(0, default_model)
        model_options = [(m, m) for m in model_choices]
        with Vertical(classes="task-box"):
            yield Static("[b]Convene the council[/b]", classes="modal-title")
            yield Static(
                "Give it a hard, concrete software / system-design problem. "
                "More context produces a better debate.",
                classes="hint",
            )
            yield TextArea(prefs.get("task", ""), id="task-input")
            with Horizontal(classes="row"):
                yield Label("Model", classes="field-label")
                yield Select(
                    model_options,
                    value=default_model if default_model in self.models else Select.NULL,
                    allow_blank=False,
                    id="model-select",
                )
                yield Label("Rounds", classes="field-label")
                yield Input(str(prefs.get("rounds", 2)), type="integer", id="rounds-input")
            with Horizontal(classes="row"):
                yield Label("Timeout min", classes="field-label")
                yield Input(str(prefs.get("timeout_min", 15)), type="integer", id="timeout-input")
                yield Label("Attachments", classes="field-label")
                yield Input(
                    ", ".join(prefs.get("attachments", [])),
                    placeholder="optional: path/to/design.py, path/to/spec.md",
                    id="attach-input",
                )
            yield Static("[b]Council members[/b]", classes="field-label")
            raw_selected = prefs.get("members")
            if not raw_selected:
                selected_ids = set(PRESETS[DEFAULT_PRESET])
            elif isinstance(raw_selected[0], Member):
                selected_ids = {m.id for m in raw_selected}
            else:
                selected_ids = set(raw_selected)
            with Horizontal(classes="members-row"):
                for member in ALL_MEMBERS.values():
                    yield Checkbox(
                        member.name,
                        value=member.id in selected_ids,
                        id=f"pick-{member.id}",
                    )
            with Horizontal(classes="buttons-row"):
                yield Button("Convene council", variant="success", id="start-btn")
                yield Button("Cancel", id="cancel-btn")

    @on(Button.Pressed, "#start-btn")
    def _start(self) -> None:
        task = self.query_one("#task-input", TextArea).text.strip()
        if not task:
            self.app.notify("Describe the problem first.", severity="warning")
            return
        try:
            rounds = max(1, int(self.query_one("#rounds-input", Input).value or "2"))
            timeout_min = max(1, int(self.query_one("#timeout-input", Input).value or "15"))
        except ValueError:
            self.app.notify("Rounds and timeout must be numbers.", severity="error")
            return
        model = self.query_one("#model-select", Select).value
        if model is Select.NULL:
            self.app.notify("Pick a model.", severity="warning")
            return
        ids = [
            member_id
            for member_id in ALL_MEMBERS
            if self.query_one(f"#pick-{member_id}", Checkbox).value
        ]
        selected = members_for(ids)
        attachments = [
            p.strip()
            for p in self.query_one("#attach-input", Input).value.split(",")
            if p.strip()
        ]
        try:
            config = CouncilConfig(
                task=task,
                model=str(model),
                rounds=rounds,
                members=selected,
                chair=CHAIR,
                attachments=attachments,
                output_dir=Path(self.prefs.get("output_dir", "council-output")),
                timeout=float(timeout_min * 60),
            )
        except ValueError as exc:
            self.app.notify(str(exc), severity="error")
            return
        self.dismiss(config)

    @on(Button.Pressed, "#cancel-btn")
    def _cancel(self) -> None:
        self.dismiss(None)

    def on_key(self, event) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)


class HelpScreen(ModalScreen[None]):
    CSS = """
    HelpScreen { align: center middle; }
    .help-box {
        width: 70%; height: auto;
        border: round $accent; background: $surface; padding: 1 2;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(classes="help-box"):
            yield Static("[b]Council — key bindings[/b]")
            yield Static("ctrl+n  New council / configure")
            yield Static("space   Pause or resume deliberation")
            yield Static("ctrl+c  Stop the current council")
            yield Static("ctrl+s  Save transcript and answer")
            yield Static("ctrl+o  Open the output folder")
            yield Static("f1      This help")
            yield Static("ctrl+q  Quit")
            yield Static("\n[dim]Press escape to close.[/dim]")

    def on_key(self, event) -> None:
        event.stop()
        self.dismiss(None)


class CouncilApp(App[None]):
    CSS = """
    App { background: $surface; }
    #status { height: 1; background: $boost; color: $text; padding: 0 1; }
    #workbench { height: 1fr; }
    #sidebar {
        width: 32; background: $panel;
        border-right: solid $accent; padding: 0 1;
    }
    #main { width: 1fr; padding: 0 1; }
    .panel-title { text-style: bold; color: $accent; height: 1; margin-top: 1; }
    .brief-panel {
        height: 7; border: round $primary; background: $panel;
        padding: 0 1; color: $text-muted;
    }
    #transcript { height: 1fr; }
    .history { height: 1fr; border: round $primary; background: $surface; padding: 0 1; }
    .live-label { height: 1; color: $warning; text-style: bold; }
    .live { height: 10; border: round $warning; padding: 0 1; }
    .tabs { height: 38%; }
    #progress { height: 1; }
    MemberCard {
        height: 4; border: round $primary; background: $panel;
        padding: 0 1; margin-bottom: 1;
    }
    MemberCard.active { border: round $warning; background: $boost; }
    MemberCard.done { border: round $success; }
    MemberCard.error { border: round $error; }
    """

    BINDINGS = [
        Binding("ctrl+n", "new_council", "New", show=True),
        Binding("space", "toggle_pause", "Pause", show=True),
        Binding("ctrl+c", "stop", "Stop", show=True),
        Binding("ctrl+s", "save", "Save", show=True),
        Binding("ctrl+o", "open_output", "Output", show=True),
        Binding("f1", "help", "Help", show=True),
        Binding("ctrl+q", "quit", "Quit", show=True),
    ]

    def __init__(
        self,
        prefs: dict | None = None,
        initial_config: CouncilConfig | None = None,
        runner_factory: RunnerFactory | None = None,
    ) -> None:
        super().__init__()
        self.prefs = prefs or {}
        self.initial_config = initial_config
        self.runner_factory: RunnerFactory = runner_factory or (
            lambda cfg: OpencodeRunner(
                model=cfg.model,
                timeout=cfg.timeout,
                title=f"Council: {cfg.task[:40]}",
            )
        )
        self.models = available_models()
        self.config: CouncilConfig | None = None
        self.engine: CouncilEngine | None = None
        self._live_turn: Turn | None = None
        self._live_text = ""
        self._started = 0.0
        self._status = "Ready"
        self._timer = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("Ready — press Ctrl+N to convene a council", id="status")
        with Horizontal(id="workbench"):
            with Vertical(id="sidebar"):
                yield Static("[b]COUNCIL[/b]", classes="panel-title")
                with VerticalScroll(id="members"):
                    pass
            with Vertical(id="main"):
                yield Static("[b]TASK BRIEF[/b]", classes="panel-title")
                yield Static("[dim]No task yet.[/dim]", id="brief", classes="brief-panel")
                yield Static("[b]LIVE DELIBERATION[/b]", classes="panel-title")
                with Vertical(id="transcript"):
                    yield RichLog(id="history", auto_scroll=True, wrap=True, markup=True)
                    yield Static("[dim]Waiting for the council...[/dim]", id="live-label")
                    yield RichLog(id="live", auto_scroll=True, wrap=True, markup=True)
                with TabbedContent(id="tabs", classes="tabs"):
                    with TabPane("Final Answer", id="final-pane"):
                        yield Markdown(id="final-md")
                    with TabPane("Raw Log", id="log-pane"):
                        yield RichLog(id="raw-log", auto_scroll=True, wrap=True, markup=True)
                    with TabPane("Output Files", id="files-pane"):
                        yield Static("[dim]Nothing saved yet.[/dim]", id="files-info")
        yield ProgressBar(id="progress", total=100, show_eta=False)
        yield Footer()

    async def on_mount(self) -> None:
        self.title = "Council"
        self.sub_title = "multi-agent design deliberation"
        self._timer = self.set_interval(0.5, self._tick)
        if self.initial_config is not None:
            await self.start(self.initial_config)
        else:
            self.push_screen(TaskScreen(self.models, self.prefs), self._on_task_result)

    def _on_task_result(self, config: CouncilConfig | None) -> None:
        if config is not None:
            self.call_later(self.start, config)
        elif self.engine is None:
            self.exit()

    async def start(self, config: CouncilConfig) -> None:
        self.config = config
        self._live_turn = None
        self._live_text = ""
        self._status = "Convening"
        self._started = time.monotonic()
        self.query_one("#history", RichLog).clear()
        self.query_one("#live", RichLog).clear()
        self.query_one("#raw-log", RichLog).clear()
        self.query_one("#final-md", Markdown).update(
            "_The final answer will appear here when the chair finishes._"
        )
        self.query_one("#files-info", Static).update("[dim]Nothing saved yet.[/dim]")
        brief = config.task.strip()
        self.query_one("#brief", Static).update(
            Text((brief[:1200] + ("…" if len(brief) > 1200 else "")), style="white")
        )
        container = self.query_one("#members", VerticalScroll)
        for member in [*config.members, config.chair]:
            card = MemberCard(member, id=f"member-{member.id}")
            await container.mount(card)
        self._status = "Deliberating"
        runner = self.runner_factory(config)
        self.engine = CouncilEngine(
            config,
            runner,
            lambda event: self.post_message(EngineMessage(event)),
        )
        self.run_worker(
            self.engine.run(),
            exclusive=True,
            group="council",
            name="council",
            exit_on_error=False,
        )

    @on(EngineMessage)
    def _on_engine_event(self, message: EngineMessage) -> None:
        event = message.event
        kind = event.kind
        if kind == "stage":
            self._status = event.message
        elif kind == "brief":
            pass
        elif kind == "log":
            self.query_one("#raw-log", RichLog).write(event.message)
        elif kind == "turn_start":
            self._on_turn_start(event.turn)
        elif kind == "delta":
            self._live_text += event.text
            self._render_live()
        elif kind == "turn_done":
            self._on_turn_done(event.turn, event.text)
        elif kind == "turn_error":
            self._on_turn_error(event.turn)
        elif kind == "retry":
            self._status = "Retrying"
            self.query_one("#raw-log", RichLog).write(Text(event.message, style="yellow"))
        elif kind == "compacted":
            self.query_one("#raw-log", RichLog).write(
                Text(f"Memory compacted: {event.message}", style="cyan")
            )
        elif kind == "complete":
            self._show_final(event.text, event.data.get("files", []))
        elif kind == "stopped":
            self._status = "Stopped"
            self.notify(event.message, severity="warning")

    def _on_turn_start(self, turn: Turn | None) -> None:
        if turn is None:
            return
        self._live_turn = turn
        self._live_text = ""
        if turn.member.is_chair:
            self._status = "Chair synthesizing final answer"
        else:
            self._status = f"{turn.member.name} — round {turn.round_index + 1}"
        card = self.query_one(f"#member-{turn.member.id}", MemberCard)
        card.set_state("running", "thinking…")
        self._render_live()
        self._refresh_status()

    def _render_live(self) -> None:
        turn = self._live_turn
        if turn is None:
            return
        label = self.query_one("#live-label", Static)
        label.update(
            Text.assemble(
                (f"◉ {turn.member.name} ", "bold yellow"),
                (f"· round {turn.round_index + 1} · ", "dim"),
                (f"{time.monotonic() - self._started:.0f}s elapsed", "dim"),
            )
        )
        view = self.query_one("#live", RichLog)
        view.clear()
        body = Text()
        body.append(f"{turn.member.glyph} {turn.member.name} — {turn.member.role}\n", style=f"bold {turn.member.color}")
        body.append(self._live_text or "Waiting for tokens…", style="white")
        view.write(body)

    def _on_turn_done(self, turn: Turn | None, text: str) -> None:
        if turn is None:
            return
        history = self.query_one("#history", RichLog)
        body = Text()
        body.append(
            f"\n─── {turn.member.glyph} {turn.member.name} "
            f"(round {turn.round_index + 1}) · {turn.elapsed:.1f}s "
            f"· {turn.tokens_in}+{turn.tokens_out} tok ───\n",
            style=f"bold {turn.member.color}",
        )
        self._append_markdown(body, text, turn.member.color)
        history.write(body)
        self.query_one("#live", RichLog).clear()
        self.query_one("#live-label", Static).update("[dim]Waiting for next speaker…[/dim]")
        self.query_one(f"#member-{turn.member.id}", MemberCard).set_state(
            "done", f"{turn.elapsed:.0f}s · {turn.tokens_in + turn.tokens_out} tok"
        )
        self._live_turn = None
        self._live_text = ""
        self._refresh_status()

    @staticmethod
    def _append_markdown(body: Text, text: str, color: str) -> None:
        """Lightweight markdown styling for transcript lines."""
        for line in text.splitlines():
            if line.startswith("### "):
                body.append(line[4:] + "\n", style=f"bold {color}")
            elif line.startswith("## "):
                body.append(line[3:] + "\n", style=f"bold {color}")
            elif line.startswith("# "):
                body.append(line[2:] + "\n", style=f"bold underline {color}")
            elif line.startswith("- "):
                body.append("  • " + line[2:] + "\n", style="white")
            else:
                body.append(line + "\n", style="white")

    def _on_turn_error(self, turn: Turn | None) -> None:
        if turn is None:
            return
        self.query_one(f"#member-{turn.member.id}", MemberCard).set_state(
            "error", (turn.error or "failed")[:60]
        )
        self.query_one("#raw-log", RichLog).write(
            Text(f"{turn.member.name}: {turn.error}", style="red")
        )
        self._live_turn = None
        self._live_text = ""
        self.query_one("#live", RichLog).clear()

    def _show_final(self, answer: str, files: list[str]) -> None:
        self.query_one("#final-md", Markdown).update(answer)
        self.query_one("#files-info", Static).update(
            "\n".join(f"- `{f}`" for f in files) or "[dim]Not saved.[/dim]"
        )
        tabs = self.query_one("#tabs", TabbedContent)
        tabs.active = "final-pane"
        self._status = "Complete"
        self._refresh_status()
        self.bell()
        self.notify("Final answer ready.", severity="information")

    def _tick(self) -> None:
        self._refresh_status()
        if self._live_turn is not None:
            self._render_live()

    def _refresh_status(self) -> None:
        if self.engine is None:
            return
        elapsed = time.monotonic() - self._started
        done = sum(1 for t in self.engine.turns if t.status is TurnStatus.DONE)
        total = self.config.total_turns if self.config else 1
        state = "PAUSED" if self.engine.paused else self._status
        self.query_one("#status", Static).update(
            Text.assemble(
                (f" {self.config.model if self.config else ''}", "bold cyan"),
                ("  |  ", "dim"),
                (f"turn {done}/{total}", "white"),
                ("  |  ", "dim"),
                (f"{elapsed:.0f}s", "white"),
                ("  |  ", "dim"),
                (state, "bold yellow" if self.engine.paused else "white"),
            )
        )
        self.query_one("#progress", ProgressBar).progress = min(100, int(done / total * 100))

    def action_new_council(self) -> None:
        if self.engine is not None and not self.engine.stopped:
            self.engine.stop()
            self._status = "Stopped"
        self.push_screen(TaskScreen(self.models, self.prefs), self._on_task_result)

    def action_toggle_pause(self) -> None:
        if self.engine is None or self.engine.stopped:
            return
        paused = self.engine.toggle_pause()
        self._status = "Paused" if paused else "Deliberating"
        self.notify("Paused" if paused else "Resumed")

    def action_stop(self) -> None:
        if self.engine is None or self.engine.stopped:
            return
        self.engine.stop()
        self._status = "Stopping…"
        self.notify("Stopping the council…", severity="warning")

    def action_save(self) -> None:
        if self.engine is None or not self.engine.final_answer:
            self.notify("No final answer to save yet.", severity="warning")
            return
        files = self.engine.save()
        self.query_one("#files-info", Static).update("\n".join(f"- `{f}`" for f in files))
        self.notify(f"Saved {len(files)} files", severity="information")

    def action_open_output(self) -> None:
        if self.config is None:
            self.notify("No output folder yet.", severity="warning")
            return
        import subprocess

        folder = Path(self.config.output_dir).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["xdg-open", str(folder)])
        except OSError as exc:
            self.notify(f"Could not open folder: {exc}", severity="error")

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_quit(self) -> None:
        if self.engine is not None and not self.engine.stopped:
            self.engine.stop()
        self.exit()
