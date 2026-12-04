# Council

A full-screen TUI where a council of AI agents deliberates on a hard software /
system-design problem, then a chair produces one final, improved design. Every
member turn is a separate inline `opencode run` invocation (`--format json`), so
you get live token-level progress and a complete transcript on disk.

## Run

```bash
python3 council.py
```

The startup modal lets you type the problem, pick a model, set rounds (default
2), attach files, and choose which members sit on the council.

Or skip the modal:

```bash
python3 council.py --task "Design a multi-tenant event ingestion pipeline at 500k events/s" \
  --rounds 2 --members architect,skeptic,operator --model opencode/hy4-flash-free
```

## The council

| Member | Lens |
| --- | --- |
| Ada Architect | decomposition, service boundaries, data model, consistency, scale |
| Rex Skeptic | failure modes, correctness, security, cost traps |
| Oli Operator | deployability, observability, capacity, migrations |
| Mia Advocate | user latency, correctness, developer experience, scope |
| Dara Data | schema, indexes, replication, retention, backfills |
| The Chair | synthesizes the final improved design |

Each member sees the problem, a distilled "council memory", and the turns that
came before them. When the transcript exceeds the context budget, a scribe call
compacts older turns into memory while the full transcript is preserved on disk.

## Keys

| Key | Action |
| --- | --- |
| `Ctrl+N` | New council / open the setup modal |
| `Space` | Pause / resume |
| `Ctrl+C` | Stop the current council |
| `Ctrl+S` | Save the report again |
| `Ctrl+O` | Open the output folder |
| `F1` | Help |
| `Ctrl+Q` | Quit |

## Output

When the chair finishes, the app switches to the **Final Answer** tab and writes
`council-output/<slug>-<timestamp>.md` (readable report with full transcript)
plus a `.json` file with the raw turns and token counts.

## Notes

`opencode` must be on `PATH`. The default model is `opencode/hy4-flash-free`;
change it in the modal or with `--model`. Models whose API keys are expired will
surface an error in the **Raw Log** tab and be retried once.

## Tests

```bash
python3 -m pytest -q
```
