#!/usr/bin/env python3
"""Scan Claude Code JSONL logs for token usage, with incremental caching."""

import json
import glob
import os
import re
import sys
import tempfile
from pathlib import Path

# Where Claude Code writes its JSONL logs (override with CLAUDE_DIR).
CLAUDE_DIR = Path(os.environ.get("CLAUDE_DIR", Path.home() / ".claude"))
# Optional: Connectome agent homes (<dir>/<agent>/data/llm-calls.*.jsonl) — agents
# built on Anima Labs' Connectome stack (connectome-host / agent-framework). If an
# agent runs on the same subscription OAuth token as Claude Code, its spend draws
# on the same pool — count it here or the session table under-reports. Harmless
# when the directory doesn't exist. Override with CONNECTOME_AGENTS_DIR.
AGENTS_DIR = Path(os.environ.get("CONNECTOME_AGENTS_DIR", Path.home() / "agents"))
# A connectome agent is a daemon: one log file spans days of sporadic bursts. Split
# on idle gaps so each row has a tight first/last ts, the way a CC session does.
CONNECTOME_GAP_S = 1800
# Where this tool writes its cache + turn sidecars. `serve` points the static
# server here so index.html and the JSON sit side by side. Override with
# CLAUDE_TOKENS_DATA_DIR.
DATA_DIR = Path(os.environ.get("CLAUDE_TOKENS_DATA_DIR",
                               Path.home() / ".claude-token-dashboard" / "data"))
CACHE_PATH = DATA_DIR / "token-cache.json"
# Per-file turn sidecars, served at /tokens/turns/<id>.json for the row drill-down.
# Usage numbers + timestamps only — no message content, so the privacy surface
# matches the aggregate cache. Keyed by sanitized full path (basenames collide:
# subagent files reuse agent-<hash> names across parent sessions).
TURNS_DIR = CACHE_PATH.parent / "turns"


def turns_id(filepath):
    """Stable, URL-safe id from a JSONL path — reproduced verbatim in the frontend.
    Take everything after `/projects/` and replace non-[A-Za-z0-9-] with `_`.
    Pure ASCII char-class replace, so JS and Python agree byte-for-byte."""
    s = str(filepath)
    marker = "/projects/"
    idx = s.find(marker)
    rel = s[idx + len(marker):] if idx >= 0 else os.path.basename(s)
    return re.sub(r"[^A-Za-z0-9-]", "_", rel)


def write_turns_sidecar(filepath, turns):
    TURNS_DIR.mkdir(parents=True, exist_ok=True)
    dest = TURNS_DIR / (turns_id(filepath) + ".json")
    tmp = dest.with_suffix(".new")
    with open(tmp, "w") as f:
        json.dump(turns, f, separators=(",", ":"))
    tmp.rename(dest)


# --- Turn content extraction (for the drill-down; truncated, text only) ---
# Caps keep sidecars bounded — a turn can read a whole file or a base64 screenshot.
THINK_CAP = 2000
TEXT_CAP = 4000
TOOL_ARG_CAP = 400
RESULT_CAP = 400
# Salient input field to show per tool, in priority order.
_TOOL_PRIMARY = ("command", "file_path", "query", "pattern", "url", "path", "prompt", "description")


def _trunc(s, cap):
    s = (s or "").strip()
    return s if len(s) <= cap else s[:cap] + "…"


def _cap_append(existing, new, cap):
    combined = (existing + "\n" + new) if existing else new
    return _trunc(combined, cap)


def _tool_summary(inp):
    if isinstance(inp, dict):
        for k in _TOOL_PRIMARY:
            v = inp.get(k)
            if isinstance(v, str) and v.strip():
                return _trunc(v, TOOL_ARG_CAP)
        try:
            return _trunc(json.dumps(inp, ensure_ascii=False), TOOL_ARG_CAP)
        except (TypeError, ValueError):
            return ""
    return _trunc(str(inp), TOOL_ARG_CAP) if inp else ""


def _result_preview(content):
    """Text-only preview of a tool_result; skip image/binary blocks entirely."""
    if isinstance(content, str):
        return _trunc(content, RESULT_CAP)
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        if parts:
            return _trunc("\n".join(parts), RESULT_CAP)
    return ""


