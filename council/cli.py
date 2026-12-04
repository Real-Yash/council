"""Command-line entry point for the council TUI."""

from __future__ import annotations

import argparse
from pathlib import Path

from .app import CouncilApp
from .models import CouncilConfig
from .personas import CHAIR, ALL_MEMBERS, members_for

VERSION = "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="council",
        description="A TUI council of AI agents that deliberates on hard system-design problems.",
    )
    parser.add_argument("--version", action="version", version=f"council {VERSION}")
    parser.add_argument("--task", default="", help="Problem text. If given, the council starts immediately.")
    parser.add_argument("--model", default=None, help="Model id passed to `opencode run -m`.")
    parser.add_argument("--rounds", type=int, default=None, help="Deliberation rounds (default: 2).")
    parser.add_argument(
        "--members",
        default=None,
        help="Comma-separated member ids: " + ", ".join(ALL_MEMBERS),
    )
    parser.add_argument("--attachments", default="", help="Comma-separated file paths to include in the brief.")
    parser.add_argument("--output-dir", default=None, help="Where to write the report (default: council-output).")
    parser.add_argument("--timeout-min", type=int, default=None, help="Per-turn timeout in minutes (default: 15).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    attachments = [p.strip() for p in args.attachments.split(",") if p.strip()]
    prefs = {
        "task": args.task,
        "model": args.model,
        "rounds": args.rounds or 2,
        "timeout_min": args.timeout_min or 15,
        "attachments": attachments,
        "output_dir": args.output_dir or "council-output",
        "members": args.members.split(",") if args.members else None,
    }

    initial_config = None
    if args.task.strip():
        ids = [i.strip() for i in args.members.split(",")] if args.members else []
        initial_config = CouncilConfig(
            task=args.task.strip(),
            model=args.model or "opencode/hy4-flash-free",
            rounds=args.rounds or 2,
            members=members_for(ids),
            chair=CHAIR,
            attachments=attachments,
            output_dir=Path(args.output_dir or "council-output"),
            timeout=float((args.timeout_min or 15) * 60),
        )

    CouncilApp(prefs=prefs, initial_config=initial_config).run()
    return 0
