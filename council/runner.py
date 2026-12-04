"""Inline, non-interactive wrapper around `opencode run`.

Every council turn is a separate `opencode run` invocation whose prompt is
passed inline as the message argument. Output is NDJSON (`--format json`), so
we can stream text deltas and collect token accounting as they arrive.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Awaitable

from .models import DEFAULT_MODEL

LogHook = Callable[[str], None]
DeltaHook = Callable[[str], None]


class RunnerError(Exception):
    """A single `opencode run` invocation failed."""


@dataclass
class AskResult:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    elapsed: float = 0.0


def available_models() -> list[str]:
    """Return models from the CLI, with the known-working ones first."""
    try:
        proc = subprocess.run(
            ["opencode", "models"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        models = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError):
        models = []
    preferred = [m for m in models if m.startswith("opencode/")]
    rest = [m for m in models if not m.startswith("opencode/")]
    ordered = preferred + rest
    return ordered or [DEFAULT_MODEL]


class OpencodeRunner:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        timeout: float = 900.0,
        title: str = "Council session",
        on_log: LogHook | None = None,
    ) -> None:
        self.model = model
        self.timeout = timeout
        self.title = title
        self.on_log = on_log or (lambda _msg: None)
        self._proc: asyncio.subprocess.Process | None = None
        self._cancelled = False

    async def ask(
        self,
        prompt: str,
        on_delta: DeltaHook | None = None,
        on_status: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> AskResult:
        del on_status  # reserved for future progress events
        self._cancelled = False
        cmd = [
            "opencode",
            "run",
            "-m",
            self.model,
            "--format",
            "json",
            "--archived",
            "--title",
            self.title,
            prompt,
        ]
        self.on_log(f"$ {' '.join(cmd[:9])} <prompt: {len(prompt)} chars>")
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise RunnerError(f"could not start opencode: {exc}") from exc

        self._proc = proc
        stderr_task = asyncio.create_task(proc.stderr.read()) if proc.stderr else None

        chunks: list[str] = []
        tokens_in = 0
        tokens_out = 0
        errors: list[str] = []

        async def consume() -> None:
            nonlocal tokens_in, tokens_out
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                raw = line.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    self.on_log(raw)
                    continue
                kind = event.get("type")
                part = event.get("part") or {}
                if kind == "text":
                    delta = part.get("text", "")
                    if delta:
                        chunks.append(delta)
                        if on_delta:
                            on_delta(delta)
                elif kind == "step_finish":
                    tokens = part.get("tokens") or {}
                    tokens_in += int(tokens.get("input") or 0)
                    tokens_out += int(tokens.get("output") or 0)
                elif kind == "error":
                    err = event.get("error") or {}
                    msg = err.get("message") or json.dumps(err)
                    errors.append(str(msg))
                self.on_log(raw[:400])

        try:
            await asyncio.wait_for(consume(), timeout=self.timeout)
            code = await proc.wait()
        except asyncio.TimeoutError as exc:
            await self.cancel()
            raise RunnerError(f"timed out after {self.timeout:g}s") from exc
        finally:
            self._proc = None

        stderr = ""
        if stderr_task is not None:
            stderr = (await stderr_task).decode("utf-8", errors="replace").strip()

        if self._cancelled:
            raise RunnerError("cancelled by user")
        if errors:
            raise RunnerError(errors[0])
        if code != 0:
            detail = stderr.splitlines()[-1] if stderr else f"exit code {code}"
            raise RunnerError(detail)

        return AskResult(
            text="".join(chunks).strip(),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            elapsed=time.monotonic() - started,
        )

    async def cancel(self) -> None:
        self._cancelled = True
        proc = self._proc
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except (asyncio.TimeoutError, ProcessLookupError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
