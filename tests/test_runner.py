import asyncio
import json

import pytest

from council.runner import OpencodeRunner


class FakeStream:
    def __init__(self, data: list[str]) -> None:
        self.data = list(data)

    async def readline(self) -> bytes:
        return self.data.pop(0).encode() if self.data else b""

    async def read(self) -> bytes:
        return b""


class FakeProcess:
    def __init__(self, events: list[dict], code: int = 0) -> None:
        lines = [json.dumps(e) for e in events]
        self.stdout = FakeStream(lines)
        self.stderr = FakeStream([])
        self.returncode = None
        self.code = code

    async def wait(self) -> int:
        self.returncode = self.code
        return self.code

    def terminate(self) -> None:
        self.returncode = 1

    async def kill(self) -> None:
        self.returncode = 1


def _event(kind: str, **part) -> dict:
    return {"type": kind, "part": part}


@pytest.mark.asyncio
async def test_runner_streams_text_and_counts_tokens(monkeypatch):
    events = [
        _event("step_start"),
        _event("text", text="HEL"),
        _event("text", text="LO"),
        _event("step_finish", tokens={"input": 5, "output": 3}),
    ]
    proc = FakeProcess(events)
    monkeypatch.setattr(
        "council.runner.asyncio.create_subprocess_exec",
        lambda *a, **k: asyncio.sleep(0, result=proc),
    )
    deltas: list[str] = []
    runner = OpencodeRunner("test/model", on_log=lambda _: None)
    result = await runner.ask("prompt", on_delta=deltas.append)

    assert result.text == "HELLO"
    assert result.tokens_in == 5
    assert result.tokens_out == 3
    assert "".join(deltas) == "HELLO"


@pytest.mark.asyncio
async def test_runner_reports_api_errors(monkeypatch):
    from council.runner import RunnerError

    events = [{"type": "error", "error": {"message": "api key expired"}}]
    proc = FakeProcess(events, code=1)
    monkeypatch.setattr(
        "council.runner.asyncio.create_subprocess_exec",
        lambda *a, **k: asyncio.sleep(0, result=proc),
    )
    runner = OpencodeRunner("test/model", on_log=lambda _: None)
    try:
        await runner.ask("prompt")
    except RunnerError as exc:
        assert "expired" in str(exc)
    else:
        raise AssertionError("expected RunnerError")
