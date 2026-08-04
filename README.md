# claude-token-dashboard

A local, zero-dependency dashboard for your [Claude Code](https://claude.com/claude-code)
token usage and cost. It scans the JSONL logs Claude Code already writes to
`~/.claude/projects/`, aggregates tokens and dollars per session / project /
model, and serves a single self-contained HTML page you can drill into —
click a session to see a per-turn cost breakdown, expand a turn to see its
content (thinking, text, tool calls, results).

No account, no API key, no build step, no `pip install`. Just Python 3 (stdlib
only) and a browser.

![one-liner: git clone && ./serve](https://img.shields.io/badge/setup-git%20clone%20%26%26%20.%2Fserve-blue)

## Screenshots

Overview — 5-hour/weekly limit bars, token or cost tiles, a usage-over-time
chart, and a sortable session table:

![Token dashboard overview](docs/img/overview-tokens.png)

Flip the toggle and the same view is priced in dollars, broken out by usage type
(input / output / cache read / cache write):

![Cost view](docs/img/overview-cost.png)

Click any session for a per-turn breakdown — expand a turn to see its thinking,
text, and tool calls, each with its own cost:

![Per-session drill-down](docs/img/session-detail.png)

> Screenshots are from a live instance; project names and prompt/response text
> have been replaced with placeholders.

## Quick start

```sh
git clone https://github.com/jaidhyani/claude-token-dashboard
cd claude-token-dashboard
./serve
```

Then open <http://127.0.0.1:8787/>. That's it — `./serve` scans your logs and
starts a local static server. Re-run it any time to refresh.

**Even lazier:** point your agent (Claude Code, Codex, …) at
[AGENTS.md](AGENTS.md) — e.g. *"set up
https://github.com/jaidhyani/claude-token-dashboard, follow its AGENTS.md"* —
and it handles clone → serve → verify and hands you the URL.

Prefer to drive it yourself?

```sh
python3 token-scanner.py            # scan → ~/.claude-token-dashboard/data/
python3 token-scanner.py --all      # full re-scan (rebuilds every turn sidecar)
```

## ⚠️ Privacy — read this before you change the bind address

The drill-down works by writing **per-turn sidecar files that contain your
conversation content** — truncated thinking, message text, tool calls, and tool
result previews. `./serve` binds to **`127.0.0.1`** (localhost only) precisely
because of this: the page and its data never leave your machine by default.

- The scan output (cache + sidecars) goes to `~/.claude-token-dashboard/data/`
  and is **gitignored** — it is never committed.
- If you set `HOST=0.0.0.0` to reach it from another device, you are exposing
  your conversation content to your whole network. Don't, unless you understand
  and want that.

## Pricing

Costs are computed client-side from the `MODEL_PRICING` table in `index.html`.
That table is **generated** — refresh it from [LiteLLM]'s price registry:

```sh
./pricing-sync            # dry run: show a diff of what would change
./pricing-sync --write    # apply it
```

`pricing-sync` reads LiteLLM's `model_prices_and_context_window.json`, keeps the
first-party Anthropic entries, and rewrites the block between the
`pricing-sync:begin`/`end` markers. `input` / `output` / `cache_read` / the 5-minute
cache write come straight from LiteLLM; the 1-hour cache write is derived as
`2 × input` (LiteLLM has no field for it, and Anthropic's 1h write is always 2×).
Zero dependencies — just `urllib` from the stdlib. The table is stamped with the
sync date at the top.

**Why not read prices live from Anthropic?** Anthropic publishes no
machine-readable price registry — the Models API (`GET /v1/models`) returns
capabilities and context windows but no dollars. [LiteLLM] is the de-facto
community registry everyone uses; it's comprehensive and current, but
community-maintained, so `pricing-sync` shows you a diff to review rather than
writing silently. A model with no entry falls back to a default tier (currently
Opus-tier `$5/$25` per MTok), so an unrecognized new model shows an
*approximate* cost, not an exact one — re-run `pricing-sync` when a new model ships.

[LiteLLM]: https://github.com/BerriAI/litellm/blob/main/model_prices_and_context_window.json

## Configuration

| Env var                  | Default                           | What it does                          |
| ------------------------ | --------------------------------- | ------------------------------------- |
| `CLAUDE_DIR`             | `~/.claude`                       | Where Claude Code writes JSONL logs   |
| `CLAUDE_TOKENS_DATA_DIR` | `~/.claude-token-dashboard/data`  | Where the cache + sidecars are written |
| `CONNECTOME_AGENTS_DIR`  | `~/agents`                        | Where Connectome agent homes live (see below) |
| `HOST`                   | `127.0.0.1`                       | `serve` bind address (see privacy note) |

`./serve [PORT]` — port defaults to `8787`.

## Connectome agents (optional)

If you run persistent agents built on Anima Labs'
[Connectome](https://github.com/anima-research/connectome-host) stack, they log
one line per billed API call to `<agent-home>/data/llm-calls.*.jsonl`. When an
agent runs on the same subscription OAuth token as Claude Code, that spend
draws on the same usage pool — so the scanner counts it too, automatically,
for every agent home under `CONNECTOME_AGENTS_DIR` (default `~/agents`).

A connectome agent is a daemon whose one log file spans days of sporadic
activity, so the scanner splits it into **bursts** on 30-minute idle gaps —
each burst becomes a session-like row (project `connectome-<agent>`, a
readable `<agent>@<start>` id, entrypoint `connectome`). Connectome logs
record responses but not requests, so these rows have no user prompt (the
label is the burst's first non-JSON reply) and their drill-down turns have no
tool-result previews. If the directory doesn't exist, all of this is a silent
no-op.

## How it works

- **`token-scanner.py`** — incremental scan of `~/.claude/projects/**/*.jsonl`.
  Dedupes assistant messages by id (Claude Code logs one line per content block,
  each repeating message-level usage — naive counting inflates totals 2–3×) and
  dedupes across files (a session mirrored under an `ssh-<id>` slug is counted
  once). Writes an aggregate `token-cache.json` plus one `turns/<id>.json`
  sidecar per session for the drill-down.
- **`index.html`** — self-contained page (no external requests, no framework).
  Fetches `token-cache.json` and the per-session sidecars, computes costs from
  `MODEL_PRICING`, and renders sortable tables + a per-turn breakdown.

## Limitations / notes

- Pricing is a point-in-time snapshot generated from LiteLLM; re-run
  `./pricing-sync` to refresh it (see above).
- The scanner is incremental by mtime; use `--all` to force a full re-scan.
- Only Claude Code JSONL logs (plus optional Connectome agent logs, above) are
  read — not the Anthropic Console usage export.
  If a `anthropic-usage.json` file is present alongside the cache it's shown, but
  producing it is out of scope here.

## License

MIT — see [LICENSE](LICENSE).
