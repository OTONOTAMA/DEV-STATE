#!/usr/bin/env python3
"""Read-only rollback gate for checking both state generations with an older core."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def emit(status: str, details: dict[str, Any], exit_code: int) -> int:
    sys.stdout.write(json.dumps({"status": status, "changed": False, "details": details}, ensure_ascii=False, separators=(",", ":")) + "\n")
    return exit_code


def read_state(path: Path) -> tuple[bytes, dict[str, Any]]:
    raw = path.read_bytes()
    state = json.loads(raw.decode("utf-8", errors="strict"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    if not isinstance(state, dict) or not isinstance(state.get("owner_context"), dict):
        raise ValueError("STATE_ENVELOPE_INVALID")
    return raw, state


def isolated_legacy_check(legacy_core: Path, source_root: Path, label: str,
                          raw: bytes, state: dict[str, Any], timeout: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"dev-state-rollback-{label}-") as temp_dir:
        test_root = Path(temp_dir).resolve()
        owner = dict(state["owner_context"])
        owner["root_fingerprint"] = digest(os.path.normcase(str(test_root)).encode("utf-8"))
        candidate = dict(state)
        candidate["owner_context"] = owner
        (test_root / "current.json").write_text(json.dumps(candidate, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        receipts = source_root / "receipts"
        if receipts.is_dir():
            shutil.copytree(receipts, test_root / "receipts")
        argv = [sys.executable, "-B", "-X", "utf8", str(legacy_core), "status",
                "--root", str(test_root), "--task-id", state["task_id"],
                "--environment", owner["environment"], "--context-key", owner["context_key"], "--compact"]
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            result = subprocess.run(argv, cwd=str(test_root), env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "TIMEOUT", "generation": state.get("generation"), "state_sha256": digest(raw)}
        except OSError as exc:
            return {"status": "EXEC_ERROR", "summary": str(exc)[:256], "generation": state.get("generation"), "state_sha256": digest(raw)}
        try:
            envelope = json.loads(result.stdout.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"status": "OUTPUT_INVALID", "returncode": result.returncode,
                    "stdout_bytes": len(result.stdout), "stderr_bytes": len(result.stderr),
                    "generation": state.get("generation"), "state_sha256": digest(raw)}
        return {"status": envelope.get("status"), "returncode": result.returncode,
                "operation": envelope.get("operation"), "task_id": envelope.get("task_id"),
                "generation": envelope.get("generation"), "state_sha256": digest(raw),
                "diagnostics": envelope.get("diagnostics", [])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current-core", required=True)
    parser.add_argument("--legacy-core", required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)
    root = Path(args.root)
    current_core = Path(args.current_core)
    legacy_core = Path(args.legacy_core)
    if not root.is_absolute() or not current_core.is_absolute() or not legacy_core.is_absolute() or not current_core.is_file() or not legacy_core.is_file():
        return emit("BLOCKED", {"reason": "ABSOLUTE_ROOT_AND_BOTH_CORES_REQUIRED"}, 2)
    root = root.resolve()
    spec = importlib.util.spec_from_file_location("dev_state_current_gate", current_core)
    if spec is None or spec.loader is None:
        return emit("BLOCKED", {"reason": "CURRENT_CORE_IMPORT_FAILED"}, 2)
    current_module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(current_module)
    except Exception as exc:
        return emit("BLOCKED", {"reason": "CURRENT_CORE_IMPORT_FAILED", "summary": str(exc)[:256]}, 2)
    if not root.exists():
        return emit("PASS", {"reason": "NO_STATE_ROOT", "current": None, "previous": None,
                              "source_files_modified": False}, 0)
    current_path, previous_path = root / "current.json", root / "previous.json"
    lock_path = root / ".writer.lock"
    if not lock_path.is_file() or lock_path.stat().st_size < 1:
        return emit("BLOCKED", {"reason": "WRITER_LOCK_STATE_UNKNOWN"}, 2)
    try:
        # Hold the same cross-process lock used by the current core for the
        # entire snapshot and legacy-reader probe. This closes the check/use
        # race and prevents a v0.2 writer from starting mid-probe.
        with current_module.writer_lock(root):
            if (root / ".staging").is_dir() and any((root / ".staging").iterdir()):
                return emit("BLOCKED", {"reason": "ORPHAN_OR_ACTIVE_STAGING"}, 2)
            if (root / ".pending-commit.json").exists():
                return emit("BLOCKED", {"reason": "PENDING_COMMIT", "current_sha256": digest(current_path.read_bytes()) if current_path.is_file() else None}, 2)
            if not current_path.is_file() or not previous_path.is_file():
                return emit("BLOCKED", {"reason": "CURRENT_OR_PREVIOUS_ABSENT"}, 2)
            current_raw, current = read_state(current_path)
            previous_raw, previous = read_state(previous_path)
            recovery = current_module.recovery_info(root, SimpleNamespace(
                task_id=current["task_id"],
                environment=current["owner_context"]["environment"],
                context_key=current["owner_context"]["context_key"],
            ))
            if not recovery["current"].get("valid") or recovery.get("pending_commit"):
                return emit("BLOCKED", {"reason": "CURRENT_CORE_NOT_QUIESCENT", "recovery_status": recovery}, 2)
            current_result = isolated_legacy_check(legacy_core, root, "current", current_raw, current, args.timeout)
            previous_result = isolated_legacy_check(legacy_core, root, "previous", previous_raw, previous, args.timeout)
    except Exception as exc:
        if getattr(exc, "code", None) == "WRITER_LOCK_BUSY":
            return emit("BLOCKED", {"reason": "WRITER_ACTIVE"}, 2)
        return emit("BLOCKED", {"reason": "STATE_READ_OR_LOCK_INVALID", "summary": str(exc)[:256]}, 2)
    identity_fields = ("task_id",)
    if any(current.get(key) != previous.get(key) for key in identity_fields):
        return emit("BLOCKED", {"reason": "GENERATION_OWNER_MISMATCH"}, 2)
    for key in ("environment", "context_key"):
        if current["owner_context"].get(key) != previous["owner_context"].get(key):
            return emit("BLOCKED", {"reason": "GENERATION_OWNER_MISMATCH", "field": key}, 2)
    expected_root_fingerprint = digest(os.path.normcase(str(root)).encode("utf-8"))
    if any(state["owner_context"].get("root_fingerprint") != expected_root_fingerprint
           for state in (current, previous)):
        return emit("BLOCKED", {"reason": "ROOT_FINGERPRINT_MISMATCH"}, 2)
    compatible = all(result.get("status") == "OK" and result.get("returncode") == 0
                     and result.get("task_id") == current["task_id"]
                     for result in (current_result, previous_result))
    report = {"current": current_result, "previous": previous_result,
              "source_current_sha256": digest(current_raw), "source_previous_sha256": digest(previous_raw),
              "source_files_modified": False}
    return emit("PASS" if compatible else "BLOCKED", report, 0 if compatible else 3)


if __name__ == "__main__":
    raise SystemExit(main())
