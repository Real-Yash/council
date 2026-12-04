import pytest

from council.app import CouncilApp
from council.models import CouncilConfig
from council.personas import ARCHITECT, CHAIR
from council.runner import AskResult


class FakeRunner:
    async def ask(self, prompt, on_delta=None, on_status=None):
        if "Chair of a technical design council" in prompt:
            text = "# Recommendation\n\nUse partitioned ingestion."
        else:
            text = "Proposal: partition by tenant."
        if on_delta:
            on_delta(text)
        return AskResult(text, tokens_in=3, tokens_out=5, elapsed=0.01)

    async def cancel(self):
        pass


@pytest.mark.asyncio
async def test_app_streams_and_shows_final_answer(tmp_path):
    cfg = CouncilConfig(
        task="Design a rate limiter for a public API",
        model="test/model",
        rounds=1,
        members=[ARCHITECT],
        chair=CHAIR,
        output_dir=tmp_path / "out",
    )
    app = CouncilApp(initial_config=cfg, runner_factory=lambda _c: FakeRunner())
    async with app.run_test(size=(140, 44)) as pilot:
        for _ in range(200):
            if app.engine and app.engine.final_answer:
                break
            await pilot.pause()
        assert app.engine is not None
        assert app.engine.final_answer.startswith("# Recommendation")
        assert len(app.engine.turns) == 2
        assert (tmp_path / "out").exists()
        await pilot.pause()
        assert app.query_one("#progress").progress == 100
        assert "Complete" in str(app.query_one("#status").content)


@pytest.mark.asyncio
async def test_task_screen_starts_council(tmp_path):
    app = CouncilApp(
        prefs={"output_dir": str(tmp_path / "out"), "model": "test/model"},
        runner_factory=lambda _c: FakeRunner(),
    )
    async with app.run_test(size=(140, 44)) as pilot:
        for _ in range(30):
            await pilot.pause()
            if len(app.screen_stack) > 1:
                break
        assert len(app.screen_stack) > 1
        app.screen.query_one("#task-input").load_text("Design an idempotent payments ledger")
        await pilot.click("#start-btn")
        for _ in range(200):
            if app.engine and app.engine.final_answer:
                break
            await pilot.pause()
        assert app.engine is not None
        assert "payments ledger" in app.engine.config.task
