#!/usr/bin/env python3
"""Project-local, read-only Codex SessionStart adapter for DEV_STATE v0.3."""
from __future__ import annotations
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from dev_state_projection import project_dev_state

BASE = Path(__file__).resolve().parent
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SOURCES = {"startup", "resume", "clear", "compact"}


def emit(value):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": json.dumps(value, ensure_ascii=False, separators=(",", ":"))}}, ensure_ascii=False))


def route(sid):
    if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
        raise ValueError("IDENTIFIER_INVALID")
    dev_dir = BASE.parent.resolve()
    parent = (dev_dir / "codex-sessions").resolve()
    if parent.parent != dev_dir:
        raise ValueError("SESSION_PATH_ESCAPE")
    state = (parent / sid).resolve()
    if state.parent != parent or state.name != sid:
        raise ValueError("SESSION_PATH_ESCAPE")
    return state


def main():
    sid = None
    entry = ""
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError("EVENT_OVERSIZE")
        event = json.loads(raw.decode("utf-8", errors="strict"))
        if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
            raise ValueError("EVENT_INVALID")
        source = event.get("source")
        if source not in SOURCES:
            return 0
        sid = event.get("session_id")
        state = route(sid)
        # The installed project-local hook, not a stale cwd, selects the workspace.
        command = [sys.executable, "-B", "-X", "utf8", str(BASE.parent/"dev-state-core/dev_state.py"), "resume", "--root", str(state), "--task-id", sid, "--environment", "CODEX", "--context-key", sid]
        entry = subprocess.list2cmdline(command)
        result = project_dev_state(BASE, state, sid, source, time.monotonic()+8.0, entry=entry)
        if result.get("projection_budget_exceeded"):
            result = {"session_id": sid, "hook_source": source, "status": result["status"], "reason": "PROJECTION_BUDGET", "manual_entry": entry, "generation": result.get("generation"), "state_sha256": result.get("state_sha256"), "reconciliation": "UNVERIFIED"}
        emit(result)
    except Exception as exc:
        emit({"session_id": sid if isinstance(sid,str) and ID_RE.fullmatch(sid) else None, "status": "BLOCKED", "reason": str(exc)[:160], "manual_entry": entry, "reconciliation": "UNVERIFIED", "generation": None, "state_sha256": None})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
