import asyncio
from pathlib import Path

import pytest

from council.engine import CouncilEngine, EngineEvent
from council.models import CouncilConfig
from council.personas import CHAIR, ARCHITECT, SKEPTIC
from council.runner import AskResult, RunnerError


class FakeRunner:
    def __init__(self, *, huge: bool = False, hang: bool = False) -> None:
        self.huge = huge
        self.hang = hang
        self.cancelled = False
        self._cancel_event = asyncio.Event()
        self.prompts: list[str] = []

    async def ask(self, prompt, on_delta=None, on_status=None):
        self.prompts.append(prompt)
        if self.hang:
            await self._cancel_event.wait()
            raise RunnerError("cancelled")
        body = "x" * 200_000 if self.huge else "concrete proposal with numbers\n- 500k events/s\n"
        if "Chair of a technical design council" in prompt:
            body = "# Recommendation\n\nShip the partitioned design.\n\n## Architecture\n\nDetails."
        if "scribe" in prompt.lower():
            body = "- Decision: partition by tenant\n- Risk: hot tenant\n- QPS: 500k"
        if on_delta:
            for chunk in (body[:50], body[50:]):
                on_delta(chunk)
        return AskResult(body, tokens_in=10, tokens_out=20, elapsed=0.1)

    async def cancel(self):
        self.cancelled = True
        self._cancel_event.set()


def make_config(tmp_path: Path, **kwargs) -> CouncilConfig:
    defaults = dict(
        task="Design a 500k events/s ingestion pipeline",
        model="test/model",
        rounds=1,
        members=[ARCHITECT, SKEPTIC],
        chair=CHAIR,
        output_dir=tmp_path / "out",
    )
    defaults.update(kwargs)
    return CouncilConfig(**defaults)


@pytest.mark.asyncio
async def test_full_council_produces_files(tmp_path):
    events: list[EngineEvent] = []
    runner = FakeRunner()
    engine = CouncilEngine(make_config(tmp_path), runner, events.append)
    await engine.run()

    assert [t.status.value for t in engine.turns] == ["done", "done", "done"]
    assert engine.final_answer.startswith("# Recommendation")
    assert sum(e.kind == "delta" for e in events) >= 6
    assert any(e.kind == "complete" for e in events)
    assert len(engine.saved_files) == 2
    md = engine.saved_files[0].read_text()
    assert "500k events/s ingestion pipeline" in md
    assert engine.final_answer in md
    json_text = engine.saved_files[1].read_text()
    assert '"final_answer"' in json_text


@pytest.mark.asyncio
async def test_context_compaction(tmp_path):
    events: list[EngineEvent] = []
    runner = FakeRunner(huge=True)
    cfg = make_config(tmp_path, rounds=2, max_context_chars=1000)
    engine = CouncilEngine(cfg, runner, events.append)
    await engine.run()

    assert any(e.kind == "compacted" for e in events)
    assert "partition by tenant" in engine.memory
    assert engine.final_answer


@pytest.mark.asyncio
async def test_stop_cancels_runner(tmp_path):
    events: list[EngineEvent] = []
    runner = FakeRunner(hang=True)
    engine = CouncilEngine(make_config(tmp_path), runner, events.append)
    task = asyncio.create_task(engine.run())
    await asyncio.sleep(0.05)
    engine.stop()
    await asyncio.wait_for(task, timeout=2)

    assert runner.cancelled
    assert any(e.kind == "stopped" for e in events)
