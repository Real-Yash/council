"""Deliberation orchestration: round-robin council, context compaction, chair."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .models import CouncilConfig, Member, Turn, TurnStatus
from .personas import CHAIR_SYSTEM, SCRIBE
from .runner import AskResult, OpencodeRunner, RunnerError

Emit = Callable[["EngineEvent"], None]


@dataclass
class EngineEvent:
    kind: str
    turn: Turn | None = None
    text: str = ""
    message: str = ""
    data: dict = field(default_factory=dict)


def read_brief(config: CouncilConfig) -> str:
    """Build the problem brief, inlining any attached files."""
    parts = ["## Problem / task\n\n" + config.task.strip()]
    for raw in config.attachments:
        path = Path(raw).expanduser()
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            parts.append(f"## Attachment {path} (could not read: {exc})")
            continue
        if len(content) > 24_000:
            content = content[:24_000] + "\n... [truncated] ..."
        suffix = path.suffix.lstrip(".") or "text"
        parts.append(f"## Attachment: {path}\n\n```{suffix}\n{content}\n```")
    return "\n\n".join(parts)


def format_turn(turn: Turn, limit: int = 12_000) -> str:
    body = turn.text.strip()
    if len(body) > limit:
        body = body[:limit] + "\n... [truncated for context budget] ..."
    header = f"### {turn.member.name} — {turn.member.role} (round {turn.round_index + 1})"
    if turn.status is TurnStatus.ERROR:
        body = f"[This turn failed: {turn.error}]"
    return f"{header}\n\n{body}"


def member_prompt(brief: str, memory: str, transcript: str, member: Member, round_index: int, rounds: int) -> str:
    memory_block = f"\n## Distilled council memory (from earlier turns)\n{memory}\n" if memory.strip() else ""
    return (
        f"{member.system}\n\n"
        "---\n\n"
        f"{brief}\n"
        f"{memory_block}\n"
        f"## Deliberation so far\n\n{transcript or '(You are first to speak.)'}\n\n"
        f"---\n\n"
        f"Round {round_index + 1} of {rounds}. Speak now as {member.name}. "
        "Only output your own contribution in Markdown — no meta commentary."
    )


def chair_prompt(brief: str, memory: str, transcript: str) -> str:
    memory_block = f"\n## Distilled council memory\n{memory}\n" if memory.strip() else ""
    return (
        "You are the Chair producing the FINAL ANSWER. Do not ask for more input.\n\n"
        f"{CHAIR_SYSTEM}\n\n---\n\n{brief}\n{memory_block}\n"
        f"## Full council deliberation\n\n{transcript}\n\n---\n\n"
        "Write the final improved design now, following your required section structure."
    )


def scribe_prompt(memory: str, turns: list[Turn]) -> str:
    block = "\n\n".join(format_turn(t, limit=20_000) for t in turns)
    prior = f"## Previous memory\n{memory}\n\n" if memory.strip() else ""
    return (
        f"{SCRIBE.system}\n\n---\n\n{prior}"
        "## Discussion to compress\n\n"
        f"{block}\n\n---\n\nWrite the compressed briefing now."
    )


class CouncilEngine:
    def __init__(self, config: CouncilConfig, runner: OpencodeRunner, emit: Emit) -> None:
        self.config = config
        self.runner = runner
        self.emit = emit
        self.turns: list[Turn] = []
        self.memory = ""
        self.final_answer = ""
        self.brief = ""
        self.saved_files: list[Path] = []
        self._compacted_upto = 0
        self._stop = asyncio.Event()
        self._pause = asyncio.Event()
        self._turn_counter = 0

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def stop(self) -> None:
        self._stop.set()
        self._pause.clear()
        asyncio.create_task(self.runner.cancel())

    def toggle_pause(self) -> bool:
        if self._pause.is_set():
            self._pause.clear()
        else:
            self._pause.set()
        return self.paused

    async def _wait_while_paused(self) -> None:
        while self._pause.is_set() and not self._stop.is_set():
            await asyncio.sleep(0.15)

    def _transcript(self) -> str:
        recent = self.turns[self._compacted_upto :]
        return "\n\n".join(format_turn(t) for t in recent if t.text.strip())

    async def run(self) -> None:
        cfg = self.config
        self.emit(EngineEvent("stage", message="Reading brief"))
        self.brief = read_brief(cfg)
        self.emit(EngineEvent("brief", text=self.brief))
        self.emit(EngineEvent("stage", message="Council convened"))

        for round_index in range(cfg.rounds):
            for member in cfg.members:
                if self.stopped:
                    break
                await self._wait_while_paused()
                if self.stopped:
                    break
                await self._speak(member, round_index)

        if not self.stopped:
            await self._wait_while_paused()
            if not self.stopped:
                await self._speak(cfg.chair, cfg.rounds, is_chair=True)

        if not self.stopped and self.final_answer:
            self.emit(EngineEvent("stage", message="Saving output"))
            self.saved_files = self.save()
            self.emit(
                EngineEvent(
                    "complete",
                    text=self.final_answer,
                    data={"files": [str(p) for p in self.saved_files]},
                )
            )
        else:
            self.emit(EngineEvent("stopped", message="Council stopped before completion"))

    async def _speak(self, member: Member, round_index: int, is_chair: bool = False) -> None:
        self._turn_counter += 1
        turn = Turn(
            number=self._turn_counter,
            round_index=round_index,
            member=member,
            status=TurnStatus.RUNNING,
        )
        self.turns.append(turn)
        self.emit(EngineEvent("turn_start", turn=turn))

        transcript = self._transcript()
        prompt = (
            chair_prompt(self.brief, self.memory, transcript)
            if is_chair
            else member_prompt(
                self.brief, self.memory, transcript, member, round_index, self.config.rounds
            )
        )

        result = await self._ask_with_retry(turn, prompt)

        if result:
            turn.text = result.text
            turn.status = TurnStatus.DONE
            turn.elapsed = result.elapsed
            turn.tokens_in = result.tokens_in
            turn.tokens_out = result.tokens_out
            if is_chair:
                self.final_answer = result.text
            self.emit(EngineEvent("turn_done", turn=turn, text=result.text))
            if not is_chair:
                await self._maybe_compact()
        else:
            turn.status = TurnStatus.ERROR
            self.emit(EngineEvent("turn_error", turn=turn, message=turn.error or "failed"))

    async def _ask_with_retry(self, turn: Turn, prompt: str) -> AskResult | None:
        for attempt in range(self.config.retries + 1):
            if self.stopped:
                return None
            try:
                return await self.runner.ask(
                    prompt,
                    on_delta=lambda delta: self.emit(EngineEvent("delta", turn=turn, text=delta)),
                )
            except RunnerError as exc:
                if self.stopped:
                    return None
                if attempt >= self.config.retries:
                    turn.error = str(exc)
                    return None
                delay = self.config.retry_delay * (2**attempt)
                self.emit(
                    EngineEvent(
                        "retry",
                        turn=turn,
                        message=f"{exc} — retrying in {delay:g}s ({attempt + 1}/{self.config.retries})",
                    )
                )
                await self._sleep_interruptible(delay)
        return None

    async def _sleep_interruptible(self, delay: float) -> None:
        step = 0.1
        for _ in range(int(delay / step)):
            if self.stopped:
                return
            await asyncio.sleep(step)

    async def _maybe_compact(self) -> None:
        cfg = self.config
        if len(self._transcript()) <= cfg.max_context_chars:
            return
        if len(self.turns) - self._compacted_upto < 4:
            return
        to_compress = self.turns[self._compacted_upto : -2]
        if not to_compress:
            return
        self.emit(
            EngineEvent(
                "stage",
                message=f"Compacting {len(to_compress)} turns into council memory",
            )
        )
        try:
            result = await self.runner.ask(scribe_prompt(self.memory, to_compress))
        except RunnerError as exc:
            self.emit(EngineEvent("log", message=f"Compaction failed: {exc}"))
            return
        self.memory = (self.memory + "\n\n" + result.text).strip()[-20_000:]
        self._compacted_upto = len(self.turns) - 2
        self.emit(
            EngineEvent("compacted", message=f"Memory now {len(self.memory)} chars", data={"chars": len(self.memory)})
        )

    def render_markdown(self) -> str:
        cfg = self.config
        lines = [
            f"# Council report: {cfg.task.strip()[:120]}",
            "",
            f"- Model: `{cfg.model}`",
            f"- Rounds: {cfg.rounds}",
            f"- Council: {', '.join(m.name for m in cfg.members)}",
            f"- Chair: {cfg.chair.name}",
            f"- Generated: {datetime.now().isoformat(timespec='seconds')}",
            "",
            "## Problem / task",
            "",
            cfg.task.strip(),
            "",
        ]
        if cfg.attachments:
            lines += ["## Attachments", ""] + [f"- `{a}`" for a in cfg.attachments] + [""]
        if self.memory:
            lines += ["## Compacted council memory", "", self.memory, ""]
        lines += ["## Deliberation transcript", ""]
        for turn in self.turns:
            header = f"### {turn.member.name} — round {turn.round_index + 1}"
            if turn.status is TurnStatus.ERROR:
                lines += [header, "", f"*Failed: {turn.error}*", ""]
                continue
            lines += [
                header,
                "",
                turn.text or "*(no output)*",
                "",
                f"_{turn.elapsed:.1f}s · {turn.tokens_in} in / {turn.tokens_out} out tokens_",
                "",
            ]
        lines += ["# Final answer", "", self.final_answer or "*(not produced)*", ""]
        return "\n".join(lines)

    def save(self) -> list[Path]:
        cfg = self.config
        out = Path(cfg.output_dir).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", cfg.task[:60].lower()).strip("-") or "council"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = out / f"{slug}-{stamp}"
        md_path = base.with_suffix(".md")
        json_path = base.with_suffix(".json")
        md_path.write_text(self.render_markdown(), encoding="utf-8")
        json_path.write_text(
            json.dumps(
                {
                    "task": cfg.task,
                    "model": cfg.model,
                    "rounds": cfg.rounds,
                    "members": [m.id for m in cfg.members],
                    "final_answer": self.final_answer,
                    "memory": self.memory,
                    "turns": [
                        {
                            "number": t.number,
                            "round": t.round_index + 1,
                            "member": t.member.id,
                            "status": t.status.value,
                            "text": t.text,
                            "elapsed": t.elapsed,
                            "tokens_in": t.tokens_in,
                            "tokens_out": t.tokens_out,
                            "error": t.error,
                        }
                        for t in self.turns
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return [md_path, json_path]