def harvest_content(turn, blocks, tool_entries_by_id):
    """Fold one JSONL line's content blocks into its turn. Called for every line
    of a message id (content is split one block per line), so it accumulates."""
    if not isinstance(blocks, list):
        return
    for b in blocks:
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        if bt == "thinking":
            tx = b.get("thinking", "")
            if tx:
                turn["think"] = _cap_append(turn.get("think", ""), tx, THINK_CAP)
        elif bt == "text":
            tx = b.get("text", "")
            if tx:
                turn["text"] = _cap_append(turn.get("text", ""), tx, TEXT_CAP)
        elif bt == "tool_use":
            entry = {"n": b.get("name", ""), "s": _tool_summary(b.get("input"))}
            turn.setdefault("tools", []).append(entry)
            tid = b.get("id")
            if tid:
                tool_entries_by_id[tid] = entry


def load_cache():
    if CACHE_PATH.exists():
        with open(CACHE_PATH) as f:
            return json.load(f)
    return {"last_scan_mtime": 0, "sessions": {}}


def save_cache(cache):
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Write to temp, fsync, rotate old → .bak, rename new → current
    tmp = CACHE_PATH.with_suffix(".new")
    with open(tmp, "w") as f:
        json.dump(cache, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    bak = CACHE_PATH.with_suffix(".bak")
    if CACHE_PATH.exists():
        CACHE_PATH.rename(bak)
    tmp.rename(CACHE_PATH)


# Cross-file message-id ownership, so a message logged in two files (a session
# mirrored under an ssh-<id> slug, or replayed into a resumed/forked session)
# is counted exactly once. Message ids are globally unique per API response, so
# any id in 2+ files is a copy. NOT served to the client — scanner state only.
OWNER_PATH = CACHE_PATH.parent / "msg-owner.json"


def load_owner():
    """Return (files list, path->idx, owner{msg_id: file_idx})."""
    if OWNER_PATH.exists():
        with open(OWNER_PATH) as f:
            d = json.load(f)
        files = d.get("files", [])
        return files, {p: i for i, p in enumerate(files)}, d.get("owner", {})
    return [], {}, {}


def save_owner(files, owner):
    tmp = OWNER_PATH.with_suffix(".new")
    with open(tmp, "w") as f:
        json.dump({"files": files, "owner": owner}, f, separators=(",", ":"))
    tmp.rename(OWNER_PATH)


def aggregate_from_turns(meta, turns):
    """Build a cache entry from the (globally-deduped) turn list. Turns are the
    single source of usage truth; meta carries the non-usage session fields."""
    by_model = {}
    for t in turns:
        m = t["m"]
        if not m:
            continue
        d = by_model.setdefault(m, {"input": 0, "output": 0, "cache_read": 0,
                                    "cache_create": 0, "cache_create_5m": 0,
                                    "cache_create_1h": 0, "api_calls": 0})
        d["input"] += t["i"]; d["output"] += t["o"]; d["cache_read"] += t["r"]
        d["cache_create"] += t["c"]; d["cache_create_5m"] += t.get("c5", 0)
        d["cache_create_1h"] += t.get("c1", 0); d["api_calls"] += 1
    entry = dict(meta)
    entry["input_tokens"] = sum(t["i"] for t in turns)
    entry["output_tokens"] = sum(t["o"] for t in turns)
    entry["cache_read"] = sum(t["r"] for t in turns)
    entry["cache_create"] = sum(t["c"] for t in turns)
    entry["cache_create_5m"] = sum(t.get("c5", 0) for t in turns)
    entry["cache_create_1h"] = sum(t.get("c1", 0) for t in turns)
    entry["api_calls"] = len(turns)
    entry["models"] = sorted({t["m"] for t in turns if t["m"]})
    entry["by_model"] = by_model
    return entry


def parse_jsonl(filepath):
    """Extract token usage from a single JSONL file."""
    input_tokens = 0
    output_tokens = 0
    cache_read = 0
    cache_create = 0
    cache_create_5m = 0
    cache_create_1h = 0
    api_calls = 0
    models = set()
    by_model = {}  # model -> {input, output, cache_read, cache_create, cache_create_5m, cache_create_1h, api_calls}
    turns = []  # per-assistant-call records for the drill-down sidecar
    seen_msg_ids = set()  # dedup: CC logs one line per content block, each repeating full usage
    turn_by_id = {}  # msg id -> turn record (to fold in content split across lines)
    tool_entries_by_id = {}  # tool_use id -> tool dict (to attach its result later)
    results_by_id = {}  # tool_use id -> result preview, harvested from user messages
    first_ts = None
    last_ts = None
    session_id = None
    project = None
    version = None
    entrypoint = None
    first_prompt = None

    with open(filepath) as f:
        for line in f:
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue

            # Grab session metadata from any entry that has it
            if not session_id:
                session_id = obj.get("sessionId")
            if not version:
                version = obj.get("version")
            if not entrypoint:
                entrypoint = obj.get("entrypoint")

            ts = obj.get("timestamp")
            if ts:
                if first_ts is None:
                    first_ts = ts
                last_ts = ts

            # Grab first real user prompt (skip internal/system prefixes)
            if obj.get("type") == "user" and obj.get("userType") != "internal":
                msg = obj.get("message", {})
                if isinstance(msg, dict):
                    content = msg.get("content", "")
                    if isinstance(content, str) and content:
                        # Skip internal prefixes
                        if content.startswith("__") or content.startswith("<"):
                            if not first_prompt:
                                first_prompt = content[:200]
                        else:
                            # Real user prompt — always prefer this
                            first_prompt = content[:200]

            # Harvest tool_result previews (they live on the user turn that follows
            # the assistant call), keyed by tool_use_id for later attachment.
            if obj.get("type") == "user":
                umsg = obj.get("message", {})
                ucontent = umsg.get("content") if isinstance(umsg, dict) else None
                if isinstance(ucontent, list):
                    for b in ucontent:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            tid = b.get("tool_use_id")
                            if tid and tid not in results_by_id:
                                prev = _result_preview(b.get("content"))
                                if prev:
                                    results_by_id[tid] = prev

            # Token usage only on assistant messages
            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message", {})
            if not isinstance(msg, dict):
                continue
            model = msg.get("model", "")
            if model == "<synthetic>":
                continue
            usage = msg.get("usage")
            if not usage:
                continue

            # A single assistant response (one billed API call) is written to the
            # JSONL once per content block, each line repeating the message-level
            # usage. Count usage once per message id (or totals inflate 2-3x), but
            # fold EVERY line's content in — the blocks are split across the lines.
            msg_id = msg.get("id")
            is_dup = msg_id is not None and msg_id in seen_msg_ids

            if is_dup:
                turn = turn_by_id.get(msg_id)
            else:
                if msg_id is not None:
                    seen_msg_ids.add(msg_id)

                inp = usage.get("input_tokens", 0)
                out = usage.get("output_tokens", 0)
                cr = usage.get("cache_read_input_tokens", 0)
                cc = usage.get("cache_creation_input_tokens", 0)

                # 5m vs 1h cache write breakdown
                cache_detail = usage.get("cache_creation", {})
                cc_5m = cache_detail.get("ephemeral_5m_input_tokens", 0)
                cc_1h = cache_detail.get("ephemeral_1h_input_tokens", 0)

                api_calls += 1
                input_tokens += inp
                output_tokens += out
                cache_read += cr
                cache_create += cc
                cache_create_5m += cc_5m
                cache_create_1h += cc_1h

                if model:
                    models.add(model)
                    if model not in by_model:
                        by_model[model] = {"input": 0, "output": 0, "cache_read": 0, "cache_create": 0, "cache_create_5m": 0, "cache_create_1h": 0, "api_calls": 0}
                    bm = by_model[model]
                    bm["input"] += inp
                    bm["output"] += out
                    bm["cache_read"] += cr
                    bm["cache_create"] += cc
                    bm["cache_create_5m"] += cc_5m
                    bm["cache_create_1h"] += cc_1h
                    bm["api_calls"] += 1

                # Per-turn record (compact keys). Omit zero cache-write splits to save space.
                # `id` is the message id, used for global cross-file dedup; stripped
                # before the sidecar is written (the frontend never needs it).
                turn = {"id": msg_id, "t": ts, "m": model, "i": inp, "o": out, "r": cr, "c": cc}
                if cc_5m:
                    turn["c5"] = cc_5m
                if cc_1h:
                    turn["c1"] = cc_1h
                turns.append(turn)
                if msg_id is not None:
                    turn_by_id[msg_id] = turn

            # Fold this line's content blocks into the turn (dup or not).
            if turn is not None:
                harvest_content(turn, msg.get("content"), tool_entries_by_id)

    # Attach each tool's result preview to its tool entry (results arrive on the
    # following user turn, so this can only happen after the whole file is read).
    for tid, entry in tool_entries_by_id.items():
        prev = results_by_id.get(tid)
        if prev:
            entry["res"] = prev

    # Derive project from filepath
    # e.g. ~/.claude/projects/-home-jai-projects-clai/UUID.jsonl
    parts = Path(filepath).parts
    try:
        proj_idx = parts.index("projects")
        project = parts[proj_idx + 1]
    except (ValueError, IndexError):
        project = None

    result = {
        "session_id": session_id,
        "project": project,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read": cache_read,
        "cache_create": cache_create,
        "cache_create_5m": cache_create_5m,
        "cache_create_1h": cache_create_1h,
        "api_calls": api_calls,
        "models": sorted(models),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "version": version,
        "entrypoint": entrypoint,
        "first_prompt": first_prompt,
        "by_model": by_model,
    }
    return result, turns


# --- Connectome agents (<AGENTS_DIR>/<agent>/data/llm-calls.*.jsonl) ---
# Every line is one billed call: {timestamp, kind, requestSummary, rawResponse}.
# rawResponse carries the raw Anthropic response — same content-block shape as CC's
# assistant messages, so harvest_content() works unchanged. Requests aren't logged,
# so there are no tool_results and no user prompt; the row label is the burst's
# first reply instead.


def connectome_key(agent, filepath, start_ts):
    """Cache key for one burst. No '/' in it, so turns_id() (both languages) falls
    back to 'whole string' and the sidecar id is stable."""
    return f"connectome:{agent}:{os.path.basename(filepath)}#{start_ts}"


def _connectome_label(turns):
    """Row label for a burst: its first reply text, else its first tool call.
    Skips JSON/code payloads first — background classifier calls answer in
    fenced JSON, and their blob is a worse label than the agent's own prose."""
    texts = [t["text"].replace("\n", " ").strip() for t in turns if t.get("text")]
    prose = [x for x in texts if not x.startswith(("```", "[", "{"))]
    for x in prose or texts:
        return "reply: " + _trunc(x, 200)
    for t in turns:
        for tool in t.get("tools", []):
            return "tool: " + _trunc(f"{tool.get('n', '')} {tool.get('s', '')}", 200)
    return None


def parse_connectome_file(filepath, agent):
    """Split one llm-calls log into idle-gap bursts. Yields (key, entry, turns)."""
    calls = []
    with open(filepath) as f:
        for line in f:
            try:
                obj = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            raw = obj.get("rawResponse") or {}
            usage = raw.get("usage")
            ts = obj.get("timestamp")
            if not usage or not ts:
                continue
            model = raw.get("model") or (obj.get("requestSummary") or {}).get("model", "")
            cache_detail = usage.get("cache_creation") or {}
            turn = {
                "t": ts,
                "m": model,
                "i": usage.get("input_tokens", 0),
                "o": usage.get("output_tokens", 0),
                "r": usage.get("cache_read_input_tokens", 0),
                "c": usage.get("cache_creation_input_tokens", 0),
            }
            if cache_detail.get("ephemeral_5m_input_tokens"):
                turn["c5"] = cache_detail["ephemeral_5m_input_tokens"]
            if cache_detail.get("ephemeral_1h_input_tokens"):
                turn["c1"] = cache_detail["ephemeral_1h_input_tokens"]
            harvest_content(turn, raw.get("content"), {})
            calls.append(turn)

    calls.sort(key=lambda t: t["t"])

    bursts = []
    for turn in calls:
        when = _parse_ts(turn["t"])
        if bursts and when is not None and bursts[-1][1] is not None \
                and (when - bursts[-1][1]) <= CONNECTOME_GAP_S:
            bursts[-1][0].append(turn)
            bursts[-1][1] = when
        else:
            bursts.append([[turn], when])

    for turns, _last in bursts:
        meta = {
            # Readable handle, not a uuid — the frontend leaves non-uuid ids whole.
            "session_id": f"{agent}@{turns[0]['t'][:16]}Z",
            "project": f"connectome-{agent}",
            "first_ts": turns[0]["t"],
            "last_ts": turns[-1]["t"],
            "version": None,
            "entrypoint": "connectome",
            "first_prompt": _connectome_label(turns),
        }
        yield connectome_key(agent, filepath, turns[0]["t"]), aggregate_from_turns(meta, turns), turns


def _parse_ts(ts):
    """ISO-8601 Z timestamp -> epoch seconds; None if unparseable."""
    try:
        from datetime import datetime
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def scan_connectome(cache, scan_all):
    """Refresh connectome bursts for every agent log touched since the last pass."""
    high_water = 0 if scan_all else cache.get("last_connectome_mtime", 0)
    new_high_water = high_water
    files = sorted(glob.glob(str(AGENTS_DIR / "*" / "data" / "llm-calls.*.jsonl")))
    scanned = 0

    for filepath in files:
        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            continue
        if mtime <= high_water:
            continue
        agent = Path(filepath).parent.parent.name
        # Drop this file's old bursts first: appending can extend the trailing one,
        # so rewriting in place beats leaving a stale duplicate behind.
        prefix = f"connectome:{agent}:{os.path.basename(filepath)}#"
        for k in [k for k in cache["sessions"] if k.startswith(prefix)]:
            del cache["sessions"][k]

        for key, entry, turns in parse_connectome_file(filepath, agent):
            cache["sessions"][key] = entry
            write_turns_sidecar(key, turns)
        new_high_water = max(new_high_water, mtime)
        scanned += 1

    cache["last_connectome_mtime"] = new_high_water
    return scanned, len(files)


def main():
    # --all re-scans every file regardless of mtime (backfills turn sidecars) and
    # rebuilds message ownership from scratch (deterministic: oldest file wins).
    scan_all = "--all" in sys.argv[1:]
    cache = load_cache()
    high_water = 0 if scan_all else cache["last_scan_mtime"]
    if scan_all:
        owner_files, file_idx, owner = [], {}, {}
    else:
        owner_files, file_idx, owner = load_owner()

    # Glob all JSONL files (sessions + subagents)
    patterns = [
        str(CLAUDE_DIR / "projects" / "*" / "*.jsonl"),
        str(CLAUDE_DIR / "projects" / "*" / "subagents" / "*.jsonl"),
        str(CLAUDE_DIR / "projects" / "*" / "*" / "*.jsonl"),
        str(CLAUDE_DIR / "projects" / "*" / "*" / "subagents" / "*.jsonl"),
    ]

    all_files = set()
    for pattern in patterns:
        all_files.update(glob.glob(pattern))

    # Filter to files newer than high water mark
    to_scan = []
    for filepath in all_files:
        try:
            mtime = os.path.getmtime(filepath)
        except OSError:
            continue
        if mtime > high_water:
            to_scan.append((mtime, filepath))

    # Sort oldest first
    to_scan.sort()

    if not to_scan:
        print(f"Nothing new (high water: {high_water})", file=sys.stderr)
        conn_scanned, conn_total = scan_connectome(cache, scan_all)
        if conn_scanned:
            print(f"Connectome: {conn_scanned} of {conn_total} agent logs", file=sys.stderr)
            save_cache(cache)
        total = len(cache["sessions"])
        print(f"{total} sessions cached", file=sys.stderr)
        return

    print(f"Scanning {len(to_scan)} files (of {len(all_files)} total)", file=sys.stderr)

    new_high_water = high_water
    scanned = 0
    for mtime, filepath in to_scan:
        result, turns = parse_jsonl(filepath)

        # This file's slot in the ownership index.
        fi = file_idx.get(filepath)
        if fi is None:
            fi = len(owner_files)
            owner_files.append(filepath)
            file_idx[filepath] = fi

        # Keep a turn only if its message id is unclaimed or already ours; a turn
        # whose id belongs to another file is a cross-file copy, so drop it. Turns
        # with no id (rare) are always kept.
        kept = []
        for t in turns:
            mid = t.get("id")
            if mid is None or owner.get(mid, fi) == fi:
                if mid is not None:
                    owner[mid] = fi
                kept.append(t)

        cache["sessions"][filepath] = aggregate_from_turns(result, kept)
        # Write the sidecar whenever the file had assistant turns — even if dedup
        # emptied it, so a stale sidecar from before dedup gets cleared. Strip the
        # internal id.
        if turns:
            write_turns_sidecar(filepath, [{k: v for k, v in t.items() if k != "id"} for t in kept])

        if mtime > new_high_water:
            new_high_water = mtime
        scanned += 1
        if scanned % 500 == 0:
            print(f"  ...{scanned}/{len(to_scan)}", file=sys.stderr)

    cache["last_scan_mtime"] = new_high_water
    conn_scanned, conn_total = scan_connectome(cache, scan_all)
    save_cache(cache)
    save_owner(owner_files, owner)

    total = len(cache["sessions"])
    print(f"Done. Scanned {scanned} CC + {conn_scanned} of {conn_total} connectome logs, "
          f"total cached: {total}", file=sys.stderr)


if __name__ == "__main__":
    main()
