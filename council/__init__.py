"""Council: a multi-agent design deliberation TUI driven by the OpenCode CLI."""

from .models import CouncilConfig, Member, Turn
from .engine import CouncilEngine, EngineEvent

__all__ = ["CouncilConfig", "Member", "Turn", "CouncilEngine", "EngineEvent"]
__version__ = "0.1.0"
