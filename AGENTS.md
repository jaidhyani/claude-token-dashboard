# Agent setup guide

This file is for AI agents (Claude Code, Codex, etc.) setting up
claude-token-dashboard on a user's machine. Follow it top to bottom; every step
has a verification. A human reading this is fine too — but the README is
written for you.

**What you are setting up:** a local, stdlib-only Python dashboard that scans
the Claude Code JSONL logs already on this machine and serves a token/cost
breakdown at a localhost URL. No account, no API key, no dependencies to
install, nothing leaves the machine.

## Setup (the whole thing)

1. **Check prerequisites.** You need `python3` (3.8+) and `git`:

   ```sh
   python3 --version && git --version
   ```

   If either is missing, stop and tell the user what to install.

2. **Clone** (skip if you are already inside a checkout):

   ```sh
   git clone https://github.com/jaidhyani/claude-token-dashboard
   cd claude-token-dashboard
   ```

   Any location works; the scan output goes to `~/.claude-token-dashboard/data/`,
   not the checkout.

3. **Run the server in the background** (it scans, then blocks serving HTTP):

   ```sh
   ./serve
   ```

   First scan of a large `~/.claude` can take a minute or two. If port 8787 is
   taken, pass another: `./serve 8899`.

4. **Verify** it's up and has data:

   ```sh
   curl -s http://127.0.0.1:8787/token-cache.json | head -c 200
   ```

   You should see JSON starting with `{"last_scan_mtime":...` and a non-empty
   `"sessions"` object. An empty `sessions` means no logs were found — see
   Troubleshooting.

5. **Report to the user:** give them the URL (`http://127.0.0.1:8787/`), and
   note that re-running `./serve` refreshes the data (the scan is incremental).

That's it. No step 6.

## Rules

- **Do not change the bind address.** `serve` binds `127.0.0.1` because the
  drill-down sidecars contain the user's conversation content. Never set
  `HOST=0.0.0.0` unless the user explicitly asks for network exposure *after*
  you've told them conversation content would be reachable by their whole
  network.
- **Don't commit or exfiltrate scan output.** Everything under
  `~/.claude-token-dashboard/data/` is private user data.
- Don't `pip install` anything. If you think you need to, something else is
  wrong.

## Optional configuration

Env vars, all with sensible defaults — only set them if the user's setup needs it:

| Var | Default | When to set |
| --- | --- | --- |
| `CLAUDE_DIR` | `~/.claude` | Claude Code logs live elsewhere |
| `CLAUDE_TOKENS_DATA_DIR` | `~/.claude-token-dashboard/data` | user wants output elsewhere |
| `CONNECTOME_AGENTS_DIR` | `~/agents` | Connectome agent homes live elsewhere (see below) |

**Refreshing prices:** costs come from a generated `MODEL_PRICING` table in
`index.html`. If a model shows a suspiciously round default price, run
`./pricing-sync` (dry-run diff), review, then `./pricing-sync --write`.

**Connectome agents:** if the user runs agents built on the
[Connectome](https://github.com/anima-research/connectome-host) stack, the
scanner also picks up `<CONNECTOME_AGENTS_DIR>/<agent>/data/llm-calls.*.jsonl`
automatically and shows each agent's usage as `connectome-<agent>` project rows,
split into idle-gap bursts. Nothing to configure when the logs are under
`~/agents`; it's a silent no-op when the directory doesn't exist.

## Continuous updates (optional)

By default the data refreshes only when `./serve` (re)runs. If the user wants
the dashboard to stay current on its own, set up two things:

1. **A periodic scan.** The scan is incremental and cheap, so a cron entry is
   plenty. Add (via `crontab -e`, or `crontab -l | { cat; echo '...'; } | crontab -`):

   ```
   */15 * * * * python3 /FULL/PATH/TO/claude-token-dashboard/token-scanner.py >/dev/null 2>&1
   ```

   Use absolute paths — cron's PATH is minimal. If the user overrides
   `CLAUDE_DIR` / `CLAUDE_TOKENS_DATA_DIR` / `CONNECTOME_AGENTS_DIR`, set them
   in the crontab line itself (`VAR=x VAR2=y python3 ...`); cron won't inherit
   them from a shell profile.

2. **A long-running server.** A running `./serve` already picks up new scans —
   the page fetches `token-cache.json` fresh on every load (`no-cache`), so
   only the *serving* needs to persist. Simplest portable form:

   ```sh
   nohup ./serve >/tmp/claude-token-dashboard.log 2>&1 &
   ```

   For boot persistence, use the platform's native supervisor — a `launchd`
   user agent on macOS, a systemd user unit on Linux (`Restart=on-failure`,
   `ExecStart=/FULL/PATH/serve`). Keep the bind on `127.0.0.1` either way.

   Note `serve` also runs a scan at startup, so under a supervisor that
   restarts it, step 1 is belt-and-suspenders — still worth having, since a
   long-lived server process never rescans on its own.

**Verify:** after the next quarter-hour boundary,
`ls -l` the cache (default `~/.claude-token-dashboard/data/token-cache.json`)
and confirm its mtime advanced without anyone running the scanner by hand.

## Troubleshooting

- **Empty `sessions`** — the machine has no Claude Code logs at `CLAUDE_DIR`.
  Confirm with `ls ~/.claude/projects/`. If logs live elsewhere (e.g. a custom
  `CLAUDE_CONFIG_DIR`), set `CLAUDE_DIR` to that path and re-run.
- **Port already in use** — `./serve <other-port>`.
- **Dashboard looks stale after `git pull`** — re-run `./serve`; it copies
  `index.html` into the data dir on every start and serves with
  `Cache-Control: no-cache`.
- **Totals look inflated vs. expectations** — they aren't; the scanner already
  dedupes per-block usage lines and cross-file session mirrors. Trust the
  numbers over a naive `jq` sum of the logs.
- **A full re-scan** (after upgrading, or to backfill drill-down sidecars):
  `python3 token-scanner.py --all`, then re-run `./serve`.
