"""Codex SessionStart DEV_STATE projection for common-core v0.2.

This module only performs structure-only resume reads. It never initializes or
writes DEV_STATE and never runs full external-reference reconciliation.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

MAX_RESUME_OUTPUT = 64 * 1024
DEFAULT_PROJECTION_BUDGET = 3500
COMPACT_REFRESH = (
    "DEV_STATE_REFRESH: 圧縮後の再開確認。まず同じチャットのDEV_STATEをstatus --compactで照合し、"
    "必要な本文は同じ世代・状態SHAを指定してdetailから取得する。保存済み進捗をGOや実行許可として扱わない。"
    "結果が不明なら書込・再実行を推測しない。"
)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _manual_argv(core: Path, root: Path, session_id: str, operation: str) -> list[str]:
    return [
        sys.executable, "-B", "-X", "utf8", str(core), operation,
        "--root", str(root), "--task-id", session_id,
        "--environment", "CODEX", "--context-key", session_id,
    ]


def _read_resume(core: Path, root: Path, session_id: str, working_root: Path,
                 timeout: float) -> dict[str, Any]:
    if not core.is_file():
        return {"status": "BLOCKED", "reason": "CORE_ABSENT"}
    argv = _manual_argv(core, root, session_id, "resume")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        completed = subprocess.run(
            argv, cwd=str(working_root), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=max(0.05, timeout), check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT", "reason": "RESUME_TIMEOUT"}
    except OSError:
        return {"status": "BLOCKED", "reason": "RESUME_EXECUTION_FAILED"}
    except Exception:
        return {"status": "BLOCKED", "reason": "RESUME_EXECUTION_FAILED"}
    raw = completed.stdout.rstrip(b"\r\n")
    if len(raw) > MAX_RESUME_OUTPUT:
        return {"status": "BLOCKED", "reason": "RESUME_OUTPUT_OVERSIZE"}
    try:
        result = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "BLOCKED", "reason": "RESUME_OUTPUT_INVALID"}
    if not isinstance(result, dict) or result.get("operation") != "resume" or result.get("task_id") != session_id:
        return {"status": "BLOCKED", "reason": "RESUME_IDENTITY_MISMATCH"}
    if completed.returncode not in (0, 1):
        return {"status": "BLOCKED", "reason": "RESUME_EXECUTION_FAILED"}
    return result


def _route_argv(core: Path, root: Path, session_id: str, operation: str,
                working_root: Path) -> list[str]:
    try:
        core_arg = str(core.relative_to(working_root))
        root_arg = str(root.relative_to(working_root))
    except ValueError:
        core_arg, root_arg = str(core), str(root)
    return [sys.executable, "-B", "-X", "utf8", core_arg, operation,
            "--root", root_arg, "--task-id", session_id,
            "--environment", "CODEX", "--context-key", session_id]


def _base(core: Path, root: Path, session_id: str, source: str,
          working_root: Path, entry: str | None = None) -> dict[str, Any]:
    return {
        "source": "DEV_STATE common-core v0.2 resume",
        "hook_source": source,
        "progress_only": True,
        "execution_authorization": False,
        "session_id": session_id,
        "dev_state_root": str(root),
        "manual_cwd": str(working_root),
        "manual_entry": entry or "Use the current chat's registered chat_services.py paths route.",
        "manual_resume_argv": _route_argv(core, root, session_id, "resume", working_root),
        "manual_status_argv": _route_argv(core, root, session_id, "status", working_root) + ["--compact"],
    }


def _fit_context(value: dict[str, Any], budget: int) -> dict[str, Any]:
    while len(_json_bytes(value)) > budget:
        for key in ("next_action", "phase", "active_item_summary"):
            item = value.get(key)
            if isinstance(item, str) and len(item) > 96:
                value[key] = item[:96]
                value.setdefault("omitted", {})[key] = True
                break
        else:
            optional = ("active_item_summary", "phase", "next_action", "manual_status_argv", "dev_state_root")
            removed = next((key for key in optional if key in value), None)
            if removed is None:
                return _fit_minimal({
                    "source": value["source"], "hook_source": value["hook_source"],
                    "progress_only": True, "execution_authorization": False,
                    "session_id": value["session_id"], "reconciliation": "UNVERIFIED",
                    "reason": "PROJECTION_BUDGET", "manual_entry": value["manual_entry"],
                    "manual_cwd": value["manual_cwd"],
                    "manual_resume_argv": value["manual_resume_argv"],
                }, budget)
            value.pop(removed)
    return value


def _fit_minimal(value: dict[str, Any], budget: int) -> dict[str, Any]:
    """Retain identity and same-chat entry even when every optional field is gone."""
    if len(_json_bytes(value)) <= budget:
        return value
    value["manual_entry"] = "Run the current chat's registered DEV_STATE resume entry."
    value["reason"] = "PROJECTION_BUDGET_ENTRY_SHORTENED"
    if len(_json_bytes(value)) <= budget:
        return value
    # A very small host budget cannot carry all optional labels. Keep the
    # identity and route semantics intact; the caller enforces its own limit.
    return {"source": value["source"], "hook_source": value["hook_source"],
            "progress_only": True, "execution_authorization": False,
            "session_id": value["session_id"], "status": "UNVERIFIED",
            "reconciliation": "UNVERIFIED", "manual_entry": value["manual_entry"],
            "manual_cwd": value["manual_cwd"],
            "manual_resume_argv": value["manual_resume_argv"]}


def project_dev_state(core: Path, root: Path, session_id: str, source: str,
                      working_root: Path, deadline: float,
                      budget: int = DEFAULT_PROJECTION_BUDGET,
                      entry: str | None = None) -> dict[str, Any]:
    value = _base(core, root, session_id, source, working_root, entry)
    if source == "compact":
        value.update({"status": "MANUAL_RECONCILIATION_REQUIRED",
                      "reconciliation": "UNVERIFIED",
                      "instruction": COMPACT_REFRESH})
        return _fit_context(value, budget)

    # Keep a manual entry available even when the structure-only subprocess
    # times out or the host has very little time left.
    remaining = deadline - time.monotonic()
    if remaining <= 0.1:
        value.update({"status": "UNVERIFIED", "reconciliation": "UNVERIFIED",
                      "reason": "HOST_DEADLINE", "generation": None,
                      "state_sha256": None})
        return _fit_context(value, budget)
    result = _read_resume(core, root, session_id, working_root, min(5.0, remaining))
    if result.get("status") != "OK" or result.get("operation") != "resume":
        diagnostics = result.get("diagnostics", []) if isinstance(result, dict) else []
        value.update({"status": result.get("status", "UNVERIFIED"),
                      "reconciliation": "UNVERIFIED",
                      "reason": result.get("reason") or (diagnostics[0].get("code") if diagnostics and isinstance(diagnostics[0], dict) else "RESUME_UNAVAILABLE"),
                      "generation": result.get("generation"),
                      "state_sha256": result.get("data", {}).get("state_sha256") if isinstance(result.get("data"), dict) else None})
        return _fit_context(value, budget)

    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    value.update({
        "status": "OK",
        "generation": result.get("generation"),
        "state_sha256": data.get("state_sha256"),
        "detail_version": data.get("detail_version"),
        "reconciliation": "UNVERIFIED",
        "reconciliation_pending": True,
        "active_item_id": data.get("active_item_id"),
        "progress": data.get("progress"),
        "basis": data.get("persisted_basis"),
        "phase": data.get("phase"),
        "active_item_summary": data.get("active_item_summary"),
        "next_action": data.get("next_action"),
        "omitted": data.get("omitted", {}),
    })
    return _fit_context(value, budget)
