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

## Quick start

```sh
git clone https://github.com/jaidhyani/claude-token-dashboard
cd claude-token-dashboard
./serve
```

Then open <http://127.0.0.1:8787/>. That's it — `./serve` scans your logs and
starts a local static server. Re-run it any time to refresh.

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

Costs are computed client-side from a hand-maintained table in `index.html`
(`MODEL_PRICING`), sourced from
<https://platform.claude.com/docs/en/about-claude/pricing>. **Prices go stale.**
The table is dated at the top of that block — check it against current pricing
and edit if it's behind. A model with no entry falls back to a default tier
(currently Opus-tier `$5/$25` per MTok), so an unrecognized new model shows an
*approximate* cost, not an exact one.

> Anthropic does not publish a machine-readable price registry — the Models API
> (`GET /v1/models`) returns capabilities and context windows but no dollars —
> so this table is maintained by hand. PRs updating it are welcome.

## Configuration

| Env var                  | Default                           | What it does                          |
| ------------------------ | --------------------------------- | ------------------------------------- |
| `CLAUDE_DIR`             | `~/.claude`                       | Where Claude Code writes JSONL logs   |
| `CLAUDE_TOKENS_DATA_DIR` | `~/.claude-token-dashboard/data`  | Where the cache + sidecars are written |
| `HOST`                   | `127.0.0.1`                       | `serve` bind address (see privacy note) |

`./serve [PORT]` — port defaults to `8787`.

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

- Pricing is a hand-maintained snapshot (see above).
- The scanner is incremental by mtime; use `--all` to force a full re-scan.
- Only Claude Code JSONL logs are read — not the Anthropic Console usage export.
  If a `anthropic-usage.json` file is present alongside the cache it's shown, but
  producing it is out of scope here.

## License

MIT — see [LICENSE](LICENSE).
