#!/usr/bin/env python3
"""Standalone, read-only Codex SessionStart adapter for DEV_STATE v0.2."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from dev_state_projection import project_dev_state

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SOURCES = {"startup", "resume", "compact"}
MAX_EVENT = 64 * 1024
MAX_CONTEXT = 12 * 1024


def emit(message: str) -> None:
    payload = {"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": message}}
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def block(code: str, summary: str) -> int:
    emit(f"DEV_STATE BLOCKED/{code}: {summary}")
    return 0


def find_workspace(cwd: Path) -> Path | None:
    candidates = (cwd, *cwd.parents)
    for candidate in candidates:
        if (candidate / ".git").exists():
            return candidate
    for candidate in candidates:
        if (candidate / "DEV_STATE" / "dev-state-core" / "dev_state.py").is_file():
            return candidate
    return None


def is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_EVENT + 1)
        if len(raw) > MAX_EVENT:
            return block("EVENT_OVERSIZE", "Hook input exceeded the event limit.")
        event: Any = json.loads(raw.decode("utf-8", errors="strict"))
    except Exception:
        return block("EVENT_INVALID", "Hook input is not valid UTF-8 JSON.")
    if not isinstance(event, dict):
        return block("EVENT_INVALID", "Hook input must be a JSON object.")
    if event.get("hook_event_name") != "SessionStart":
        return block("EVENT_INVALID", "Unexpected hook event.")
    source = event.get("source")
    if source not in SOURCES:
        return 0
    sid = event.get("session_id")
    cwd_value = event.get("cwd")
    if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
        return block("IDENTIFIER_INVALID", "Session ID does not satisfy the common-core identifier rule.")
    if not isinstance(cwd_value, str) or not cwd_value:
        return block("CWD_INVALID", "Hook event has no usable cwd.")
    try:
        cwd = Path(cwd_value).resolve(strict=True)
        if not cwd.is_dir():
            return block("CWD_INVALID", "Hook cwd is not a directory.")
        workspace = find_workspace(cwd)
        if workspace is None:
            return block("WORKSPACE_ROOT_UNRESOLVED", "No workspace marker or common-core marker was found above cwd.")
        workspace = workspace.resolve(strict=True)
        dev_dir = (workspace / "DEV_STATE").resolve(strict=True)
        state_parent = (dev_dir / "codex-sessions").resolve(strict=False)
        if not is_within(state_parent, dev_dir):
            return block("PATH_OUTSIDE_WORKSPACE", "Session state directory resolves outside DEV_STATE.")
        state_root = state_parent / sid
        if not state_root.exists():
            return 0
        resolved_state = state_root.resolve(strict=True)
        if not is_within(resolved_state, state_parent):
            return block("PATH_OUTSIDE_WORKSPACE", "Session state resolves outside its approved route.")
    except Exception:
        return block("WORKSPACE_ROOT_UNRESOLVED", "Workspace or same-chat DEV_STATE route could not be resolved.")

    core = workspace / "DEV_STATE" / "dev-state-core" / "dev_state.py"
    if not core.is_file():
        return block("CORE_ABSENT", "Common core is missing from the resolved workspace.")
    deadline = time.monotonic() + 8.0
    entry = f'python "{core}" resume --root "{state_root}" --task-id {sid} --environment CODEX --context-key {sid}'
    projection = project_dev_state(core, state_root, sid, source, workspace,
                                   deadline, budget=3500, entry=entry)
    context = json.dumps(projection, ensure_ascii=False, separators=(",", ":"))
    if len(context.encode("utf-8")) > MAX_CONTEXT:
        return block("PROJECTION_BUDGET", "Minimal same-chat entry could not be delivered; run the manual resume entry.")
    emit(context)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
