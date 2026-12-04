"""Data structures shared by the council TUI and its engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

DEFAULT_MODEL = "opencode/hy4-flash-free"


class TurnStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"


@dataclass
class Member:
    """A council participant. `system` is the persona used in the prompt."""

    id: str
    name: str
    role: str
    focus: str
    color: str
    glyph: str
    system: str = ""
    is_chair: bool = False


@dataclass
class Turn:
    number: int
    round_index: int
    member: Member
    text: str = ""
    status: TurnStatus = TurnStatus.PENDING
    elapsed: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None

    @property
    def speaker(self) -> str:
        return self.member.name


@dataclass
class CouncilConfig:
    task: str
    model: str = DEFAULT_MODEL
    rounds: int = 2
    members: list[Member] = field(default_factory=list)
    chair: Member | None = None
    attachments: list[str] = field(default_factory=list)
    output_dir: Path = field(default_factory=lambda: Path("council-output"))
    max_context_chars: int = 80_000
    timeout: float = 900.0
    retries: int = 1
    retry_delay: float = 2.0

    def __post_init__(self) -> None:
        if not self.task.strip():
            raise ValueError("Task cannot be empty")
        if not self.members:
            raise ValueError("At least one council member is required")
        if self.chair is None:
            raise ValueError("A chair is required")
        if self.rounds < 1:
            raise ValueError("At least one round is required")

    @property
    def total_turns(self) -> int:
        return len(self.members) * self.rounds + 1  # + chair
