#!/usr/bin/env python3
"""DEV_STATE v1 common core.

Short-lived, standard-library-only state/receipt CLI.  Adapters supply the
state root and ownership identity; this module never discovers chat state.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - exercised on POSIX only
    msvcrt = None
try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover
    fcntl = None

SCHEMA_VERSION = "1.0"  # receipt and operation-spec schema
STATE_SCHEMA_V2 = "2.0"
CORE_VERSION = "0.3"
DEFAULT_TIMEOUT = 600
DEFAULT_STREAM_LIMIT = 16 * 1024 * 1024
LOCK_TIMEOUT = 5.0
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ENVIRONMENTS = {"BIONIC", "CODEX", "OTHER"}
PROGRESS = {"NOT_STARTED", "IN_PROGRESS", "BLOCKED", "DONE"}
BASIS = {"UNVERIFIED", "AI_DECLARED", "MACHINE_OBSERVED", "MACHINE_VERIFIED"}
RECEIPT_RESULTS = {"PASS", "FAIL", "TIMEOUT", "OUTPUT_LIMIT", "EXEC_ERROR", "OBSERVED"}
PROHIBITED_WORDS = {"go", "approved", "approval", "authorized", "authorization", "permission", "user_consent", "may_execute", "resume_go"}


class CoreError(Exception):
    def __init__(self, status: str, code: str, message: str, exit_code: int = 1, data: Optional[dict] = None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.exit_code, self.data = exit_code, data or {}


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def compact_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> Tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            h.update(chunk)
    return h.hexdigest(), size


def sha256_file_stable(path: Path, *, include_bytes: bool = False) -> Tuple[str, int, bytes]:
    """Hash one stable file observation and reject replacement or mutation."""
    digest = hashlib.sha256()
    size = 0
    parts: list[bytes] = []
    with path.open("rb") as stream:
        before_fd = os.fstat(stream.fileno())
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            if include_bytes:
                parts.append(chunk)
        after_fd = os.fstat(stream.fileno())
    after_path = path.stat()
    after_resolved = str(path.resolve())
    def identity(st: os.stat_result) -> tuple:
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    def stable_handle(st: os.stat_result) -> tuple:
        # Windows reports path ctime as creation time while fstat ctime tracks
        # metadata changes; compare ctime only between observations of one handle.
        return identity(st) + ((st.st_ctime_ns,) if os.name != "nt" else ())
    if (stable_handle(before_fd) != stable_handle(after_fd)
            or identity(after_fd) != identity(after_path)
            or size != after_fd.st_size):
        raise CoreError("STALE", "FILE_CHANGED_DURING_READ", "file changed or was replaced during observation", 3)
    return digest.hexdigest(), size, b"".join(parts)


def strict_pairs(pairs: List[Tuple[str, Any]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key: " + key)
        out[key] = value
    return out


def reject_constant(value: str) -> None:
    raise ValueError("non-finite JSON number")


def parse_json_bytes(raw: bytes) -> Any:
    if raw.startswith(b"\xef\xbb\xbf"):
        raise CoreError("INVALID", "BOM_PRESENT", "UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8", errors="strict")
        return json.loads(text, object_pairs_hook=strict_pairs, parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise CoreError("INVALID", "JSON_INVALID", str(exc))


def read_json(path: Path, limit: Optional[int] = None) -> Any:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise CoreError("ABSENT", "FILE_MISSING", f"file is missing: {path}")
    if limit is not None and len(raw) > limit:
        raise CoreError("INVALID", "SIZE_EXCEEDED", f"file exceeds {limit} bytes")
    return parse_json_bytes(raw)


def write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if temp.read_bytes() != data:
            raise CoreError("FAILED", "TEMP_VERIFY_FAILED", f"temporary write verification failed: {temp}", 4)
        replace_error = None
        for _ in range(20):
            try:
                os.replace(temp, path)
                replace_error = None
                break
            except PermissionError as exc:
                replace_error = exc
                time.sleep(0.05)
        if replace_error is not None:
            raise replace_error
        if path.read_bytes() != data:
            raise CoreError("FAILED", "POST_REPLACE_VERIFY_FAILED", f"post-replace verification failed: {path}", 4)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def write_immutable(path: Path, data: bytes | Path) -> None:
    if path.exists():
        expected = sha256_file(data) if isinstance(data,Path) else (sha256_bytes(data),len(data))
        if path.is_file() and sha256_file(path) == expected:
            return
        raise CoreError("MISMATCH", "IMMUTABLE_COLLISION", f"immutable receipt already exists with different content: {path}")
    if isinstance(data, Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
        temp = Path(temp_name)
        try:
            expected_hash, expected_size = sha256_file(data)
            with os.fdopen(fd, "wb") as dst, data.open("rb") as src:
                shutil.copyfileobj(src, dst, 1024 * 1024)
                dst.flush()
                os.fsync(dst.fileno())
            if sha256_file(temp) != (expected_hash, expected_size):
                raise CoreError("FAILED", "TEMP_VERIFY_FAILED", "staged immutable file changed during copy", 4)
            os.replace(temp, path)
            if sha256_file(path) != (expected_hash, expected_size):
                raise CoreError("FAILED", "POST_REPLACE_VERIFY_FAILED", "immutable file differs after replacement", 4)
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
        return
    write_bytes_atomic(path, data)


def resolved(path: str | Path) -> Path:
    if not isinstance(path,(str,Path)):
        raise CoreError("INVALID","PATH_INVALID","path must be an absolute string")
    p = Path(path)
    if not p.is_absolute():
        raise CoreError("INVALID", "PATH_NOT_ABSOLUTE", f"absolute path required: {path}")
    return Path(os.path.realpath(os.path.abspath(str(p))))


def norm_path(path: Path) -> str:
    return os.path.normcase(str(path))


def inside(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([norm_path(path), norm_path(root)]) == norm_path(root)
    except ValueError:
        return False


def lexical_inside(path: Path, root: Path) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(str(path)), os.path.normcase(str(root))]) == os.path.normcase(str(root))
    except ValueError:
        return False


def require_inside(path: str | Path, root: Path, code: str = "PATH_OUTSIDE_ROOT") -> Path:
    p = resolved(path)
    if not inside(p, root):
        raise CoreError("INVALID", code, f"path is outside allowed root: {p}")
    return p


def root_fingerprint(root: Path) -> str:
    return sha256_bytes(norm_path(root).encode("utf-8"))


def valid_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise CoreError("INVALID", "IDENTIFIER_INVALID", f"invalid {name}")
    return value


def text_limit(value: Any, name: str, maximum: Optional[int] = None) -> str:
    if not isinstance(value, str) or (maximum is not None and len(value.encode("utf-8")) > maximum):
        raise CoreError("INVALID", "TEXT_INVALID", f"invalid {name}")
    return value


def check_prohibited(value: Any, key_context: bool = False) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise CoreError("INVALID", "KEY_INVALID", "JSON object keys must be strings")
            normalized = key.lower().replace("-", "_")
            if normalized in PROHIBITED_WORDS:
                raise CoreError("INVALID", "AUTHORITY_FIELD_PROHIBITED", f"prohibited field: {key}")
            check_prohibited(child, True)
    elif isinstance(value, list):
        for child in value:
            check_prohibited(child, key_context)


def exact_keys(obj: Any, allowed: Iterable[str], name: str) -> dict:
    if not isinstance(obj, dict):
        raise CoreError("INVALID", "OBJECT_REQUIRED", f"{name} must be an object")
    allowed_set = set(allowed)
    unknown = set(obj) - allowed_set
    if unknown:
        raise CoreError("INVALID", "UNKNOWN_FIELD", f"unknown field in {name}: {sorted(unknown)[0]}")
    return obj


@contextlib.contextmanager
def writer_lock(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".writer.lock"
    fh = path.open("a+b")
    try:
        if path.stat().st_size == 0:
            fh.write(b"\0")
            fh.flush()
        deadline = time.monotonic() + LOCK_TIMEOUT
        acquired = False
        while time.monotonic() < deadline:
            try:
                fh.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except (OSError, IOError):
                time.sleep(0.025)
        if not acquired:
            raise CoreError("BLOCKED", "WRITER_LOCK_BUSY", "writer lock timeout", 3)
        try:
            yield
        finally:
            try:
                fh.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        fh.close()


def state_paths(root: Path) -> dict:
    paths = {"current": root / "current.json", "previous": root / "previous.json", "status": root / "STATUS.md", "receipts": root / "receipts", "staging": root / ".staging"}
    for path in (*paths.values(), root / "recovery", root / ".pending-commit.json", root / ".writer.lock"):
        if path.is_symlink() or (path.exists() and not inside(resolved(path),root)):
            raise CoreError("INVALID", "PATH_OUTSIDE_ROOT", f"managed path escapes state root: {path}")
    return paths


def owner(args: argparse.Namespace, root: Path) -> dict:
    return {"environment": args.environment, "context_key": args.context_key, "root_fingerprint": root_fingerprint(root)}


def validate_timestamp(value: Any, name: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z", value):
        raise CoreError("INVALID", "TIMESTAMP_INVALID", f"invalid {name}")


def validate_state_v10(state: Any, root: Path, args: argparse.Namespace, check_owner: bool = True, external_io: bool = True) -> None:
    exact_keys(state, {"schema_version", "task_id", "owner_context", "generation", "created_at", "updated_at", "phase", "active_item_id", "next_action", "artifact_roots", "items", "unresolved", "authority_refs", "diagnostics"}, "current")
    check_prohibited(state)
    if state.get("schema_version") != SCHEMA_VERSION:
        raise CoreError("INVALID", "SCHEMA_VERSION", "unsupported state schema")
    valid_id(state.get("task_id"), "task_id")
    if not isinstance(state.get("owner_context"), dict):
        raise CoreError("INVALID", "OWNER_INVALID", "owner_context must be an object")
    exact_keys(state["owner_context"], {"environment", "context_key", "root_fingerprint"}, "owner_context")
    if state["owner_context"].get("environment") not in ENVIRONMENTS:
        raise CoreError("INVALID", "ENVIRONMENT_INVALID", "invalid environment")
    if not isinstance(state["owner_context"].get("context_key"), str) or not (1 <= len(state["owner_context"]["context_key"].encode("utf-8")) <= 256):
        raise CoreError("INVALID", "CONTEXT_KEY_INVALID", "invalid context_key")
    if not isinstance(state["owner_context"].get("root_fingerprint"), str) or not HEX64_RE.fullmatch(state["owner_context"]["root_fingerprint"]):
        raise CoreError("INVALID", "ROOT_FINGERPRINT_INVALID", "invalid root_fingerprint")
    if state["owner_context"]["root_fingerprint"] != root_fingerprint(root):
        raise CoreError("MISMATCH", "ROOT_FINGERPRINT_MISMATCH", "state root binding differs")
    if check_owner and (state["task_id"] != args.task_id or state["owner_context"]["environment"] != args.environment or state["owner_context"]["context_key"] != args.context_key):
        raise CoreError("MISMATCH", "OWNER_MISMATCH", "task or owner context differs")
    if isinstance(state.get("generation"), bool) or not isinstance(state.get("generation"), int) or state["generation"] < 1:
        raise CoreError("INVALID", "GENERATION_INVALID", "generation must be positive")
    validate_timestamp(state.get("created_at"), "created_at")
    validate_timestamp(state.get("updated_at"), "updated_at")
    text_limit(state.get("phase"), "phase")
    active = state.get("active_item_id")
    if active is not None:
        valid_id(active, "active_item_id")
    text_limit(state.get("next_action"), "next_action")
    roots = state.get("artifact_roots")
    if not isinstance(roots, list) or any(not isinstance(x,str) for x in roots) or len(set(roots)) != len(roots):
        raise CoreError("INVALID", "ARTIFACT_ROOTS_INVALID", "invalid artifact_roots")
    resolved_roots: List[Path] = []
    for path in roots:
        p = Path(path) if isinstance(path, str) else None
        if p is None or not p.is_absolute() or (external_io and not resolved(p).is_dir()):
            raise CoreError("INVALID", "ARTIFACT_ROOT_INVALID", "artifact root must be an existing directory")
        resolved_roots.append(resolved(p) if external_io else p)
    items = state.get("items")
    if not isinstance(items, list):
        raise CoreError("INVALID", "ITEMS_INVALID", "invalid items")
    item_ids = set()
    for item in items:
        exact_keys(item, {"item_id", "summary", "progress", "basis", "artifact_refs", "receipt_refs", "updated_at"}, "item")
        iid = valid_id(item.get("item_id"), "item_id")
        if iid in item_ids:
            raise CoreError("INVALID", "DUPLICATE_ID", "duplicate item_id")
        item_ids.add(iid)
        text_limit(item.get("summary"), "summary")
        if item.get("progress") not in PROGRESS or item.get("basis") not in BASIS:
            raise CoreError("INVALID", "ITEM_VALUE_INVALID", "invalid item progress or basis")
        validate_timestamp(item.get("updated_at"), "item.updated_at")
        if not isinstance(item.get("artifact_refs"), list):
            raise CoreError("INVALID", "ARTIFACT_REFS_INVALID", "invalid artifact_refs")
        if not isinstance(item.get("receipt_refs"), list):
            raise CoreError("INVALID", "RECEIPT_REFS_INVALID", "invalid receipt_refs")
        artifact_ids=set()
        for ref in item["artifact_refs"]:
            exact_keys(ref, {"artifact_id", "path", "role", "sha256", "bytes", "observed_at"}, "artifact_ref")
            aid=valid_id(ref.get("artifact_id"), "artifact_id")
            if aid in artifact_ids: raise CoreError("INVALID","DUPLICATE_ID","duplicate artifact_id in item")
            artifact_ids.add(aid)
            if not isinstance(ref.get("path"), str) or not isinstance(ref.get("role"),str) or not isinstance(ref.get("sha256"),str) or not HEX64_RE.fullmatch(ref["sha256"]) or type(ref.get("bytes")) is not int or ref["bytes"] < 0:
                raise CoreError("INVALID", "ARTIFACT_REF_INVALID", "invalid artifact reference")
            validate_timestamp(ref.get("observed_at"), "artifact_ref.observed_at")
            ap = resolved(ref["path"]) if external_io else Path(ref["path"])
            if not ap.is_absolute() or not any(inside(ap, ar) if external_io else lexical_inside(ap, ar) for ar in resolved_roots):
                raise CoreError("INVALID", "ARTIFACT_OUTSIDE_ROOT", "artifact is outside artifact_roots")
        for ref in item["receipt_refs"]:
            exact_keys(ref, {"receipt_id", "path", "sha256"}, "receipt_ref")
            valid_id(ref.get("receipt_id"), "receipt_id")
            if not isinstance(ref.get("path"), str) or Path(ref["path"]).is_absolute() or "\\" in ref["path"] or ".." in Path(ref["path"]).parts or not HEX64_RE.fullmatch(ref.get("sha256", "")):
                raise CoreError("INVALID", "RECEIPT_REF_INVALID", "invalid receipt reference")
    if active is not None and active not in item_ids:
        raise CoreError("INVALID", "ACTIVE_ITEM_MISSING", "active item does not exist")
    unresolved = state.get("unresolved")
    if not isinstance(unresolved, list):
        raise CoreError("INVALID", "UNRESOLVED_INVALID", "invalid unresolved")
    unresolved_ids = set()
    for entry in unresolved:
        exact_keys(entry, {"unresolved_id", "summary", "affects_item_ids", "basis", "unlock_condition", "updated_at"}, "unresolved")
        uid = valid_id(entry.get("unresolved_id"), "unresolved_id")
        if uid in unresolved_ids:
            raise CoreError("INVALID", "DUPLICATE_ID", "duplicate unresolved_id")
        unresolved_ids.add(uid)
        text_limit(entry.get("summary"), "unresolved.summary")
        text_limit(entry.get("unlock_condition"), "unresolved.unlock_condition")
        if entry.get("basis") not in {"UNVERIFIED", "AI_DECLARED"} or not isinstance(entry.get("affects_item_ids"), list):
            raise CoreError("INVALID", "UNRESOLVED_VALUE_INVALID", "invalid unresolved value")
        for iid in entry["affects_item_ids"]:
            valid_id(iid,"unresolved.affects_item_id")
            if iid not in item_ids:
                raise CoreError("INVALID", "UNRESOLVED_ITEM_MISSING", "unresolved references unknown item")
        validate_timestamp(entry.get("updated_at"), "unresolved.updated_at")
    authorities = state.get("authority_refs")
    if not isinstance(authorities, list):
        raise CoreError("INVALID", "AUTHORITIES_INVALID", "invalid authority_refs")
    authority_ids = set()
    for ref in authorities:
        exact_keys(ref, {"authority_id", "path", "role", "sha256", "bytes", "observed_at"}, "authority_ref")
        aid = valid_id(ref.get("authority_id"), "authority_id")
        if aid in authority_ids:
            raise CoreError("INVALID", "DUPLICATE_ID", "duplicate authority_id")
        authority_ids.add(aid)
        if not isinstance(ref.get("path"), str) or not isinstance(ref.get("role"), str):
            raise CoreError("INVALID", "AUTHORITY_REF_INVALID", "invalid authority reference")
        if state.get("schema_version")==STATE_SCHEMA_V2 and not Path(ref["path"]).is_absolute(): raise CoreError("INVALID","AUTHORITY_REF_INVALID","authority path must be absolute")
        if ref.get("sha256") is not None and not HEX64_RE.fullmatch(ref["sha256"]):
            raise CoreError("INVALID", "AUTHORITY_HASH_INVALID", "invalid authority hash")
        if ref.get("bytes") is not None and (not isinstance(ref["bytes"], int) or ref["bytes"] < 0):
            raise CoreError("INVALID", "AUTHORITY_BYTES_INVALID", "invalid authority bytes")
        if ref.get("observed_at") is not None:
            validate_timestamp(ref["observed_at"], "authority_ref.observed_at")
    diagnostics = state.get("diagnostics")
    if not isinstance(diagnostics, list):
        raise CoreError("INVALID", "DIAGNOSTICS_INVALID", "invalid diagnostics")
    for diag in diagnostics:
        exact_keys(diag, {"code", "severity", "summary", "item_id", "recorded_at"}, "diagnostic")
        if diag.get("severity") not in {"INFO", "WARNING", "ERROR"}:
            raise CoreError("INVALID", "DIAGNOSTIC_INVALID", "invalid diagnostic severity")
        text_limit(diag.get("summary"), "diagnostic.summary")
        validate_timestamp(diag.get("recorded_at"), "diagnostic.recorded_at")


def _validate_finding(finding: Any) -> None:
    exact_keys(finding, {"code", "severity", "summary", "source_kind", "item_id", "ref_id", "history_id", "path", "expected_sha256", "observed_sha256", "expected_bytes", "observed_bytes", "condition"}, "finding")
    if not isinstance(finding.get("code"), str) or finding.get("severity") not in {"INFO", "WARNING", "ERROR"} or not isinstance(finding.get("summary"), str):
        raise CoreError("INVALID", "FINDING_INVALID", "invalid finding fields")
    if finding.get("source_kind") not in {"ARTIFACT", "RECEIPT", "AUTHORITY", "HISTORY", "RECOVERY", "STATE"}:
        raise CoreError("INVALID", "FINDING_INVALID", "invalid finding source")
    for key in ("item_id", "ref_id", "history_id", "path", "condition"):
        if finding.get(key) is not None and not isinstance(finding[key], str):
            raise CoreError("INVALID", "FINDING_INVALID", f"invalid finding {key}")
    for key in ("expected_sha256", "observed_sha256"):
        if finding.get(key) is not None and (not isinstance(finding[key], str) or not HEX64_RE.fullmatch(finding[key])):
            raise CoreError("INVALID", "FINDING_INVALID", f"invalid finding {key}")
    for key in ("expected_bytes", "observed_bytes"):
        if finding.get(key) is not None and (isinstance(finding[key], bool) or not isinstance(finding[key], int) or finding[key] < 0):
            raise CoreError("INVALID", "FINDING_INVALID", f"invalid finding {key}")


def validate_state(state: Any, root: Path, args: argparse.Namespace, check_owner: bool = True) -> None:
    if not isinstance(state, dict):
        raise CoreError("INVALID", "STATE_INVALID", "state must be an object")
    identity = state.get("owner_context")
    if check_owner and isinstance(identity, dict) and all(k in identity for k in ("environment", "context_key", "root_fingerprint")) and "task_id" in state:
        if identity.get("root_fingerprint") != root_fingerprint(root):
            raise CoreError("MISMATCH", "ROOT_FINGERPRINT_MISMATCH", "state root binding differs")
        if state["task_id"] != args.task_id or identity != owner(args, root):
            raise CoreError("MISMATCH", "OWNER_MISMATCH", "task or owner context differs")
    version = state.get("schema_version")
    if version == "1.0":
        validate_state_v10(state, root, args, check_owner, external_io=False)
        return
    if version != STATE_SCHEMA_V2:
        raise CoreError("INVALID", "SCHEMA_VERSION", "unsupported state schema")
    for field in ("items","unresolved","authority_refs","diagnostics","evidence_history","finding_events","reactivation_events","artifact_roots"):
        if not isinstance(state.get(field),list):
            raise CoreError("INVALID","STATE_V2_SHAPE_INVALID",f"{field} must be an array")
    # The v1 structural validator is read-only. Build only the shallow fields
    # it needs instead of JSON round-tripping a potentially multi-megabyte state.
    projected = dict(state)
    try:
        projected["schema_version"] = "1.0"
        projected.pop("evidence_history")
        projected.pop("finding_events")
        projected.pop("reactivation_events")
        projected["items"] = []
        for item in state["items"]:
            legacy_item = dict(item)
            legacy_item.pop("basis_receipt_id")
            legacy_item["receipt_refs"] = []
            for ref in item["receipt_refs"]:
                legacy_ref = dict(ref)
                legacy_ref.pop("operation_key")
                legacy_ref.pop("committed_generation")
                legacy_ref.pop("retain_current")
                legacy_item["receipt_refs"].append(legacy_ref)
            projected["items"].append(legacy_item)
        projected["unresolved"] = []
        for entry in state["unresolved"]:
            legacy_entry = dict(entry)
            legacy_entry.pop("kind")
            legacy_entry.pop("history_id")
            projected["unresolved"].append(legacy_entry)
    except (KeyError, TypeError, AttributeError) as exc:
        raise CoreError("INVALID", "STATE_V2_SHAPE_INVALID", f"missing v2 state field: {exc}")
    validate_state_v10(projected, root, args, check_owner, external_io=False)
    declared_roots=[Path(x) for x in state["artifact_roots"]]
    exact_keys(state, {"schema_version", "task_id", "owner_context", "generation", "created_at", "updated_at", "phase", "active_item_id", "next_action", "artifact_roots", "items", "unresolved", "authority_refs", "diagnostics", "evidence_history", "finding_events", "reactivation_events"}, "current v2")
    item_map = {item["item_id"]: item for item in state["items"]}
    receipt_owner: dict[str, str] = {}
    for item in state["items"]:
        if "basis_receipt_id" not in item:
            raise CoreError("INVALID", "ITEM_V2_INVALID", "basis_receipt_id is required")
        pin = item["basis_receipt_id"]
        if pin is not None:
            valid_id(pin, "basis_receipt_id")
            if item["basis"] != "MACHINE_VERIFIED" or pin not in {r["receipt_id"] for r in item["receipt_refs"]}:
                raise CoreError("INVALID", "BASIS_RECEIPT_INVALID", "basis receipt must be a current receipt of a MACHINE_VERIFIED item")
        for ref in item["receipt_refs"]:
            exact_keys(ref, {"receipt_id", "path", "sha256", "operation_key", "committed_generation", "retain_current"}, "receipt ref v2")
            rid = valid_id(ref.get("receipt_id"), "receipt_id")
            if rid in receipt_owner:
                raise CoreError("INVALID", "DUPLICATE_ID", "receipt_id must be unique in current references")
            receipt_owner[rid] = item["item_id"]
            key, gen = ref.get("operation_key"), ref.get("committed_generation")
            if (key is None) != (gen is None) or (key is not None and (not isinstance(key, str) or not HEX64_RE.fullmatch(key) or isinstance(gen, bool) or not isinstance(gen, int) or not 1 <= gen <= state["generation"])):
                raise CoreError("INVALID", "RECEIPT_REF_INVALID", "invalid receipt operation metadata")
            if ref["path"] != f"receipts/{rid}.json":
                raise CoreError("INVALID", "RECEIPT_REF_INVALID", "receipt path must match receipt ID")
            if not isinstance(ref.get("retain_current"), bool):
                raise CoreError("INVALID", "RECEIPT_REF_INVALID", "retain_current must be boolean")
    for entry in state["unresolved"]:
        exact_keys(entry, {"unresolved_id", "summary", "affects_item_ids", "basis", "unlock_condition", "updated_at", "kind", "history_id"}, "unresolved v2")
        kind, hid = entry["kind"], entry["history_id"]
        if kind not in {"GENERAL", "AUTHORITY_CHANGE"} or ((kind == "GENERAL") != (hid is None)):
            raise CoreError("INVALID", "UNRESOLVED_KIND_INVALID", "invalid unresolved kind/history link")
        if len(set(entry["affects_item_ids"]))!=len(entry["affects_item_ids"]): raise CoreError("INVALID","UNRESOLVED_DUPLICATE_ITEM","duplicate unresolved affected item")
    for ref in state["authority_refs"]:
        if not Path(ref["path"]).is_absolute() or (ref["sha256"] is None) != (ref["bytes"] is None) or (ref["sha256"] is None) != (ref["observed_at"] is None) or isinstance(ref["bytes"], bool):
            raise CoreError("INVALID", "AUTHORITY_REF_INVALID", "authority observation fields must be consistently typed and present")
    history_ids: set[str] = set()
    history_generation = 0
    history_map: dict[str, dict] = {}
    for entry in state["evidence_history"]:
        exact_keys(entry, {"history_id", "kind", "item_id", "reference", "reason", "retired_at", "retired_generation", "successor", "retained_copy"}, "history")
        hid = valid_id(entry.get("history_id"), "history_id")
        if hid in history_ids:
            raise CoreError("INVALID", "DUPLICATE_ID", "duplicate history_id")
        history_ids.add(hid); history_map[hid] = entry
        kind, iid, ref = entry.get("kind"), entry.get("item_id"), entry.get("reference")
        expected_ref_keys = {"ARTIFACT": {"artifact_id", "path", "role", "sha256", "bytes", "observed_at"}, "RECEIPT": {"receipt_id", "path", "sha256", "operation_key", "committed_generation", "retain_current"}, "AUTHORITY": {"authority_id", "path", "role", "sha256", "bytes", "observed_at"}}
        if kind not in expected_ref_keys or not isinstance(ref, dict):
            raise CoreError("INVALID", "HISTORY_INVALID", "invalid history kind/reference")
        exact_keys(ref, expected_ref_keys[kind], "history reference")
        if kind == "AUTHORITY":
            if iid is not None: raise CoreError("INVALID", "HISTORY_INVALID", "authority history item_id must be null")
        elif iid not in item_map:
            raise CoreError("INVALID", "HISTORY_INVALID", "history item does not exist")
        valid_id(ref["artifact_id"] if kind == "ARTIFACT" else ref["receipt_id"] if kind == "RECEIPT" else ref["authority_id"], "history ref id")
        if kind=="ARTIFACT":
            if not isinstance(ref.get("path"),str) or not Path(ref["path"]).is_absolute() or not isinstance(ref.get("role"),str) or not isinstance(ref.get("sha256"),str) or not HEX64_RE.fullmatch(ref["sha256"]) or isinstance(ref.get("bytes"),bool) or not isinstance(ref.get("bytes"),int) or ref["bytes"]<0: raise CoreError("INVALID","HISTORY_INVALID","invalid historical artifact reference")
            if not any(lexical_inside(Path(ref["path"]),ar) for ar in declared_roots): raise CoreError("INVALID","ARTIFACT_OUTSIDE_ROOT","historical artifact outside artifact_roots")
            validate_timestamp(ref.get("observed_at"),"history.artifact.observed_at")
        elif kind=="AUTHORITY":
            if not isinstance(ref.get("path"),str) or not Path(ref["path"]).is_absolute() or not isinstance(ref.get("role"),str): raise CoreError("INVALID","HISTORY_INVALID","invalid historical authority reference")
            if ref.get("sha256") is None:
                if ref.get("bytes") is not None or ref.get("observed_at") is not None: raise CoreError("INVALID","HISTORY_INVALID","unobserved authority fields must all be null")
            else:
                if not HEX64_RE.fullmatch(ref["sha256"]) or isinstance(ref.get("bytes"),bool) or not isinstance(ref.get("bytes"),int) or ref["bytes"]<0: raise CoreError("INVALID","HISTORY_INVALID","invalid historical authority fingerprint")
                validate_timestamp(ref.get("observed_at"),"history.authority.observed_at")
        else:
            if not isinstance(ref.get("path"),str) or Path(ref["path"]).is_absolute() or "\\" in ref["path"] or ".." in Path(ref["path"]).parts or not ref["path"].startswith("receipts/") or not HEX64_RE.fullmatch(ref.get("sha256","")): raise CoreError("INVALID","HISTORY_INVALID","invalid historical receipt reference")
            if (ref.get("operation_key") is None)!=(ref.get("committed_generation") is None) or (ref.get("operation_key") is not None and (not HEX64_RE.fullmatch(ref["operation_key"]) or isinstance(ref["committed_generation"],bool) or not isinstance(ref["committed_generation"],int) or not 1<=ref["committed_generation"]<=state["generation"])) or not isinstance(ref.get("retain_current"),bool): raise CoreError("INVALID","HISTORY_INVALID","invalid historical receipt metadata")
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip(): raise CoreError("INVALID", "HISTORY_INVALID", "history reason is required")
        validate_timestamp(entry.get("retired_at"), "history.retired_at")
        gen = entry.get("retired_generation")
        if isinstance(gen, bool) or not isinstance(gen, int) or not 1 <= gen <= state["generation"] or gen < history_generation: raise CoreError("INVALID", "HISTORY_INVALID", "invalid history generation ordering")
        history_generation = gen
        succ = entry.get("successor")
        if succ is not None:
            exact_keys(succ, {"kind", "item_id", "ref_id", "reference_sha256"}, "history successor")
            if succ.get("kind") != kind or succ.get("item_id") != iid or not isinstance(succ.get("reference_sha256"), str) or not HEX64_RE.fullmatch(succ["reference_sha256"]): raise CoreError("INVALID", "HISTORY_SUCCESSOR_INVALID", "invalid history successor")
            valid_id(succ.get("ref_id"), "successor.ref_id")
        retained = entry.get("retained_copy")
        if retained is not None:
            exact_keys(retained, {"path", "sha256", "bytes"}, "retained_copy")
            if kind not in {"ARTIFACT", "AUTHORITY"} or not isinstance(retained.get("path"), str) or retained.get("sha256") != ref.get("sha256") or retained.get("bytes") != ref.get("bytes"):
                raise CoreError("INVALID", "RETAINED_COPY_INVALID", "retained copy must match observed artifact/authority")
            if not Path(retained["path"]).is_absolute() or isinstance(retained["bytes"],bool) or not isinstance(retained["bytes"],int) or retained["bytes"]<0 or not isinstance(retained["sha256"],str) or not HEX64_RE.fullmatch(retained["sha256"]): raise CoreError("INVALID","RETAINED_COPY_INVALID","invalid retained copy fingerprint")
            if not any(lexical_inside(Path(retained["path"]),ar) for ar in declared_roots): raise CoreError("INVALID","RETAINED_COPY_INVALID","retained copy outside artifact_roots")
    for entry in state["unresolved"]:
        if entry["kind"] == "AUTHORITY_CHANGE" and (entry["history_id"] not in history_map or history_map[entry["history_id"]]["kind"] != "AUTHORITY"):
            raise CoreError("INVALID", "UNRESOLVED_KIND_INVALID", "authority change must refer to authority history")
    finding_generation = 0
    finding_ids=set(); finding_open:dict[str,str]={}
    for entry in state["finding_events"]:
        exact_keys(entry, {"event_id", "scope_key", "observation_sha256", "event", "finding", "recorded_at", "generation", "reason"}, "finding event")
        valid_id(entry.get("event_id"), "event_id")
        if entry["event_id"] in finding_ids: raise CoreError("INVALID","DUPLICATE_ID","duplicate finding event id")
        finding_ids.add(entry["event_id"])
        for key in ("scope_key", "observation_sha256"):
            if not isinstance(entry.get(key), str) or not HEX64_RE.fullmatch(entry[key]): raise CoreError("INVALID", "FINDING_EVENT_INVALID", f"invalid {key}")
        if entry.get("event") not in {"OPEN", "CHANGE", "RESOLVE"}: raise CoreError("INVALID", "FINDING_EVENT_INVALID", "invalid event type")
        _validate_finding(entry.get("finding")); validate_timestamp(entry.get("recorded_at"), "finding_event.recorded_at")
        if entry["scope_key"]!=_finding_scope_key(entry["finding"]) or entry["observation_sha256"]!=_finding_observation_hash(entry["finding"]): raise CoreError("INVALID","FINDING_EVENT_HASH_INVALID","finding event hashes do not match its content")
        prior=finding_open.get(entry["scope_key"])
        if entry["event"]=="OPEN":
            if prior is not None: raise CoreError("INVALID","FINDING_EVENT_SEQUENCE_INVALID","OPEN requires no active finding")
            finding_open[entry["scope_key"]]=entry["observation_sha256"]
        elif entry["event"]=="CHANGE":
            if prior is None or prior==entry["observation_sha256"]: raise CoreError("INVALID","FINDING_EVENT_SEQUENCE_INVALID","CHANGE requires a changed active finding")
            finding_open[entry["scope_key"]]=entry["observation_sha256"]
        else:
            if prior is None or prior!=entry["observation_sha256"]: raise CoreError("INVALID","FINDING_EVENT_SEQUENCE_INVALID","RESOLVE requires the active observation")
            finding_open.pop(entry["scope_key"],None)
        gen = entry.get("generation")
        if isinstance(gen, bool) or not isinstance(gen, int) or not 1 <= gen <= state["generation"] or gen < finding_generation: raise CoreError("INVALID", "FINDING_EVENT_INVALID", "invalid event generation ordering")
        finding_generation = gen
        if entry.get("reason") is not None and not isinstance(entry.get("reason"), str): raise CoreError("INVALID", "FINDING_EVENT_INVALID", "invalid event reason")
    reactivation_generation = 0
    reactivation_ids=set()
    for entry in state["reactivation_events"]:
        exact_keys(entry, {"reactivation_id", "history_id", "kind", "item_id", "source", "reference", "recorded_at", "generation"}, "reactivation event")
        rid, hid, kind = valid_id(entry.get("reactivation_id"), "reactivation_id"), entry.get("history_id"), entry.get("kind")
        if rid in reactivation_ids: raise CoreError("INVALID", "DUPLICATE_ID", "duplicate reactivation_id")
        reactivation_ids.add(rid)
        if hid not in history_map or kind != history_map[hid]["kind"] or entry.get("item_id") != history_map[hid]["item_id"] or entry.get("source") not in {"original", "retained"}:
            raise CoreError("INVALID", "REACTIVATION_INVALID", "reactivation event does not match history")
        if entry["source"] == "retained" and history_map[hid].get("retained_copy") is None: raise CoreError("INVALID", "REACTIVATION_INVALID", "retained source has no retained copy")
        history=history_map[hid]; ref=entry.get("reference"); original=history["reference"]
        if not isinstance(ref,dict) or set(ref) != set(original):
            raise CoreError("INVALID","REACTIVATION_INVALID","reactivation reference shape differs")
        identity_key={"ARTIFACT":"artifact_id","AUTHORITY":"authority_id","RECEIPT":"receipt_id"}[kind]
        if ref.get(identity_key)!=original.get(identity_key) or ref.get("sha256")!=original.get("sha256") or ref.get("bytes")!=original.get("bytes"):
            raise CoreError("INVALID","REACTIVATION_INVALID","reactivation reference identity differs")
        validate_timestamp(entry.get("recorded_at"), "reactivation_event.recorded_at")
        gen = entry.get("generation")
        if isinstance(gen, bool) or not isinstance(gen, int) or not history_map[hid]["retired_generation"] < gen <= state["generation"] or gen < reactivation_generation: raise CoreError("INVALID", "REACTIVATION_INVALID", "invalid reactivation generation")
        reactivation_generation=gen


def read_current(root: Path, args: argparse.Namespace) -> Tuple[bytes, dict]:
    current = state_paths(root)["current"]
    if not current.exists():
        raise CoreError("ABSENT", "STATE_ABSENT", "current.json is not initialized")
    if not current.is_file():
        raise CoreError("INVALID", "CURRENT_PATH_INVALID", "current.json is not a regular file")
    raw = current.read_bytes()
    state = parse_json_bytes(raw)
    try:
        validate_state(state, root, args)
    except (KeyError,TypeError,ValueError,AttributeError) as exc:
        raise CoreError("INVALID","STATE_SHAPE_INVALID",f"invalid state structure: {exc}") from exc
    return raw, state


def require_state_cas(args: argparse.Namespace, raw: bytes, state: dict) -> None:
    expected_generation = getattr(args, "expected_generation", None)
    expected_hash = getattr(args, "expected_state_sha256", None)
    if expected_generation is None or expected_hash is None:
        raise CoreError("INVALID", "STATE_PRECONDITION_REQUIRED", "expected generation and state SHA-256 are required", 2)
    if not isinstance(expected_generation, int) or expected_generation < 1 or not isinstance(expected_hash, str) or not HEX64_RE.fullmatch(expected_hash):
        raise CoreError("INVALID", "STATE_PRECONDITION_INVALID", "invalid state precondition", 2)
    if state["generation"] != expected_generation or sha256_bytes(raw) != expected_hash:
        raise CoreError("STALE", "STATE_VERSION_CHANGED", "state generation or SHA-256 changed", 3)


def receipt_path(root: Path, rel: str) -> Path:
    if not isinstance(rel,str) or Path(rel).is_absolute() or "\\" in rel or ".." in Path(rel).parts or not rel.startswith("receipts/"):
        raise CoreError("INVALID", "RECEIPT_PATH_INVALID", "invalid receipt relative path")
    return require_inside(root / rel, root / "receipts")


def _finding(code: str, severity: str, summary: str, source_kind: str, item_id: Optional[str] = None,
             ref_id: Optional[str] = None, history_id: Optional[str] = None, path: Optional[str] = None,
             expected_sha256: Optional[str] = None, observed_sha256: Optional[str] = None,
             expected_bytes: Optional[int] = None, observed_bytes: Optional[int] = None,
             condition: str = "") -> dict:
    return {"code": code, "severity": severity, "summary": summary, "source_kind": source_kind,
            "item_id": item_id, "ref_id": ref_id, "history_id": history_id, "path": path,
            "expected_sha256": expected_sha256, "observed_sha256": observed_sha256,
            "expected_bytes": expected_bytes, "observed_bytes": observed_bytes, "condition": condition}


def reconcile_state(root: Path, state: dict, scope: str = "all", context: Optional[dict] = None) -> Tuple[str, List[dict], List[str]]:
    if scope not in {"current", "all"}:
        raise CoreError("INVALID", "SCOPE_INVALID", "scope must be current or all", 2)
    findings: List[dict] = []
    paths: set[str] = set()
    cache: dict[tuple, tuple[str, int, bytes]] = {}

    def measured(path: Path) -> tuple[str, int, bytes]:
        before = path.stat()
        ctime = before.st_ctime_ns if os.name != "nt" else None
        device, file_id = getattr(before, "st_dev", None), getattr(before, "st_ino", None)
        physical = ("file", device, file_id) if device is not None and file_id not in (None, 0) else ("path", os.path.normcase(os.path.abspath(path)))
        ident = (physical, before.st_size, before.st_mtime_ns, ctime)
        if ident in cache:
            return cache[ident]
        digest, size, raw = sha256_file_stable(path, include_bytes=path.suffix == ".json")
        val = (digest, size, raw); cache[ident] = val
        return val

    def artifact(ref: dict, source: str, item_id: Optional[str], history_id: Optional[str] = None) -> None:
        p = Path(ref["path"])
        try:
            ap = resolved(p)
            roots = [resolved(x) for x in state["artifact_roots"]] if source != "AUTHORITY" else []
            if source != "AUTHORITY" and not any(inside(ap, ar) for ar in roots): raise CoreError("INVALID", "ARTIFACT_OUTSIDE_ROOT", "artifact outside root")
            h, n, _ = measured(ap)
            if h != ref["sha256"] or n != ref["bytes"]:
                findings.append(_finding("ARTIFACT_STALE", "WARNING", "artifact fingerprint differs", source, item_id, ref.get("artifact_id") or ref.get("authority_id"), history_id, str(ap), ref["sha256"], h, ref["bytes"], n, "FINGERPRINT_MISMATCH")); paths.add(str(ap))
        except (OSError, CoreError) as exc:
            code = exc.code if isinstance(exc, CoreError) else "ARTIFACT_MISSING"
            findings.append(_finding(code, "WARNING", str(exc), source, item_id, ref.get("artifact_id") or ref.get("authority_id"), history_id, str(p), ref.get("sha256"), None, ref.get("bytes"), None, "MISSING_OR_UNREADABLE")); paths.add(str(p))

    receipt_cache: dict[str, tuple[Optional[dict], Optional[str]]] = {}
    validated_receipts: dict[tuple[str, str], dict] = {}
    item_index={item["item_id"]:item for item in state["items"]}
    artifact_index={iid:{a["artifact_id"]:a for a in item["artifact_refs"]} for iid,item in item_index.items()}
    def receipt(ref: dict, item_id: str, source: str, history_id: Optional[str] = None) -> None:
        rel = ref["path"]
        try:
            rp = receipt_path(root, rel); h, n, raw = measured(rp)
            if h != ref["sha256"]:
                findings.append(_finding("RECEIPT_STALE", "ERROR", "receipt fingerprint differs", source, item_id, ref["receipt_id"], history_id, rel, ref["sha256"], h, None, n, "RECEIPT_HASH_MISMATCH")); paths.add(rel); return
            if rel in receipt_cache:
                parsed, err = receipt_cache[rel]
            else:
                try:
                    parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=strict_pairs, parse_constant=reject_constant)
                    validate_receipt(parsed, root, lambda path:(measured(path)[0],measured(path)[1]))
                    if parsed.get("task_id") != state["task_id"] or parsed.get("item_id") != item_id:
                        raise CoreError("MISMATCH", "RECEIPT_IDENTITY_MISMATCH", "receipt identity mismatch")
                    err = None
                except (CoreError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    parsed = None; err = f"{getattr(exc, 'code', 'RECEIPT_INVALID')}: {getattr(exc, 'message', str(exc))}"
                receipt_cache[rel] = (parsed, err)
            if err:
                code = err.split(":", 1)[0]
                findings.append(_finding(code, "ERROR", err, source, item_id, ref["receipt_id"], history_id, rel, ref["sha256"], h, None, n, "RECEIPT_INVALID")); paths.add(rel); return
            if parsed.get("task_id") != state["task_id"] or parsed.get("item_id") != item_id or parsed.get("receipt_id") != ref["receipt_id"]:
                findings.append(_finding("RECEIPT_IDENTITY_MISMATCH", "ERROR", "receipt identity differs from reference", source,item_id,ref["receipt_id"],history_id,rel,condition="IDENTITY_MISMATCH"));paths.add(rel);return
            current_item = item_index.get(item_id)
            # Retain parsed current receipts only when basis evaluation can use
            # them. Keeping every parsed receipt duplicates the full receipt
            # set in memory for ordinary AI_DECLARED/MACHINE_OBSERVED states.
            if source == "RECEIPT" and current_item is not None and (ref.get("operation_key") is None or current_item.get("basis") in {"MACHINE_VERIFIED", "MACHINE_OBSERVED"}):
                validated_receipts[(item_id,ref["receipt_id"])]=parsed
            if source == "RECEIPT" and current_item is not None:
                current_artifacts = artifact_index[item_id]
                for af in parsed.get("artifact_fingerprints", []):
                    now = current_artifacts.get(af.get("artifact_id"))
                    if now is None or any(now.get(key) != af.get(key) for key in ("path", "role", "sha256", "bytes")):
                        findings.append(_finding("RECEIPT_ARTIFACT_MISMATCH", "ERROR", "receipt artifact does not match current artifact reference", source, item_id, ref["receipt_id"], history_id, af.get("path"), af.get("sha256"), now.get("sha256") if now else None, af.get("bytes"), now.get("bytes") if now else None, "CURRENT_ARTIFACT_MISMATCH")); paths.add(af.get("path", ""))
        except (OSError, CoreError) as exc:
            code = exc.code if isinstance(exc, CoreError) else "RECEIPT_MISSING"
            findings.append(_finding(code, "ERROR", str(exc), source, item_id, ref["receipt_id"], history_id, rel, ref.get("sha256"), None, None, None, "MISSING_OR_UNREADABLE")); paths.add(rel)

    for item in state["items"]:
        for ref in item["receipt_refs"]: receipt(ref, item["item_id"], "RECEIPT")
        for ref in item["artifact_refs"]: artifact(ref, "ARTIFACT", item["item_id"])
    for ref in state["authority_refs"]:
        if ref["sha256"] is None:
            findings.append(_finding("AUTHORITY_UNOBSERVED", "WARNING", "authority has no measured fingerprint", "AUTHORITY", None, ref["authority_id"], None, ref["path"], condition="UNOBSERVED")); paths.add(ref["path"])
        else: artifact(ref, "AUTHORITY", None)
    if scope == "all" and state.get("schema_version") == STATE_SCHEMA_V2:
        for hist in state["evidence_history"]:
            ref = hist["reference"]
            if hist["kind"] == "RECEIPT": receipt(ref, hist["item_id"], "HISTORY", hist["history_id"])
            elif hist.get("retained_copy") is not None: artifact({**ref, "path": hist["retained_copy"]["path"]}, "HISTORY", hist["item_id"], hist["history_id"])
    findings.sort(key=lambda f: (f.get("source_kind") or "", f.get("item_id") or "", f.get("ref_id") or "", f.get("history_id") or "", f.get("path") or "", f.get("code") or "", f.get("condition") or "", f.get("expected_sha256") or "", f.get("observed_sha256") or ""))
    if any(f["severity"] == "ERROR" and not f["code"].endswith("MISMATCH") for f in findings): result = "INVALID"
    elif any(f["code"].endswith("MISMATCH") for f in findings): result = "MISMATCH"
    elif findings: result = "STALE"
    else: result = "HASH_MATCH"
    if context is not None:
        context["validated_receipts"] = validated_receipts
    return result, findings, sorted(x for x in paths if x)


def order_findings_for_resume(state: dict, findings: List[dict]) -> List[dict]:
    active_id = state.get("active_item_id")
    return [entry for _, entry in sorted(enumerate(findings), key=lambda pair: (0 if pair[1].get("item_id") == active_id and active_id is not None else 1, pair[0]))]


def validate_receipt(receipt: dict, root: Path, measure: Optional[Any] = None) -> None:
    exact_keys(receipt, {"receipt_schema_version", "receipt_id", "task_id", "item_id", "producer", "verification_surface", "command_or_test_id", "argv", "cwd", "started_at", "finished_at", "exit_code", "result", "artifact_fingerprints", "stdout", "stderr", "acceptance"}, "receipt")
    if receipt.get("receipt_schema_version") != SCHEMA_VERSION or not isinstance(receipt.get("producer"),dict) or receipt["producer"].get("kind") != "DEV_STATE_CORE":
        raise CoreError("INVALID", "RECEIPT_SCHEMA_INVALID", "invalid receipt schema or producer")
    valid_id(receipt.get("receipt_id"), "receipt_id")
    valid_id(receipt.get("task_id"), "task_id")
    valid_id(receipt.get("item_id"), "item_id")
    if receipt.get("result") not in RECEIPT_RESULTS:
        raise CoreError("INVALID", "RECEIPT_RESULT_INVALID", "invalid receipt result")
    if not isinstance(receipt.get("producer"),dict) or receipt["producer"].get("kind")!="DEV_STATE_CORE" or not isinstance(receipt["producer"].get("core_version"),str):
        raise CoreError("INVALID","RECEIPT_PRODUCER_INVALID","invalid receipt producer")
    exact_keys(receipt["producer"], {"kind", "core_version"}, "receipt producer")
    for key in ("verification_surface", "command_or_test_id", "cwd"):
        text_limit(receipt.get(key), key)
    if not Path(receipt["cwd"]).is_absolute() or not isinstance(receipt.get("argv"),list) or any(not isinstance(arg,str) for arg in receipt["argv"]):
        raise CoreError("INVALID", "RECEIPT_COMMAND_INVALID", "invalid command fields")
    if receipt.get("exit_code") is not None and type(receipt["exit_code"]) is not int:
        raise CoreError("INVALID", "RECEIPT_ACCEPTANCE_INVALID", "exit_code must be an integer or null")
    if not isinstance(receipt.get("artifact_fingerprints"),list) or not isinstance(receipt.get("acceptance"),dict):
        raise CoreError("INVALID","RECEIPT_ACCEPTANCE_INVALID","invalid receipt evidence fields")
    for artifact_ref in receipt["artifact_fingerprints"]:
        exact_keys(artifact_ref,{"artifact_id","path","role","sha256","bytes","observed_at"},"receipt artifact")
        valid_id(artifact_ref.get("artifact_id"),"artifact_id")
        if not isinstance(artifact_ref.get("path"),str) or not Path(artifact_ref["path"]).is_absolute() or not isinstance(artifact_ref.get("role"),str) or not isinstance(artifact_ref.get("sha256"),str) or not HEX64_RE.fullmatch(artifact_ref["sha256"]) or type(artifact_ref.get("bytes")) is not int or artifact_ref["bytes"] < 0:
            raise CoreError("INVALID","RECEIPT_ARTIFACT_INVALID","invalid artifact fingerprint")
        validate_timestamp(artifact_ref.get("observed_at"),"receipt artifact observed_at")
    exact_keys(receipt["acceptance"],{"success_exit_codes","required_artifact_ids"},"receipt acceptance")
    req=receipt["acceptance"].get("required_artifact_ids"); observed=[x.get("artifact_id") for x in receipt["artifact_fingerprints"] if isinstance(x,dict)]
    codes=receipt["acceptance"].get("success_exit_codes")
    if not isinstance(req,list) or not isinstance(codes,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in codes):
        raise CoreError("INVALID","RECEIPT_ACCEPTANCE_INVALID","invalid receipt acceptance IDs or exit codes")
    req=[valid_id(x,"required_artifact_id") for x in req]; observed=[valid_id(x,"artifact_id") for x in observed]
    if len(set(req))!=len(req) or len(set(observed))!=len(observed): raise CoreError("INVALID","RECEIPT_ACCEPTANCE_INVALID","duplicate receipt artifact id")
    if receipt.get("result")=="PASS" and (receipt.get("exit_code") not in codes or set(req)!=set(observed) or any(receipt[s].get("truncated") for s in ("stdout","stderr"))):
        raise CoreError("INVALID","RECEIPT_PASS_INVALID","PASS does not satisfy its recorded acceptance contract")
    for key in ("started_at", "finished_at"):
        validate_timestamp(receipt.get(key), "receipt." + key)
    for stream in ("stdout", "stderr"):
        obj = receipt.get(stream)
        exact_keys(obj, {"path", "sha256", "bytes", "truncated"}, "receipt." + stream)
        path = receipt_path(root, obj.get("path"))
        if not isinstance(obj.get("sha256"),str) or not HEX64_RE.fullmatch(obj["sha256"]) or type(obj.get("bytes")) is not int or obj["bytes"] < 0 or not isinstance(obj.get("truncated"), bool):
            raise CoreError("INVALID", "RECEIPT_OUTPUT_INVALID", "invalid receipt output")
        if not path.exists():
            raise CoreError("INVALID", "RECEIPT_OUTPUT_MISSING", "receipt output is missing")
        actual_hash, actual_bytes = measure(path) if measure else sha256_file(path)
        if actual_hash != obj["sha256"] or actual_bytes != obj["bytes"]:
            raise CoreError("MISMATCH", "RECEIPT_OUTPUT_STALE", "receipt output fingerprint differs")


def result_envelope(operation: str, args: argparse.Namespace, status: str, generation: Optional[int], changed: bool, diagnostics: List[Any], data: dict) -> dict:
    return {"result_schema_version": "1.0", "operation": operation, "status": status, "task_id": args.task_id, "generation": generation, "changed": changed, "diagnostics": diagnostics, "data": data}


def emit(value: dict, exit_code: int = 0) -> int:
    raw = compact_json(value)
    sys.stdout.buffer.write(raw + b"\n")
    sys.stdout.flush()
    return exit_code


def load_spec(args: argparse.Namespace, allowed: set[str]) -> dict:
    spec = read_json(resolved(args.spec))
    try:
        check_prohibited(spec)
        exact_keys(spec, allowed, "operation spec")
    except CoreError as exc:
        if exc.exit_code == 1:
            raise CoreError(exc.status, exc.code, exc.message, 2, exc.data)
        raise
    if spec.get("spec_version") != SCHEMA_VERSION:
        raise CoreError("INVALID", "SPEC_VERSION", "unsupported spec_version", 2)
    for key in ("artifact_roots", "items", "unresolved", "authority_declarations", "upsert_items", "upsert_unresolved", "resolve_unresolved_ids", "declare_authority_refs", "remove_authority_ids", "artifacts", "authority_ids", "required_artifacts", "references"):
        if key in spec and not isinstance(spec[key], list):
            raise CoreError("INVALID", "SPEC_VALUE_INVALID", f"{key} must be an array", 2)
    return spec


def build_item(raw: dict, timestamp: str) -> dict:
    exact_keys(raw, {"item_id", "summary", "progress", "basis"}, "item spec")
    iid = valid_id(raw.get("item_id"), "item_id")
    text_limit(raw.get("summary"), "summary")
    if raw.get("progress") not in PROGRESS or raw.get("basis") not in {"UNVERIFIED", "AI_DECLARED"}:
        raise CoreError("INVALID", "ITEM_SPEC_INVALID", "invalid item spec", 2)
    return {"item_id": iid, "summary": raw["summary"], "progress": raw["progress"], "basis": raw["basis"], "artifact_refs": [], "receipt_refs": [], "updated_at": timestamp}


def build_unresolved(raw: dict, item_ids: set[str], timestamp: str) -> dict:
    exact_keys(raw, {"unresolved_id", "summary", "affects_item_ids", "basis", "unlock_condition"}, "unresolved spec")
    uid = valid_id(raw.get("unresolved_id"), "unresolved_id")
    text_limit(raw.get("summary"), "unresolved.summary")
    text_limit(raw.get("unlock_condition"), "unresolved.unlock_condition")
    if raw.get("basis") not in {"UNVERIFIED", "AI_DECLARED"} or not isinstance(raw.get("affects_item_ids"), list):
        raise CoreError("INVALID", "UNRESOLVED_SPEC_INVALID", "invalid unresolved spec", 2)
    if any(i not in item_ids for i in raw["affects_item_ids"]):
        raise CoreError("INVALID", "UNRESOLVED_ITEM_MISSING", "unresolved references unknown item", 2)
    if len(set(raw["affects_item_ids"])) != len(raw["affects_item_ids"]):
        raise CoreError("INVALID","DUPLICATE_ID","duplicate affected item ID",2)
    return {"unresolved_id": uid, "summary": raw["summary"], "affects_item_ids": sorted(set(raw["affects_item_ids"])), "basis": raw["basis"], "unlock_condition": raw["unlock_condition"], "updated_at": timestamp}


def authority_decl(raw: dict) -> dict:
    exact_keys(raw, {"authority_id", "path", "role"}, "authority declaration")
    valid_id(raw.get("authority_id"), "authority_id")
    if not isinstance(raw.get("path"), str) or not isinstance(raw.get("role"), str):
        raise CoreError("INVALID", "AUTHORITY_SPEC_INVALID", "invalid authority declaration", 2)
    return {"authority_id": raw["authority_id"], "path": str(resolved(raw["path"])), "role": raw["role"], "sha256": None, "bytes": None, "observed_at": None}


def render_status(state: dict, root: Path, reconciliation: str = "HASH_MATCH") -> bytes:
    active = next((i for i in state["items"] if i["item_id"] == state["active_item_id"]), None)
    lines = ["# DEV_STATE STATUS", "NON_AUTHORITATIVE_DERIVED_VIEW", "", f"Task: {state['task_id']}", f"Generation: {state['generation']}", f"Integrity: {reconciliation}", f"Phase: {state['phase']}", f"Active item: {active['item_id'] if active else 'none'}", f"Progress / basis: {(active['progress'] + ' / ' + active['basis']) if active else 'none'}", f"Next action: {state['next_action']}", f"Blocked: {sum(1 for i in state['items'] if i['progress'] == 'BLOCKED')}", f"Unresolved: {len(state['unresolved'])}", f"Canonical state: {root / 'current.json'}", ""]
    lines.insert(5,f"State SHA-256: {file_sha256_or_none(root/'current.json')}")
    return "\n".join(lines).encode("utf-8")


def file_sha256_or_none(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    return sha256_file(path)[0]


def commit_uncertain(message: str) -> CoreError:
    return CoreError("FAILED", "COMMIT_STATE_UNCERTAIN", message, 4)


def finish_pending_commit(root: Path, args: Optional[argparse.Namespace] = None) -> None:
    paths = state_paths(root)
    marker_path = root / ".pending-commit.json"
    if not marker_path.exists():
        return
    try:
        marker = read_json(marker_path)
        exact_keys(marker, {"journal_version", "task_id", "owner_context", "stage_id", "before_current_sha256", "before_previous_sha256", "candidate_current_sha256", "required_previous_sha256", "replace_previous"}, "pending commit")
        if marker.get("journal_version") != 1 or not re.fullmatch(r"state-commit-[0-9a-f]{32}", str(marker.get("stage_id", ""))):
            raise commit_uncertain("pending commit marker is invalid")
        valid_hash_or_none = lambda value: value is None or (isinstance(value, str) and HEX64_RE.fullmatch(value) is not None)
        for field in ("before_current_sha256", "before_previous_sha256", "candidate_current_sha256", "required_previous_sha256"):
            if not valid_hash_or_none(marker.get(field)):
                raise commit_uncertain("pending commit marker contains an invalid hash")
        if not isinstance(marker.get("task_id"), str) or not isinstance(marker.get("owner_context"), dict):
            raise commit_uncertain("pending commit identity is invalid")
        valid_id(marker["task_id"], "task_id")
        owner_context = marker["owner_context"]
        exact_keys(owner_context, {"environment", "context_key", "root_fingerprint"}, "pending commit owner")
        if owner_context.get("environment") not in ENVIRONMENTS or not isinstance(owner_context.get("context_key"), str) or owner_context.get("root_fingerprint") != root_fingerprint(root):
            raise commit_uncertain("pending commit owner does not match the state root")
        if args is not None and (marker["task_id"] != args.task_id or owner_context != owner(args,root)):
            raise CoreError("MISMATCH", "OWNER_MISMATCH", "pending commit belongs to another owner")
        stage_args = args or argparse.Namespace(task_id=marker["task_id"], environment=owner_context["environment"], context_key=owner_context["context_key"])
        classification = recovery_info(root, stage_args)
        phase = classification["pending_commit_phase"]
        if phase == "COMMIT_STATE_UNCERTAIN" or any(classification[k].get("error_code") in {"OWNER_MISMATCH","ROOT_FINGERPRINT_MISMATCH"} for k in ("current","previous")):
            raise commit_uncertain("pending commit has no valid recovery classification")
        stage = paths["staging"] / marker["stage_id"]
        if not inside(resolved(stage),root):
            raise commit_uncertain("pending stage escapes state root")
        if phase == "CURRENT_COMMITTED_NEEDS_PREVIOUS":
            previous_bytes=(stage / "previous.json").read_bytes()
            if sha256_bytes(previous_bytes)!=marker["required_previous_sha256"]:
                raise commit_uncertain("verified previous stage changed before replacement")
            write_bytes_atomic(paths["previous"],previous_bytes)
            if file_sha256_or_none(paths["previous"])!=marker["required_previous_sha256"]:
                raise commit_uncertain("previous replacement did not match committed transaction")
        elif phase not in {"BEFORE_CURRENT_COMMIT","CURRENT_COMMITTED_COMPLETE"}:
            raise commit_uncertain("unsupported recovery classification")
        marker_path.unlink()
        if stage.exists():
            shutil.rmtree(stage,ignore_errors=True)
    except CoreError as exc:
        if exc.code in {"COMMIT_STATE_UNCERTAIN","OWNER_MISMATCH"}:
            raise
        raise commit_uncertain(f"pending commit marker or stage is invalid: {exc.code}: {exc.message}")
    except Exception as exc:
        raise commit_uncertain(f"could not reconcile pending commit: {exc}")


def commit_state(root: Path, old_bytes: Optional[bytes], new_state: dict, receipt_files: Optional[List[Tuple[Path, bytes | Path]]] = None, create_previous: bool = True, expected_current_sha256: Optional[str] = None) -> None:
    paths = state_paths(root)
    root.mkdir(parents=True, exist_ok=True)
    paths["receipts"].mkdir(parents=True, exist_ok=True)
    paths["staging"].mkdir(parents=True, exist_ok=True)
    finish_pending_commit(root)
    for path, data in receipt_files or []:
        write_immutable(path, data)
    current_bytes = json_bytes(new_state)
    candidate_hash = sha256_bytes(current_bytes)
    before_current = file_sha256_or_none(paths["current"])
    expected_before = expected_current_sha256 if expected_current_sha256 is not None else (sha256_bytes(old_bytes) if old_bytes is not None else None)
    if before_current != expected_before:
        raise CoreError("STALE", "COMMIT_PRECONDITION_CHANGED", "current state changed before commit", 3)
    before_previous = file_sha256_or_none(paths["previous"])
    replace_previous = old_bytes is not None and create_previous
    committed_previous = old_bytes if replace_previous else (paths["previous"].read_bytes() if paths["previous"].exists() else None)
    required_previous = sha256_bytes(committed_previous) if committed_previous is not None else None
    stage_id = "state-commit-" + uuid.uuid4().hex
    stage = paths["staging"] / stage_id
    stage.mkdir(parents=False, exist_ok=False)
    staged_current = stage / "current.json"
    write_bytes_atomic(staged_current, current_bytes)
    if replace_previous and committed_previous is not None:
        write_bytes_atomic(stage / "previous.json", committed_previous)
    if sha256_file(staged_current)[0] != candidate_hash:
        raise CoreError("FAILED", "TEMP_VERIFY_FAILED", "staged current hash differs", 4)
    marker = {
        "journal_version": 1,
        "task_id": new_state["task_id"],
        "owner_context": new_state["owner_context"],
        "stage_id": stage_id,
        "before_current_sha256": before_current,
        "before_previous_sha256": before_previous,
        "candidate_current_sha256": candidate_hash,
        "required_previous_sha256": required_previous,
        "replace_previous": replace_previous,
    }
    write_bytes_atomic(root / ".pending-commit.json", json_bytes(marker))
    try:
        write_bytes_atomic(paths["current"], current_bytes)
    except Exception as exc:
        observed_current = file_sha256_or_none(paths["current"])
        if observed_current == candidate_hash:
            finish_pending_commit(root)
            raise CoreError("FAILED", "POST_COMMIT_CURRENT_WRITE_ERROR", f"current state committed but atomic writer reported an error: {exc}", 4, {"committed": True, "generation": new_state["generation"], "state_sha256": candidate_hash})
        finish_pending_commit(root)
        raise CoreError("FAILED", "CURRENT_STATE_NOT_COMMITTED", f"current state was not committed: {exc}", 4, {"committed": False, "generation": new_state["generation"]})
    finish_pending_commit(root)
    try:
        write_bytes_atomic(paths["status"], render_status(new_state, root, "UNVERIFIED"))
    except Exception as exc:
        raise CoreError("FAILED", "POST_COMMIT_STATUS_FAILED", f"state is committed but STATUS.md update failed: {exc}", 4, {"committed": True, "generation": new_state["generation"], "state_sha256": candidate_hash})


def base_data(state: dict, rec: str, findings: List[dict], paths: List[str]) -> dict:
    active = next((i for i in state["items"] if i["item_id"] == state["active_item_id"]), None)
    return {"reconciliation": rec, "phase": state["phase"], "active_item_id": state["active_item_id"], "progress": active["progress"] if active else None, "persisted_basis": active["basis"] if active else None, "effective_basis": "UNVERIFIED" if active and any(f.get("item_id") == active["item_id"] for f in findings) else (active["basis"] if active else None), "next_action": state["next_action"], "counts": {p: sum(1 for i in state["items"] if i["progress"] == p) for p in sorted(PROGRESS)}, "unresolved_count": len(state["unresolved"]), "authority_paths": [r["path"] for r in state["authority_refs"]], "paths_requiring_recheck": paths, "findings": findings, "truncated": False, "omitted_count": 0}


def _legacy_verified_equivalent(item: dict, findings: List[dict], validated_receipts: dict) -> Optional[dict]:
    if any(f.get("item_id") == item["item_id"] and f.get("source_kind") != "HISTORY" for f in findings):
        return None
    refs=item["receipt_refs"]
    if not refs:
        return None
    current_artifacts=tuple(sorted((a["artifact_id"],os.path.normcase(os.path.abspath(a["path"])),a["role"],a["sha256"],a["bytes"]) for a in item["artifact_refs"]))
    contracts=[]
    for ref in refs:
        if ref.get("operation_key") is not None or ref.get("committed_generation") is not None or ref.get("retain_current",False):
            return None
        receipt=validated_receipts.get((item["item_id"],ref["receipt_id"]))
        if not receipt:
            return None
        if receipt.get("result")=="OBSERVED":
            continue
        if receipt.get("result")!="PASS":
            return None
        acceptance=receipt.get("acceptance",{})
        fingerprints=tuple(sorted((a["artifact_id"],os.path.normcase(os.path.abspath(a["path"])),a["role"],a["sha256"],a["bytes"]) for a in receipt.get("artifact_fingerprints",[])))
        if fingerprints!=current_artifacts or tuple(sorted(acceptance.get("required_artifact_ids",[])))!=tuple(sorted(x[0] for x in current_artifacts)):
            return None
        contract=(receipt.get("verification_surface"),receipt.get("command_or_test_id"),tuple(receipt.get("argv",[])),os.path.normcase(os.path.abspath(receipt.get("cwd",""))),tuple(sorted(acceptance.get("success_exit_codes",[]))),tuple(sorted(acceptance.get("required_artifact_ids",[]))),fingerprints)
        contracts.append((ref["receipt_id"],contract,receipt))
    if not contracts or any(row[1]!=contracts[0][1] for row in contracts[1:]):
        return None
    return min(contracts,key=lambda row:row[0])[2] | {"_representative_receipt_id":min(row[0] for row in contracts)}


def basis_results(state: dict, findings: List[dict], validated_receipts: Optional[dict] = None) -> List[dict]:
    validated_receipts=validated_receipts or {}
    invalid_receipts = {f.get("ref_id") for f in findings if f.get("source_kind") == "RECEIPT" and f.get("severity") == "ERROR"}
    invalid_items = {f.get("item_id") for f in findings if f.get("item_id") is not None and f.get("source_kind") != "HISTORY"}
    rows=[]
    for item in state["items"]:
        persisted=item["basis"]; effective=persisted; reason={"MACHINE_VERIFIED":"MATCH","MACHINE_OBSERVED":"MATCH","AI_DECLARED":"DECLARED","UNVERIFIED":"UNVERIFIED"}[persisted]
        pin=item.get("basis_receipt_id") if state.get("schema_version")==STATE_SCHEMA_V2 else None
        candidate_receipt=None
        verification_surface=None; command_or_test_id=None
        if persisted=="MACHINE_VERIFIED":
            if pin is None:
                equivalent=_legacy_verified_equivalent(item,findings,validated_receipts)
                if equivalent is not None:
                    effective="MACHINE_VERIFIED"; reason="MATCH"
                    candidate_receipt=equivalent["_representative_receipt_id"]
                    verification_surface=equivalent.get("verification_surface");command_or_test_id=equivalent.get("command_or_test_id")
                else:
                    effective="UNVERIFIED"; reason="LEGACY_BASIS_UNCERTAIN"
            elif pin in invalid_receipts or item["item_id"] in invalid_items or validated_receipts.get((item["item_id"],pin),{}).get("result") != "PASS":
                effective="UNVERIFIED"; reason="BASIS_RECEIPT_INVALID"
            else:
                reason="MATCH"
                parsed=validated_receipts.get((item["item_id"],pin),{})
                verification_surface=parsed.get("verification_surface");command_or_test_id=parsed.get("command_or_test_id")
        elif item["item_id"] in invalid_items:
            effective="UNVERIFIED"; reason="EVIDENCE_INVALID"
        if item["item_id"] in invalid_items:
            related=[f for f in findings if f.get("item_id")==item["item_id"] and f.get("source_kind")!="HISTORY"]
            effective="UNVERIFIED"; reason="EVIDENCE_INVALID" if any(f["severity"]=="ERROR" for f in related) else "EVIDENCE_STALE"
        pinned=next((r for r in item["receipt_refs"] if r["receipt_id"]==pin),None) if pin else None
        if persisted == "MACHINE_OBSERVED" and effective == "MACHINE_OBSERVED" and not item["artifact_refs"] and not any(r.get("result") == "OBSERVED" for (iid, _),r in validated_receipts.items() if iid == item["item_id"]):
            effective="UNVERIFIED"; reason="OBSERVATION_UNCERTAIN"
        rows.append({"item_id":item["item_id"],"persisted_basis":persisted,"effective_basis":effective,"basis_receipt_id":pin if effective == "MACHINE_VERIFIED" else None,"candidate_receipt_id":candidate_receipt,"verification_surface":verification_surface,"command_or_test_id":command_or_test_id,"reason_code":reason})
    return rows


def retirement_candidates(state: dict, validated_receipts: Optional[dict] = None, findings: Optional[list] = None) -> List[dict]:
    candidates=[]
    validated_receipts=validated_receipts or {}
    stale={(f.get("item_id"),f.get("ref_id")) for f in (findings or []) if f["code"]=="RECEIPT_ARTIFACT_MISMATCH"}
    for item in state["items"]:
        groups: dict[str,list[dict]]={}
        legacy_groups={}
        for ref in item["receipt_refs"]:
            key=ref.get("operation_key")
            if key: groups.setdefault(key,[]).append(ref)
            elif (receipt:=validated_receipts.get((item["item_id"],ref["receipt_id"]))) is not None:
                comparison={k:receipt.get(k) for k in ("verification_surface","command_or_test_id","argv","cwd","acceptance","artifact_fingerprints")}
                comparison["artifact_fingerprints"]=[{k:v for k,v in a.items() if k!="observed_at"} for a in comparison["artifact_fingerprints"]]
                legacy_groups.setdefault(sha256_bytes(compact_json(comparison)),[]).append(ref)
        for refs in groups.values():
            refs.sort(key=lambda r:(r.get("committed_generation") or 0,r["receipt_id"]))
            successor=refs[-1]
            for ref in refs[:-1]:
                if ref["receipt_id"]==item.get("basis_receipt_id"): continue
                candidates.append({"item_id":item["item_id"],"receipt_id":ref["receipt_id"],"reason":"SAME_OPERATION_SUCCESSOR","related_receipt_id_or_null":successor["receipt_id"],"retain_current":ref.get("retain_current",False)})
        for refs in legacy_groups.values():
            refs.sort(key=lambda r:r["receipt_id"])
            if len(refs)>1:
                for ref in refs:
                    if ref["receipt_id"]!=item.get("basis_receipt_id"):
                        candidates.append({"item_id":item["item_id"],"receipt_id":ref["receipt_id"],"reason":"LEGACY_COMPARISON","related_receipt_id_or_null":refs[1 if ref is refs[0] else 0]["receipt_id"],"retain_current":ref.get("retain_current",False)})
        existing={c["receipt_id"] for c in candidates if c["item_id"]==item["item_id"]}
        for ref in item["receipt_refs"]:
            if ref["receipt_id"] not in existing and ref["receipt_id"]!=item.get("basis_receipt_id") and (item["item_id"],ref["receipt_id"]) in stale:
                candidates.append({"item_id":item["item_id"],"receipt_id":ref["receipt_id"],"reason":"STALE_ARTIFACT_REFERENCE","related_receipt_id_or_null":None,"retain_current":ref.get("retain_current",False)})
    return sorted(candidates,key=lambda x:(x["item_id"],x["receipt_id"]))


def op_init(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    paths = state_paths(root)
    if paths["current"].exists():
        raise CoreError("MISMATCH", "STATE_ALREADY_EXISTS", "current.json already exists", 1)
    spec = load_spec(args, {"spec_version", "phase", "active_item_id", "next_action", "artifact_roots", "items", "unresolved", "authority_declarations"})
    timestamp = now_utc()
    items = [build_item(x, timestamp) for x in spec.get("items", [])]
    if len({x["item_id"] for x in items}) != len(items):
        raise CoreError("INVALID", "ITEMS_INVALID", "duplicate items", 2)
    item_ids = {x["item_id"] for x in items}
    unresolved = [build_unresolved(x, item_ids, timestamp) for x in spec.get("unresolved", [])]
    if len({x["unresolved_id"] for x in unresolved}) != len(unresolved):
        raise CoreError("INVALID", "UNRESOLVED_INVALID", "duplicate unresolved entries", 2)
    roots: List[str] = []
    for path in spec.get("artifact_roots", []):
        p = resolved(path)
        if not p.is_dir():
            raise CoreError("INVALID", "ARTIFACT_ROOT_INVALID", f"artifact root does not exist: {p}", 2)
        if norm_path(p) not in {norm_path(Path(x)) for x in roots}:
            roots.append(str(p))
    authorities = [authority_decl(x) for x in spec.get("authority_declarations", [])]
    if len({x["authority_id"] for x in authorities}) != len(authorities):
        raise CoreError("INVALID", "AUTHORITIES_INVALID", "duplicate authorities", 2)
    active = spec.get("active_item_id")
    if active is not None and active not in item_ids:
        raise CoreError("INVALID", "ACTIVE_ITEM_MISSING", "active item does not exist", 2)
    for item in items:
        item["basis_receipt_id"] = None
    for item in items:
        item["receipt_refs"] = []
    for entry in unresolved:
        entry.update({"kind": "GENERAL", "history_id": None})
    state = {"schema_version": STATE_SCHEMA_V2, "task_id": args.task_id, "owner_context": owner(args, root), "generation": 1, "created_at": timestamp, "updated_at": timestamp, "phase": text_limit(spec.get("phase", ""), "phase"), "active_item_id": active, "next_action": text_limit(spec.get("next_action", ""), "next_action"), "artifact_roots": sorted(roots, key=norm_path), "items": sorted(items, key=lambda x: x["item_id"]), "unresolved": sorted(unresolved, key=lambda x: x["unresolved_id"]), "authority_refs": sorted(authorities, key=lambda x: x["authority_id"]), "diagnostics": [], "evidence_history": [], "finding_events": [], "reactivation_events": []}
    validate_state(state, root, args)
    with writer_lock(root):
        finish_pending_commit(root, args)
        if paths["current"].exists():
            raise CoreError("MISMATCH", "STATE_ALREADY_EXISTS", "current.json already exists")
        if paths["previous"].exists() or (root / ".pending-commit.json").exists():
            raise CoreError("BLOCKED", "RECOVERY_REQUIRED", "previous state or pending commit exists")
        commit_state(root, None, state, create_previous=False)
    return result_envelope("init", args, "OK", 1, True, [], {"root": str(root), "current": str(paths["current"]), "committed": True, "generation": 1, "state_sha256":sha256_bytes(json_bytes(state))}), 0


def op_status(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    raw, state = read_current(root, args)
    observed_from=now_utc()
    reconciliation_context={}
    rec, findings, paths = reconcile_state(root, state, args.scope, reconciliation_context)
    observed_until=now_utc()
    findings = order_findings_for_resume(state, findings)
    status = "OK" if rec == "HASH_MATCH" else rec
    data = base_data(state, rec, findings, paths)
    data["diagnostics"] = list(reversed(state["diagnostics"]))
    findings_value = {"scope":args.scope,"findings": findings, "paths_requiring_recheck": sorted(set(paths))}
    rows=basis_results(state,findings,reconciliation_context.get("validated_receipts"))
    active_row=next((x for x in rows if x["item_id"]==state["active_item_id"]),None)
    if active_row is not None:
        data["effective_basis"] = active_row["effective_basis"]
    candidates=retirement_candidates(state,reconciliation_context.get("validated_receipts"),findings)
    candidate_preview=candidates if args.full else [x for x in candidates if x["item_id"]==state.get("active_item_id")][:4]
    history=state.get("evidence_history",[])
    data["observed_from"]=observed_from;data["observed_until"]=observed_until
    data.update({"state_sha256": sha256_bytes(raw),"state_schema_version":state["schema_version"], "detail_version": 2,"scope":args.scope,"observed_from":None,"observed_until":None,"findings_sha256": sha256_bytes(compact_json(findings_value)), "omitted": {"entries": {}, "chars": {}},"findings_total":len(findings),"findings_by_code":{c:sum(1 for f in findings if f["code"]==c) for c in sorted({f["code"] for f in findings})},"current_item_findings_count":sum(1 for f in findings if f.get("item_id")==state.get("active_item_id")),"history_findings_count":sum(1 for f in findings if f.get("source_kind")=="HISTORY"),"evidence_counts":{"current_artifacts":sum(len(i["artifact_refs"]) for i in state["items"]),"current_receipts":sum(len(i["receipt_refs"]) for i in state["items"]),"current_authorities":len(state["authority_refs"]),"history_receipts":sum(1 for h in history if h["kind"]=="RECEIPT"),"retained_copies":sum(1 for h in history if h.get("retained_copy") is not None),"legacy_unretained_paths":sum(1 for h in history if h.get("retained_copy") is None and h["kind"]!="RECEIPT")},"authority_review_required":any(x.get("kind")=="AUTHORITY_CHANGE" for x in state["unresolved"]),"authority_review_count":sum(1 for x in state["unresolved"] if x.get("kind")=="AUTHORITY_CHANGE"),"retirement_candidates":candidate_preview,"retirement_candidate_count":len(candidates),"item_basis_results":rows if args.full else ([active_row] if active_row else []),"effective_basis_counts":{b:sum(1 for x in rows if x["effective_basis"]==b) for b in sorted(BASIS)}})
    if not args.full and len(rows)>len(data["item_basis_results"]): data["omitted"]["entries"]["item_basis_results"]=len(rows)-len(data["item_basis_results"])
    if not args.full and len(candidate_preview)<len(candidates): data["omitted"]["entries"]["retirement_candidates"]=len(candidates)-len(candidate_preview)
    data["observed_from"] = observed_from
    data["observed_until"] = observed_until
    if args.full:
        data["state"] = state
    else:
        for key in ("phase", "next_action"):
            value = data.get(key)
            if isinstance(value, str) and len(value) > 240:
                data["omitted"]["chars"][key] = len(value) - 240
                data[key] = value[:240]
        # Keep the compact view small when possible; full values remain available through detail.
        keys=("findings", "retirement_candidates", "paths_requiring_recheck", "authority_paths", "diagnostics")
        lists={key:data.get(key,[]) for key in keys}
        for key in keys:
            data[key]=[]
        budget=max(0,4096-len(compact_json(result_envelope("status",args,status,state["generation"],False,[],data)))-192)
        for key,seq in lists.items():
            for entry in seq:
                cost=len(compact_json(entry))+1
                if cost>budget and not (key=="findings" and not data[key]): break
                data[key].append(entry);budget=max(0,budget-cost)
            omitted=len(seq)-len(data[key])
            if omitted:
                data["omitted"]["entries"][key]=data["omitted"]["entries"].get(key,0)+omitted
        data["truncated"] = bool(data["omitted"]["entries"] or data["omitted"]["chars"])
        data["omitted_count"] = sum(data["omitted"]["entries"].values())
    env = result_envelope("status", args, status, state["generation"], False, findings if args.full else [], data)
    return env, 0 if status == "OK" else 1


def preview_text(value: str, maximum: int = 240) -> Tuple[str, int]:
    return (value[:maximum], max(0, len(value) - maximum))


def op_resume(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    raw, state = read_current(root, args)
    phase, phase_omitted = preview_text(state["phase"])
    next_action, next_omitted = preview_text(state["next_action"])
    active = next((item for item in state["items"] if item["item_id"] == state["active_item_id"]), None)
    summary, summary_omitted = preview_text(active["summary"]) if active else (None, 0)
    data = {"reconciliation": "UNVERIFIED", "reconciliation_pending": True, "state_sha256": sha256_bytes(raw),"state_schema_version":state["schema_version"], "detail_version": 2, "phase": phase, "next_action": next_action, "active_item_id": state["active_item_id"], "active_item_summary": summary, "progress": active["progress"] if active else None, "persisted_basis": active["basis"] if active else None,"effective_basis":"UNVERIFIED","unresolved_count":len(state["unresolved"]),"authority_review_count":sum(1 for x in state["unresolved"] if x.get("kind")=="AUTHORITY_CHANGE"),"authority_review_required":any(x.get("kind")=="AUTHORITY_CHANGE" for x in state["unresolved"]), "omitted": {"entries": {}, "chars": {k: v for k, v in {"phase": phase_omitted, "next_action": next_omitted, "active_item_summary": summary_omitted}.items() if v}}}
    return result_envelope("resume", args, "OK", state["generation"], False, [], data), 0


def detail_section(state: dict, section: str, item_id: Optional[str]) -> Tuple[str, Optional[str]]:
    mapping = {
        "phase": state["phase"], "next-action": state["next_action"], "items": state["items"],
        "unresolved": state["unresolved"], "artifact-roots": state["artifact_roots"],
        "authority-refs": state["authority_refs"], "diagnostics": state["diagnostics"],
        "history":state.get("evidence_history",[]),"reactivation-events":state.get("reactivation_events",[]),"finding-events":state.get("finding_events",[]),
    }
    if section == "item":
        item = next((x for x in state["items"] if x["item_id"] == item_id), None)
        if item is None:
            raise CoreError("ABSENT", "ITEM_MISSING", "requested item does not exist", 1)
        return compact_json(item).decode("utf-8"), item_id
    if section not in mapping:
        raise CoreError("INVALID", "DETAIL_SECTION_INVALID", "unsupported detail section", 2)
    value = mapping[section]
    return value if isinstance(value, str) else compact_json(value).decode("utf-8"), None


def op_detail(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    raw, state = read_current(root, args)
    current_hash = sha256_bytes(raw)
    if isinstance(args.generation, bool) or args.generation < 1 or not HEX64_RE.fullmatch(args.state_sha256):
        raise CoreError("INVALID", "DETAIL_PRECONDITION_INVALID", "invalid detail generation or state SHA-256", 2)
    if state["generation"] != args.generation or current_hash != args.state_sha256:
        raise CoreError("STALE", "STATE_VERSION_CHANGED", "state generation or SHA-256 changed", 3)
    if isinstance(args.offset, bool) or args.offset < 0 or isinstance(args.page_chars, bool) or not 1 <= args.page_chars <= 4096:
        raise CoreError("INVALID", "DETAIL_RANGE_INVALID", "invalid detail offset or page size", 2)
    findings_hash = None
    section = args.section
    if section == "findings":
        if not args.findings_sha256 or not HEX64_RE.fullmatch(args.findings_sha256):
            raise CoreError("INVALID", "FINDINGS_SHA256_REQUIRED", "findings SHA-256 is required", 2)
        rec, findings, paths = reconcile_state(root, state, args.scope)
        findings = order_findings_for_resume(state, findings)
        full_value = {"scope":args.scope,"findings": findings, "paths_requiring_recheck": sorted(set(paths))}
        findings_hash = sha256_bytes(compact_json(full_value))
        if findings_hash != args.findings_sha256:
            raise CoreError("STALE", "FINDINGS_CHANGED", "reconciliation findings changed", 3)
        content = compact_json(full_value).decode("utf-8")
        item_id = None
    else:
        content, item_id = detail_section(state, section, args.item_id)
    total = len(content)
    if args.offset > total:
        raise CoreError("INVALID", "DETAIL_OFFSET_INVALID", "detail offset exceeds total characters", 2)
    if section == "item" and not args.item_id:
        raise CoreError("INVALID", "ITEM_ID_REQUIRED", "item-id is required for item details", 2)
    if section != "item" and args.item_id is not None:
        raise CoreError("INVALID", "ITEM_ID_UNEXPECTED", "item-id is only valid for item details", 2)
    if section != "findings" and args.scope != "all":
        raise CoreError("INVALID", "SCOPE_UNEXPECTED", "scope applies only to findings details", 2)
    page = content[args.offset:args.offset + args.page_chars]
    next_offset = args.offset + len(page)
    if next_offset >= total:
        next_offset = None
    data = {"state_sha256": current_hash, "section": section, "item_id": item_id, "offset": args.offset, "next_offset": next_offset, "total_chars": total, "content_sha256": sha256_bytes(content.encode("utf-8")), "content": page}
    if findings_hash is not None:
        data["findings_sha256"] = findings_hash
        data["scope"] = args.scope
    return result_envelope("detail", args, "OK", state["generation"], False, [], data), 0


def load_for_mutation(args: argparse.Namespace) -> Tuple[Path, bytes, dict]:
    root = resolved(args.root)
    raw, state = read_current(root, args)
    return root, raw, state


def next_state(state: dict) -> dict:
    state = json.loads(json.dumps(state, ensure_ascii=False))
    state["generation"] += 1
    state["updated_at"] = now_utc()
    return state


def authority_changes(state: dict) -> list[dict]:
    """Report shared-authority changes committed in the current generation."""
    changes=[]
    for history in reversed(state["evidence_history"]):
        if history["retired_generation"] != state["generation"]: break
        if history["kind"]=="AUTHORITY":
            changes.append({"history_id":history["history_id"],"reference":history["reference"],"successor":history["successor"],"reason":history["reason"]})
    for event in reversed(state["reactivation_events"]):
        if event["generation"] != state["generation"]: break
        if event["kind"]=="AUTHORITY":
            history=next(h for h in state["evidence_history"] if h["history_id"]==event["history_id"])
            changes.append({"history_id":history["history_id"],"reference":history["reference"],"successor":event["reference"],"reason":"AUTHORITY_REACTIVATED"})
    return list(reversed(changes))


def apply_update(state: dict, spec: dict, timestamp: str) -> dict:
    exact_keys(spec, {"spec_version", "set", "upsert_items", "upsert_unresolved", "resolve_unresolved_ids", "declare_authority_refs", "remove_authority_ids"}, "update spec")
    def unique_values(values: list, key: str, label: str) -> None:
        seen=set()
        for value in values:
            if not isinstance(value,dict): raise CoreError("INVALID","SPEC_VALUE_INVALID",f"{label} entries must be objects",2)
            ident=valid_id(value.get(key),key)
            if ident in seen: raise CoreError("INVALID","DUPLICATE_ID",f"duplicate {label} identifier",2)
            seen.add(ident)
    unique_values(spec.get("upsert_items",[]) or [],"item_id","upsert_items")
    unique_values(spec.get("upsert_unresolved",[]) or [],"unresolved_id","upsert_unresolved")
    unique_values(spec.get("declare_authority_refs",[]) or [],"authority_id","declare_authority_refs")
    for values,label in ((spec.get("resolve_unresolved_ids",[]) or [],"resolve_unresolved_ids"),(spec.get("remove_authority_ids",[]) or [],"remove_authority_ids")):
        checked=[valid_id(v,label) for v in values]
        if len(set(checked))!=len(checked): raise CoreError("INVALID","DUPLICATE_ID",f"duplicate {label} identifier",2)
    spec = dict(spec)
    spec.setdefault("set", {})
    if not isinstance(spec.get("set", {}), dict):
        raise CoreError("INVALID", "SET_INVALID", "set must be an object", 2)
    exact_keys(spec.get("set", {}), {"phase", "active_item_id", "next_action"}, "set")
    if "phase" in spec["set"]:
        state["phase"] = text_limit(spec["set"]["phase"], "phase")
    if "next_action" in spec["set"]:
        state["next_action"] = text_limit(spec["set"]["next_action"], "next_action")
    if "active_item_id" in spec["set"]:
        if spec["set"]["active_item_id"] is not None:
            valid_id(spec["set"]["active_item_id"], "active_item_id")
        state["active_item_id"] = spec["set"]["active_item_id"]
    items = {i["item_id"]: i for i in state["items"]}
    changed_item_ids: set[str] = set()
    for raw in spec.get("upsert_items", []) or []:
        exact_keys(raw, {"item_id", "summary", "progress", "basis"}, "item update")
        iid = valid_id(raw.get("item_id"), "item_id")
        text_limit(raw.get("summary"), "summary")
        if raw.get("progress") not in PROGRESS or raw.get("basis") not in {"UNVERIFIED", "AI_DECLARED"}:
            raise CoreError("INVALID", "ITEM_SPEC_INVALID", "invalid item update", 2)
        old = items.get(iid, {"item_id": iid, "artifact_refs": [], "receipt_refs": [], **({"basis_receipt_id": None} if state.get("schema_version") == STATE_SCHEMA_V2 else {})})
        changed = any(old.get(k) != raw[k] for k in ("summary", "progress", "basis"))
        if changed:
            old.update({"summary": raw["summary"], "progress": raw["progress"], "basis": raw["basis"], "updated_at": timestamp})
            if "basis_receipt_id" in old:
                old["basis_receipt_id"] = None
        items[iid] = old
        if changed:
            changed_item_ids.add(iid)
    state["items"] = sorted(items.values(), key=lambda x: x["item_id"])
    item_ids = set(items)
    unresolved = {u["unresolved_id"]: u for u in state["unresolved"]}
    for raw in spec.get("upsert_unresolved", []) or []:
        entry = build_unresolved(raw, item_ids, timestamp)
        old_entry = unresolved.get(entry["unresolved_id"])
        if old_entry and old_entry.get("kind") == "AUTHORITY_CHANGE":
            raise CoreError("INVALID", "AUTHORITY_CHANGE_UPDATE_INVALID", "resolve authority changes explicitly", 2)
        entry.update({"kind":"GENERAL", "history_id":None})
        comparable = {k:v for k,v in entry.items() if k != "updated_at"}
        old_comparable = {k:v for k,v in old_entry.items() if k != "updated_at"} if old_entry else None
        if old_comparable != comparable:
            if old_entry and "kind" in old_entry:
                entry.update({"kind": old_entry["kind"], "history_id": old_entry["history_id"]})
            unresolved[entry["unresolved_id"]] = entry
    for uid in spec.get("resolve_unresolved_ids", []) or []:
        valid_id(uid, "unresolved_id")
        unresolved.pop(uid, None)
    state["unresolved"] = sorted(unresolved.values(), key=lambda x: x["unresolved_id"])
    authorities = {a["authority_id"]: a for a in state["authority_refs"]}
    if set(spec.get("remove_authority_ids", [])) & {a["authority_id"] for a in spec.get("declare_authority_refs", [])}:
        raise CoreError("INVALID", "AUTHORITY_OPERATION_CONFLICT", "cannot declare and remove the same authority", 2)
    for raw in spec.get("declare_authority_refs", []) or []:
        entry = authority_decl(raw)
        old = authorities.get(entry["authority_id"])
        if old and old["path"] == entry["path"] and old["role"] == entry["role"]:
            continue
        if old:
            successor={"kind":"AUTHORITY","item_id":None,"ref_id":entry["authority_id"],"reference_sha256":sha256_bytes(compact_json(entry))}
            _retire_into(state,"AUTHORITY",None,entry["authority_id"],"AUTHORITY_REDECLARED",state["generation"],timestamp,successor=successor)
        authorities[entry["authority_id"]] = entry
    for aid in spec.get("remove_authority_ids", []) or []:
        valid_id(aid, "authority_id")
        if aid in authorities:
            _retire_into(state,"AUTHORITY",None,aid,"AUTHORITY_REMOVED",state["generation"],timestamp)
            authorities.pop(aid, None)
    state["authority_refs"] = sorted(authorities.values(), key=lambda x: x["authority_id"])
    state["unresolved"].sort(key=lambda x:x["unresolved_id"])
    if state["active_item_id"] is not None and state["active_item_id"] not in item_ids:
        raise CoreError("INVALID", "ACTIVE_ITEM_MISSING", "active item does not exist", 2)
    for item in state["items"]:
        if item["item_id"] in changed_item_ids and item["basis"] == "MACHINE_VERIFIED":
            item["basis"] = "AI_DECLARED"
    return state


def op_update(args: argparse.Namespace) -> Tuple[dict, int]:
    spec = load_spec(args, {"spec_version", "set", "upsert_items", "upsert_unresolved", "resolve_unresolved_ids", "declare_authority_refs", "remove_authority_ids"})
    root = resolved(args.root)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        require_state_cas(args, old_raw, current)
        if current["schema_version"] != STATE_SCHEMA_V2:
            raise CoreError("BLOCKED", "MIGRATION_REQUIRED", "state schema 1.0 requires explicit migrate before writes")
        before = compact_json(current)
        candidate = apply_update(next_state(current), spec, now_utc())
        candidate["generation"] = current["generation"]
        candidate["updated_at"] = current["updated_at"]
        if compact_json(candidate) == before:
            return result_envelope("update", args, "OK", current["generation"], False, [], {"committed": False, "generation": current["generation"], "state_sha256": sha256_bytes(old_raw)}), 0
        candidate["generation"] = current["generation"] + 1
        candidate["updated_at"] = now_utc()
        validate_state(candidate, root, args)
        commit_state(root, old_raw, candidate)
    data={"committed":True,"generation":candidate["generation"],"state_sha256":sha256_bytes(json_bytes(candidate))}
    if spec.get("declare_authority_refs") or spec.get("remove_authority_ids"):
        data["authority_changes"]=authority_changes(candidate)
    return result_envelope("update", args, "OK", candidate["generation"], True, [], data), 0


def artifact_roots_from(state: dict) -> List[Path]:
    return [resolved(p) for p in state["artifact_roots"]]


def find_artifact_root(path: Path, roots: List[Path]) -> bool:
    return any(inside(path, r) for r in roots)


def make_receipt_id(prefix: str = "r") -> str:
    return f"{prefix}-{dt.datetime.now(dt.timezone.utc):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}"


def empty_stream(root: Path, receipt_id: str, suffix: str) -> Tuple[Path, dict, bytes]:
    rel = f"receipts/{receipt_id}.{suffix}.bin"
    data = b""
    return root / rel, {"path": rel, "sha256": sha256_bytes(data), "bytes": 0, "truncated": False}, data


def build_receipt(root: Path, receipt_id: str, task_id: str, item_id: str, result: str, command_id: str, argv: List[str], cwd: str, started: str, finished: str, exit_code: Optional[int], artifacts: List[dict], stdout_ref: dict, stderr_ref: dict, success_codes: List[int], required_ids: List[str]) -> dict:
    return {"receipt_schema_version": SCHEMA_VERSION, "receipt_id": receipt_id, "task_id": task_id, "item_id": item_id, "producer": {"kind": "DEV_STATE_CORE", "core_version": CORE_VERSION}, "verification_surface": "COMMAND_EXIT_AND_ARTIFACTS", "command_or_test_id": command_id, "argv": argv, "cwd": cwd, "started_at": started, "finished_at": finished, "exit_code": exit_code, "result": result, "artifact_fingerprints": artifacts, "stdout": stdout_ref, "stderr": stderr_ref, "acceptance": {"success_exit_codes": success_codes, "required_artifact_ids": required_ids}}


def op_observe(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    spec = load_spec(args, {"spec_version", "item_id", "artifacts", "authority_ids", "retain_current"})
    if not isinstance(spec.get("retain_current", False), bool): raise CoreError("INVALID", "RETAIN_CURRENT_INVALID", "retain_current must be boolean", 2)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        require_state_cas(args, old_raw, current)
        if current["schema_version"] != STATE_SCHEMA_V2:
            raise CoreError("BLOCKED", "MIGRATION_REQUIRED", "state schema 1.0 requires explicit migrate")
    valid_id(spec.get("item_id"), "item_id")
    if not spec.get("artifacts") and not spec.get("authority_ids"):
        raise CoreError("INVALID", "OBSERVE_EMPTY", "artifacts or authority_ids required", 2)
    item = next((i for i in current["items"] if i["item_id"] == spec["item_id"]), None)
    if item is None:
        raise CoreError("INVALID", "ITEM_MISSING", "observe item does not exist", 2)
    roots = artifact_roots_from(current)
    observed = []
    artifact_ids=set()
    for raw in spec.get("artifacts", []):
        exact_keys(raw, {"artifact_id", "path", "role"}, "observe artifact")
        aid=valid_id(raw.get("artifact_id"),"artifact_id")
        if aid in artifact_ids or not isinstance(raw.get("role"), str):
            raise CoreError("INVALID","OBSERVE_SPEC_INVALID","duplicate artifact ID or invalid role",2)
        artifact_ids.add(aid)
    authority_ids=[valid_id(aid,"authority_id") for aid in spec.get("authority_ids",[])]
    if len(set(authority_ids)) != len(authority_ids):
        raise CoreError("INVALID","DUPLICATE_ID","duplicate authority ID",2)
    for raw in spec.get("artifacts", []) or []:
        exact_keys(raw, {"artifact_id", "path", "role"}, "observe artifact")
        aid = valid_id(raw.get("artifact_id"), "artifact_id")
        ap = resolved(raw.get("path"))
        if not ap.is_file() or not find_artifact_root(ap, roots):
            raise CoreError("INVALID", "ARTIFACT_OUTSIDE_ROOT", "observe artifact is missing or outside allowlist", 2)
        h,n,_=sha256_file_stable(ap)
        observed.append({"artifact_id": aid, "path": str(ap), "role": raw["role"], "sha256": h, "bytes": n, "observed_at": now_utc()})
    authority_updates = {}
    authority_ids_existing = {a["authority_id"] for a in current["authority_refs"]}
    for aid in spec.get("authority_ids", []) or []:
        valid_id(aid, "authority_id")
        if aid not in authority_ids_existing:
            raise CoreError("INVALID", "AUTHORITY_MISSING", f"observe authority does not exist: {aid}", 2)
        authority_updates[aid] = True
    authority_measurements={}
    for authority in current["authority_refs"]:
        if authority["authority_id"] in authority_updates:
            ap=resolved(authority["path"]);hh,nn,_=sha256_file_stable(ap)
            authority_measurements[authority["authority_id"]]={"sha256":hh,"bytes":nn,"path":str(ap),"role":authority["role"]}
    receipt_id = make_receipt_id("r")
    started = now_utc()
    finished = now_utc()
    stdout_path, stdout_ref, stdout_data = empty_stream(root, receipt_id, "stdout")
    stderr_path, stderr_ref, stderr_data = empty_stream(root, receipt_id, "stderr")
    receipt = build_receipt(root, receipt_id, current["task_id"], item["item_id"], "OBSERVED", "observe", [], str(root), started, finished, 0, observed, stdout_ref, stderr_ref, [0], [a["artifact_id"] for a in observed])
    receipt_data = json_bytes(receipt)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        try:
            require_state_cas(args, old_raw, current)
        except CoreError:
            for path,content in ((stdout_path,stdout_data),(stderr_path,stderr_data),(root/f"receipts/{receipt_id}.json",receipt_data)):
                write_immutable(path,content)
            raise CoreError("STALE","GENERATION_CHANGED_DURING_OBSERVE","state changed during observation",3,{"orphan_receipt":f"receipts/{receipt_id}.json"})
        item = next(i for i in current["items"] if i["item_id"] == spec["item_id"])
        changed_artifact=False
        for a in observed:
            old=next((x for x in item["artifact_refs"] if x["artifact_id"]==a["artifact_id"]),None)
            if old is None:
                changed_artifact=True
            if old and (old["path"],old["role"],old["sha256"],old["bytes"]) != (a["path"],a["role"],a["sha256"],a["bytes"]):
                successor={"kind":"ARTIFACT","item_id":item["item_id"],"ref_id":a["artifact_id"],"reference_sha256":sha256_bytes(compact_json(a))}
                _retire_into(current,"ARTIFACT",item["item_id"],a["artifact_id"],"REPLACED_BY_OBSERVE",current["generation"]+1,now_utc(),successor=successor)
                changed_artifact=True
        item=next(i for i in current["items"] if i["item_id"]==spec["item_id"])
        by_id = {a["artifact_id"]: a for a in item["artifact_refs"]}
        by_id.update({a["artifact_id"]: a for a in observed})
        item["artifact_refs"] = sorted(by_id.values(), key=lambda x: x["artifact_id"])
        authority_key=[{"authority_id":aid,"path":authority_measurements[aid]["path"],"role":authority_measurements[aid]["role"]} for aid in sorted(authority_measurements)]
        op_key = hashlib.sha256(compact_json({"kind":"OBSERVE","item_id":item["item_id"],"artifacts":[{"artifact_id":a["artifact_id"],"path":a["path"],"role":a["role"]} for a in sorted(observed,key=lambda x:x["artifact_id"])],"authorities":authority_key})).hexdigest()
        new_ref={"receipt_id": receipt_id, "path": f"receipts/{receipt_id}.json", "sha256": sha256_bytes(receipt_data), "operation_key":op_key, "committed_generation":current["generation"]+1, "retain_current":spec.get("retain_current",False)}
        _supersede_same_operation(current,item["item_id"],op_key,new_ref,current["generation"]+1,now_utc())
        item["receipt_refs"] = sorted(item["receipt_refs"] + [new_ref], key=lambda x: x["receipt_id"])
        if changed_artifact: item["basis"]="MACHINE_OBSERVED";item["basis_receipt_id"]=None
        if item["basis"] != "MACHINE_VERIFIED":
            item["basis"] = "MACHINE_OBSERVED"
        for authority in list(current["authority_refs"]):
            measured=authority_measurements.get(authority["authority_id"])
            if measured:
                if authority["sha256"] is not None and (authority["sha256"]!=measured["sha256"] or authority["bytes"]!=measured["bytes"]):
                    observed_at=now_utc();replacement={**authority,"sha256":measured["sha256"],"bytes":measured["bytes"],"observed_at":observed_at}
                    successor={"kind":"AUTHORITY","item_id":None,"ref_id":authority["authority_id"],"reference_sha256":sha256_bytes(compact_json(replacement))}
                    _retire_into(current,"AUTHORITY",None,authority["authority_id"],"AUTHORITY_REOBSERVED",current["generation"]+1,observed_at,successor=successor)
                    current["authority_refs"].append(replacement)
                else:
                    authority.update({"sha256":measured["sha256"],"bytes":measured["bytes"],"observed_at":now_utc()})
        current["authority_refs"].sort(key=lambda x:x["authority_id"]);current["unresolved"].sort(key=lambda x:x["unresolved_id"])
        candidate = next_state(current)
        validate_state(candidate, root, args)
        commit_state(root, old_raw, candidate, [(stdout_path, stdout_data), (stderr_path, stderr_data), (root / f"receipts/{receipt_id}.json", receipt_data)])
    data={"committed":True,"generation":candidate["generation"],"state_sha256":sha256_bytes(json_bytes(candidate)),"attempt_state":"COMMITTED","receipt_id":receipt_id}
    if spec.get("authority_ids"):
        data["authority_changes"]=authority_changes(candidate)
    return result_envelope("observe", args, "OK", candidate["generation"], True, [], data), 0


def run_verifier(spec: dict, root: Path, current: dict, capture_dir: Path) -> Tuple[str, Optional[int], Path, Path, List[dict], str, str, bool, bool, bool]:
    exact_keys(spec, {"spec_version", "item_id", "verification_surface", "command_or_test_id", "argv", "cwd", "timeout_seconds", "success_exit_codes", "required_artifacts", "stdout_limit_bytes", "stderr_limit_bytes", "retain_current"}, "verify spec")
    valid_id(spec.get("item_id"), "item_id")
    for key in ("verification_surface","command_or_test_id"):
        if not isinstance(spec.get(key),str):
            raise CoreError("INVALID","VERIFY_SPEC_INVALID",f"{key} must be a string",2)
    if not isinstance(spec.get("argv"), list) or not spec["argv"] or any(not isinstance(x, str) or not x for x in spec["argv"]):
        raise CoreError("INVALID", "ARGV_INVALID", "argv must be a non-empty string array", 2)
    if any("\0" in x for x in spec["argv"]):
        raise CoreError("INVALID", "ARGV_INVALID", "argv contains NUL", 2)
    timeout = spec.get("timeout_seconds", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or (isinstance(timeout, float) and not math.isfinite(timeout)) or not 1 <= timeout <= 3600:
        raise CoreError("INVALID", "TIMEOUT_INVALID", "timeout out of range", 2)
    limits = {}
    for stream in ("stdout", "stderr"):
        limit = spec.get(stream + "_limit_bytes", DEFAULT_STREAM_LIMIT)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise CoreError("INVALID", "OUTPUT_LIMIT_INVALID", f"{stream} limit must be a positive integer", 2)
        limits[stream] = limit
    if not isinstance(spec.get("success_exit_codes"), list) or any(not isinstance(x, int) or isinstance(x, bool) for x in spec["success_exit_codes"]):
        raise CoreError("INVALID", "SUCCESS_CODES_INVALID", "invalid success_exit_codes", 2)
    original_cwd=spec.get("cwd")
    cwd = resolved(original_cwd)
    if not cwd.is_dir() or not find_artifact_root(cwd, artifact_roots_from(current)):
        raise CoreError("INVALID", "CWD_OUTSIDE_ROOT", "cwd outside artifact roots", 2)
    required = []
    original_paths={}
    for raw in spec.get("required_artifacts", []) or []:
        exact_keys(raw, {"artifact_id", "path", "role"}, "required artifact")
        aid = valid_id(raw.get("artifact_id"), "artifact_id")
        if aid in original_paths or not isinstance(raw.get("role"),str):
            raise CoreError("INVALID","VERIFY_SPEC_INVALID","duplicate artifact ID or invalid role",2)
        original_paths[aid]=raw["path"]
        path = resolved(raw.get("path"))
        if not find_artifact_root(path, artifact_roots_from(current)):
            raise CoreError("INVALID", "ARTIFACT_OUTSIDE_ROOT", "required artifact outside allowlist", 2)
        required.append((aid, path, raw["role"]))
        raw["path"]=str(path)
    spec["cwd"]=str(cwd)
    capture_dir.mkdir(parents=True, exist_ok=False)
    out_paths = {key: capture_dir / (key + ".bin") for key in ("stdout", "stderr")}
    counts = {key: 0 for key in out_paths}
    truncated = {key: False for key in out_paths}
    reader_errors: List[str] = []
    stop_reason: List[str] = []
    stop_lock = threading.Lock()
    started = now_utc()

    def drain(name: str, pipe: Any) -> None:
        try:
            with out_paths[name].open("wb") as target:
                while True:
                    chunk = os.read(pipe.fileno(), 64 * 1024)
                    if not chunk:
                        break
                    remaining = limits[name] - counts[name]
                    if len(chunk) > remaining:
                        if remaining > 0:
                            target.write(chunk[:remaining])
                            counts[name] += remaining
                        truncated[name] = True
                        with stop_lock:
                            if "OUTPUT_LIMIT" not in stop_reason:
                                stop_reason.append("OUTPUT_LIMIT")
                        break
                    target.write(chunk)
                    counts[name] += len(chunk)
                target.flush()
                os.fsync(target.fileno())
        except Exception as exc:
            with stop_lock:
                reader_errors.append(f"{name}: {exc}")

    try:
        proc = subprocess.Popen(spec["argv"], cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    except OSError as exc:
        out_paths["stdout"].write_bytes(b"")
        out_paths["stderr"].write_bytes(str(exc).encode("utf-8"))
        return "EXEC_ERROR", None, out_paths["stdout"], out_paths["stderr"], [], started, now_utc(), False, False, True
    threads = [threading.Thread(target=drain, args=(name, getattr(proc, name)), daemon=True) for name in ("stdout", "stderr")]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + float(timeout)
    outcome: Optional[str] = None
    while proc.poll() is None:
        if stop_reason or reader_errors:
            outcome = "OUTPUT_LIMIT" if stop_reason else "EXEC_ERROR"
            try:
                proc.terminate()
            except OSError:
                pass
            break
        if time.monotonic() >= deadline:
            outcome = "TIMEOUT"
            try:
                proc.terminate()
            except OSError:
                pass
            break
        time.sleep(0.025)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            outcome = "TIMEOUT"
    for thread in threads:
        thread.join(timeout=2)
    capture_complete = not any(thread.is_alive() for thread in threads) and proc.returncode is not None and not reader_errors
    if not capture_complete:
        outcome = "TIMEOUT"
    if reader_errors and outcome is None:
        outcome = "EXEC_ERROR"
    if stop_reason and outcome is None:
        outcome = "OUTPUT_LIMIT"
    code = proc.returncode
    artifacts: List[dict] = []
    if outcome is None:
        destinations_match = resolved(original_cwd)==cwd and all(resolved(original_paths[aid])==path and find_artifact_root(resolved(path),artifact_roots_from(current)) for aid,path,_ in required)
        result = "PASS" if destinations_match and code in spec["success_exit_codes"] and all(path.is_file() for _, path, _ in required) else "FAIL"
        for aid, path, role in required:
            if destinations_match and path.is_file():
                h, n, _ = sha256_file_stable(path)
                artifacts.append({"artifact_id": aid, "path": str(path), "role": role, "sha256": h, "bytes": n, "observed_at": now_utc()})
    else:
        result = outcome
    return result, code, out_paths["stdout"], out_paths["stderr"], artifacts, started, now_utc(), truncated["stdout"], truncated["stderr"], capture_complete


def managed_inventory(root: Path) -> dict[str, tuple]:
    """Capture state-owned receipt/staging/recovery names and identities quickly."""
    result: dict[str, tuple] = {}
    for top in (root / "receipts", root / ".staging", root / "recovery"):
        if not top.exists():
            result[top.relative_to(root).as_posix()] = ("ABSENT",)
            continue
        for path in [top, *top.rglob("*")]:
            rel = path.relative_to(root).as_posix()
            try:
                st = path.lstat()
            except FileNotFoundError:
                result[rel] = ("VANISHED",)
                continue
            kind = "LINK" if path.is_symlink() else ("DIR" if path.is_dir() else ("FILE" if path.is_file() else "OTHER"))
            result[rel] = (kind, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
                           st.st_ctime_ns if os.name != "nt" else None)
    return result


def op_verify(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        require_state_cas(args, old_raw, current)
        if current["schema_version"] != STATE_SCHEMA_V2:
            raise CoreError("BLOCKED", "MIGRATION_REQUIRED", "state schema 1.0 requires explicit migrate")
    spec = load_spec(args, {"spec_version", "item_id", "verification_surface", "command_or_test_id", "argv", "cwd", "timeout_seconds", "success_exit_codes", "required_artifacts", "stdout_limit_bytes", "stderr_limit_bytes", "retain_current"})
    if not isinstance(spec.get("retain_current", False), bool): raise CoreError("INVALID", "RETAIN_CURRENT_INVALID", "retain_current must be boolean", 2)
    item = next((i for i in current["items"] if i["item_id"] == spec.get("item_id")), None)
    if item is None:
        raise CoreError("INVALID", "ITEM_MISSING", "verify item does not exist", 2)
    receipt_id = make_receipt_id("r")
    capture_dir = state_paths(root)["staging"] / ("verify-" + uuid.uuid4().hex)
    result, exit_code, stdout_stage, stderr_stage, artifacts, started, finished, stdout_truncated, stderr_truncated, capture_complete = run_verifier(spec, root, current, capture_dir)
    if not capture_complete:
        raise CoreError("FAILED", "OUTPUT_CAPTURE_UNCERTAIN", "verifier streams did not close within the bounded drain period; staged evidence preserved", 4, {"staging": str(capture_dir), "process_exit_code": exit_code,"attempt_state":"EXECUTION_UNCERTAIN","result":result})
    stdout_hash, stdout_size = sha256_file(stdout_stage)
    stderr_hash, stderr_size = sha256_file(stderr_stage)
    stdout_path = root / f"receipts/{receipt_id}.stdout.bin"
    stderr_path = root / f"receipts/{receipt_id}.stderr.bin"
    stdout_ref = {"path": f"receipts/{receipt_id}.stdout.bin", "sha256": stdout_hash, "bytes": stdout_size, "truncated": stdout_truncated}
    stderr_ref = {"path": f"receipts/{receipt_id}.stderr.bin", "sha256": stderr_hash, "bytes": stderr_size, "truncated": stderr_truncated}
    required_ids = [x["artifact_id"] for x in spec.get("required_artifacts", [])]
    receipt = build_receipt(root, receipt_id, current["task_id"], item["item_id"], result, spec["command_or_test_id"], spec["argv"], str(resolved(spec["cwd"])), started, finished, exit_code, artifacts, stdout_ref, stderr_ref, spec["success_exit_codes"], required_ids)
    receipt_data = json_bytes(receipt)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        try:
            require_state_cas(args, old_raw, current)
        except CoreError:
            write_immutable(root / f"receipts/{receipt_id}.json", receipt_data)
            write_immutable(stdout_path, stdout_stage)
            write_immutable(stderr_path, stderr_stage)
            shutil.rmtree(capture_dir, ignore_errors=True)
            raise CoreError("STALE", "GENERATION_CHANGED_DURING_VERIFY", "generation or state hash changed while verifier ran", 3, {"orphan_receipt": f"receipts/{receipt_id}.json","attempt_state":"EXECUTED_UNCOMMITTED","result":result})
        item = next(i for i in current["items"] if i["item_id"] == spec["item_id"])
        for a in artifacts:
            old=next((x for x in item["artifact_refs"] if x["artifact_id"]==a["artifact_id"]),None)
            if old and (old["path"],old["role"],old["sha256"],old["bytes"]) != (a["path"],a["role"],a["sha256"],a["bytes"]):
                successor={"kind":"ARTIFACT","item_id":item["item_id"],"ref_id":a["artifact_id"],"reference_sha256":sha256_bytes(compact_json(a))}
                _retire_into(current,"ARTIFACT",item["item_id"],a["artifact_id"],"REPLACED_BY_VERIFY",current["generation"]+1,now_utc(),successor=successor)
        item = next(i for i in current["items"] if i["item_id"] == spec["item_id"])
        by_id = {a["artifact_id"]: a for a in item["artifact_refs"]}
        by_id.update({a["artifact_id"]: a for a in artifacts})
        item["artifact_refs"] = sorted(by_id.values(), key=lambda x: x["artifact_id"])
        op_key = hashlib.sha256(compact_json({"kind":"VERIFY","item_id":item["item_id"],"verification_surface":"COMMAND_EXIT_AND_ARTIFACTS","command_or_test_id":spec["command_or_test_id"],"argv":spec["argv"],"cwd":str(spec["cwd"]),"success_exit_codes":sorted(set(spec["success_exit_codes"])),"required_artifacts":[{"artifact_id":x["artifact_id"],"path":x["path"],"role":x["role"]} for x in sorted(spec.get("required_artifacts",[]),key=lambda x:x["artifact_id"])],"timeout_seconds":spec.get("timeout_seconds",DEFAULT_TIMEOUT),"stdout_limit_bytes":spec.get("stdout_limit_bytes",DEFAULT_STREAM_LIMIT),"stderr_limit_bytes":spec.get("stderr_limit_bytes",DEFAULT_STREAM_LIMIT)})).hexdigest()
        new_ref={"receipt_id": receipt_id, "path": f"receipts/{receipt_id}.json", "sha256": sha256_bytes(receipt_data), "operation_key":op_key, "committed_generation":current["generation"]+1, "retain_current":spec.get("retain_current",False)}
        _supersede_same_operation(current,item["item_id"],op_key,new_ref,current["generation"]+1,now_utc())
        item["receipt_refs"] = sorted(item["receipt_refs"] + [new_ref], key=lambda x: x["receipt_id"])
        if result == "PASS":
            item["basis"] = "MACHINE_VERIFIED"
            item["basis_receipt_id"] = receipt_id
        else:
            item["basis"] = "UNVERIFIED"; item["basis_receipt_id"] = None
        candidate = next_state(current)
        validate_state(candidate, root, args)
        commit_state(root, old_raw, candidate, [(stdout_path, stdout_stage), (stderr_path, stderr_stage), (root / f"receipts/{receipt_id}.json", receipt_data)])
    shutil.rmtree(capture_dir, ignore_errors=True)
    status = "OK" if result == "PASS" else "FAILED"
    stop_reason = result if result in {"OUTPUT_LIMIT", "TIMEOUT", "EXEC_ERROR"} else None
    return result_envelope("verify", args, status, candidate["generation"], True, [], {"committed":True,"generation":candidate["generation"],"state_sha256":sha256_bytes(json_bytes(candidate)),"attempt_state":"COMMITTED","receipt_id": receipt_id, "result": result, "exit_code": exit_code, "timeout_seconds": spec.get("timeout_seconds", DEFAULT_TIMEOUT), "stdout_limit_bytes": spec.get("stdout_limit_bytes", DEFAULT_STREAM_LIMIT), "stderr_limit_bytes": spec.get("stderr_limit_bytes", DEFAULT_STREAM_LIMIT), "stop_reason": stop_reason}), 0 if result == "PASS" else 1


def op_validate(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    with writer_lock(root):
        raw, state = read_current(root, args)
        pair_before={k:file_sha256_or_none(state_paths(root)[k]) for k in ("current","previous")}
        inventory_before=managed_inventory(root) if args.full else None
    recovery_before=recovery_info(root,args) if args.full else None
    if args.full:
        recovery_pair_snapshot={key:recovery_before.get(key,{}).get("sha256") for key in ("current","previous")}
        if recovery_pair_snapshot!=pair_before:
            raise CoreError("STALE","STATE_VERSION_CHANGED","state pair changed during validation snapshot",3)
    rec, findings, paths = reconcile_state(root, state, "all" if args.full else "current")
    evidence_rec=rec
    pair_ok=None; recovery_status=None
    if args.full:
        pair=recovery_before
        cur=pair.get("current",{});prev=pair.get("previous",{})
        pair_ok=pair["recovery_pair_ok"]
        if cur.get("valid"):
            cg=cur.get("generation")
            if cg==1:
                pair_ok = pair_ok and not prev.get("exists")
            elif not prev.get("valid"):
                pair_ok=False
            elif prev.get("owner_context")!=cur.get("owner_context") or prev.get("generation",0)>=cg:
                pair_ok=False
        if not pair_ok:
            code="MISMATCH" if cur.get("valid") and prev.get("valid") and prev.get("owner_context")!=cur.get("owner_context") else "RECOVERY_PAIR_INVALID"
            findings.append(_finding(code,"ERROR","current/previous recovery pair is not valid","RECOVERY",condition="PAIR_INVALID"));paths.append(str(root/"current.json"));recovery_status="INVALID"
        else: recovery_status="OK"
        paths_by_reference = {
            ref["path"]
            for item in state["items"]
            for ref in item["receipt_refs"]
        }
        paths_by_reference.update(h["reference"]["path"] for h in state.get("evidence_history",[]) if h["kind"]=="RECEIPT")
        def include_references(snapshot):
            paths_by_reference.update(ref["path"] for item in snapshot["items"] for ref in item["receipt_refs"])
            paths_by_reference.update(h["reference"]["path"] for h in snapshot.get("evidence_history",[]) if h["kind"]=="RECEIPT")
        if prev.get("valid"):
            include_references(read_state_candidate((root/"previous.json").read_bytes(),root,args))
        recovery_dir=root/"recovery"
        if recovery_dir.exists():
            for entry in recovery_dir.iterdir():
                try:
                    if not inside(resolved(entry),root): continue
                    manifest=read_json(entry/"manifest.json")
                    original=(entry/"original-current.bin").read_bytes()
                    if manifest.get("original_sha256")==sha256_bytes(original) and manifest.get("original_bytes")==len(original) and manifest.get("task_id")==state["task_id"] and manifest.get("owner_context")==state["owner_context"]:
                        include_references(read_state_candidate(original,root,args))
                except (OSError,CoreError,TypeError):
                    pass
        receipts_dir = state_paths(root)["receipts"]
        if receipts_dir.exists():
            for receipt in receipts_dir.glob("*.json"):
                relative = receipt.relative_to(root).as_posix()
                if relative not in paths_by_reference:
                    findings.append({
                        "code": "ORPHAN_RECEIPT",
                        "severity": "WARNING",
                        "summary": f"unreferenced receipt: {relative}",
                    })
                    paths.append(relative)
        marker_path = root / ".pending-commit.json"
        staging_dir = state_paths(root)["staging"]
        if marker_path.exists():
            findings.append({
                "code": "PENDING_COMMIT",
                "severity": "WARNING",
                "summary": "pending transaction exists; use recovery-status before treating validation as complete",
            })
            paths.append(str(marker_path))
        residual=[]
        legacy_copies=[]
        if staging_dir.exists():
            for entry in staging_dir.iterdir():
                if re.fullmatch(r"recovery-[0-9a-f]{32}",entry.name) and entry.is_dir() and inside(resolved(entry),root) and (entry/"invalid-current.json").is_file() and inside(resolved(entry/"invalid-current.json"),root):
                    digest,size=sha256_file(entry/"invalid-current.json")
                    legacy_copies.append({"path":str(entry/"invalid-current.json"),"sha256":digest,"bytes":size,"status":"LEGACY_RECOVERY_COPY_UNVERIFIED"})
                    if any(child.name!="invalid-current.json" for child in entry.iterdir()): residual.append(str(entry))
                else: residual.append(str(entry))
        if residual:
            findings.append({
                "code": "ORPHAN_STAGING",
                "severity": "WARNING",
                "summary": "staging directory contains pending or unadopted entries",
            })
            paths.append(str(staging_dir))
        recovery_dir=root/"recovery"
        if recovery_dir.exists():
            for entry in recovery_dir.iterdir():
                if not entry.is_dir() or not re.fullmatch(r"[0-9a-f]{32}",entry.name):
                    findings.append(_finding("RECOVERY_ENTRY_INVALID","ERROR","unknown recovery entry","RECOVERY",path=str(entry),condition="UNEXPECTED_ENTRY"));paths.append(str(entry));pair_ok=False;continue
                manifest_path=entry/"manifest.json";original_path=entry/"original-current.bin"
                try:
                    manifest=read_json(manifest_path)
                    exact_keys(manifest,{"version","kind","recovery_id","task_id","owner_context","original_sha256","original_bytes","recorded_at","source_previous_sha256"},"recovery manifest")
                    if manifest.get("version")!=1 or manifest.get("kind")!="PRE_RECOVERY_COPY" or manifest.get("recovery_id")!=entry.name or manifest.get("task_id")!=state["task_id"] or manifest.get("owner_context")!=state["owner_context"] or not HEX64_RE.fullmatch(manifest.get("original_sha256","")) or not HEX64_RE.fullmatch(manifest.get("source_previous_sha256","")):
                        raise CoreError("INVALID","RECOVERY_MANIFEST_INVALID","recovery manifest fields differ")
                    oh,on=sha256_file(original_path)
                    if oh!=manifest["original_sha256"] or on!=manifest["original_bytes"]: raise CoreError("MISMATCH","RECOVERY_COPY_MISMATCH","pre-recovery bytes differ from manifest")
                except (OSError,CoreError,TypeError) as exc:
                    findings.append(_finding(getattr(exc,"code","RECOVERY_COPY_INVALID"),"ERROR",str(exc),"RECOVERY",path=str(entry),condition="COPY_INVALID"));paths.append(str(entry));pair_ok=False
        if findings and rec == "HASH_MATCH":
            rec = "STALE"
        findings = findings + [{"code": "FULL_VALIDATION", "severity": "INFO", "summary": "full reference validation completed"}]
    with writer_lock(root):
        pair_after={k:file_sha256_or_none(state_paths(root)[k]) for k in ("current","previous")}
        inventory_after=managed_inventory(root) if args.full else None
    if pair_before!=pair_after or (args.full and inventory_before!=inventory_after):
        raise CoreError("STALE","STATE_VERSION_CHANGED","state pair changed during validation",3)
    if args.full and pair_ok is False:
        rec="MISMATCH" if any(pair.get(k,{}).get("error_code") in {"OWNER_MISMATCH","ROOT_FINGERPRINT_MISMATCH"} for k in ("current","previous")) or pair.get("marker_error_code")=="OWNER_MISMATCH" else "INVALID"
        if pair.get("pending_commit") and rec!="MISMATCH":
            recovery_status=pair["pending_commit_phase"]
            if recovery_status!="COMMIT_STATE_UNCERTAIN":rec="UNVERIFIED"
    status = "OK" if rec == "HASH_MATCH" else rec
    if args.full and pair.get("pending_commit") and rec!="MISMATCH":status="BLOCKED"
    return result_envelope("validate", args, status, state["generation"], False, findings, {"reconciliation": rec,"evidence_reconciliation":evidence_rec,"recovery_pair_ok":pair_ok,"recovery_status":recovery_status,"paths_requiring_recheck": paths, "full": bool(args.full),"legacy_recovery_copies":legacy_copies if args.full else []}), 0 if status == "OK" else 1


def _finding_scope_key(f: dict) -> str:
    return sha256_bytes(compact_json([f.get("source_kind"),f.get("item_id"),f.get("ref_id"),f.get("history_id"),f.get("path"),f.get("code")]))


def _finding_observation_hash(f: dict) -> str:
    return sha256_bytes(compact_json([f.get("condition") or "",f.get("severity"),f.get("expected_sha256"),f.get("observed_sha256"),f.get("expected_bytes"),f.get("observed_bytes")]))


def apply_finding_events(state: dict, findings: List[dict], generation: int, timestamp: str, scope: str = "all", reason: Optional[str] = None) -> bool:
    if state.get("schema_version") != STATE_SCHEMA_V2: return False
    live: dict[str,dict]={}
    for f in findings:
        sk=_finding_scope_key(f); live[sk]=f
    open_now: dict[str,dict]={}
    for ev in state["finding_events"]:
        if ev["event"] in {"OPEN","CHANGE"}: open_now[ev["scope_key"]]=ev
        elif ev["event"]=="RESOLVE": open_now.pop(ev["scope_key"],None)
    changed=False; current_gen=state["generation"]
    for sk,f in sorted(live.items()):
        obs=_finding_observation_hash(f); old=open_now.get(sk)
        if old is None: action="OPEN"
        elif old["observation_sha256"]!=obs: action="CHANGE"
        else: continue
        ev={"event_id":"fe-"+uuid.uuid4().hex,"scope_key":sk,"observation_sha256":obs,"event":action,"finding":f,"recorded_at":timestamp,"generation":generation,"reason":reason}
        state["finding_events"].append(ev); open_now[sk]=ev; changed=True
    for sk,old in sorted(open_now.items()):
        if sk in live: continue
        f=old["finding"]
        if scope == "current" and f.get("source_kind") == "HISTORY": continue
        if f.get("source_kind")=="STATE" and f.get("code") in {"LEGACY_BASIS_UNCERTAIN","BASIS_RECEIPT_INVALID"}:
            item=next((i for i in state["items"] if i["item_id"]==f.get("item_id")),None)
            if item and (item["basis"]!="MACHINE_VERIFIED" or any(x.get("item_id")==item["item_id"] for x in findings)):
                continue
        ev={"event_id":"fe-"+uuid.uuid4().hex,"scope_key":sk,"observation_sha256":old["observation_sha256"],"event":"RESOLVE","finding":f,"recorded_at":timestamp,"generation":generation,"reason":"RETIRED" if reason=="RETIRED" else "REOBSERVED_CLEAR"}
        state["finding_events"].append(ev); changed=True
    return changed


def op_reconcile(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    if args.commit:
        with writer_lock(root):
            finish_pending_commit(root, args)
            old_raw, current = read_current(root, args)
            require_state_cas(args, old_raw, current)
            if current["schema_version"] != STATE_SCHEMA_V2: raise CoreError("BLOCKED","MIGRATION_REQUIRED","state schema 1.0 requires explicit migrate")
    else:
        old_raw,current=read_current(root,args)
    reconciliation_context={}
    rec, findings, paths = reconcile_state(root, current,args.scope,reconciliation_context)
    if not args.commit:
        return result_envelope("reconcile", args, "OK" if rec == "HASH_MATCH" else rec, current["generation"], False, findings, {"reconciliation": rec, "scope":args.scope,"paths_requiring_recheck": paths, "commit_required": bool(findings)}), 0 if rec == "HASH_MATCH" else 1
    basis_rows=basis_results(current,findings,reconciliation_context.get("validated_receipts"))
    if args.scope in {"all","current"}:
        for row in basis_rows:
            if row["persisted_basis"]=="MACHINE_VERIFIED" and row["effective_basis"]=="UNVERIFIED" and row["reason_code"] in {"LEGACY_BASIS_UNCERTAIN","BASIS_RECEIPT_INVALID"}:
                findings.append(_finding(row["reason_code"],"WARNING","persisted MACHINE_VERIFIED basis could not be established","STATE",row["item_id"],condition=row["reason_code"]))
    timestamp=now_utc(); candidate=json.loads(json.dumps(current,ensure_ascii=False)); next_generation=current["generation"]+1
    changed=apply_finding_events(candidate,findings,next_generation,timestamp,args.scope)
    bad_refs={f.get("ref_id") for f in findings if f.get("source_kind")=="RECEIPT" and f.get("severity")=="ERROR"}
    bad_items={f.get("item_id") for f in findings if f.get("item_id")}
    if current.get("schema_version")==STATE_SCHEMA_V2:
        for item in candidate["items"]:
            row=next(x for x in basis_rows if x["item_id"]==item["item_id"])
            if row["effective_basis"]=="UNVERIFIED" and item["basis"] in {"MACHINE_VERIFIED","MACHINE_OBSERVED"}:
                item["basis"]="UNVERIFIED";item["basis_receipt_id"]=None;changed=True
            elif item["basis"]=="MACHINE_VERIFIED" and item.get("basis_receipt_id") is None and row.get("candidate_receipt_id"):
                item["basis_receipt_id"]=row["candidate_receipt_id"];changed=True
    if not changed:
        return result_envelope("reconcile",args,"OK" if rec=="HASH_MATCH" else rec,current["generation"],False,findings,{"committed":False,"generation":current["generation"],"state_sha256":sha256_bytes(old_raw),"reconciliation":rec,"scope":args.scope}),0
    candidate["generation"]=next_generation;candidate["updated_at"]=timestamp
    validate_state(candidate, root, args)
    with writer_lock(root):
        check_raw, check = read_current(root, args)
        require_state_cas(args, check_raw, check)
        commit_state(root, old_raw, candidate)
    return result_envelope("reconcile", args, "OK", candidate["generation"], True, findings, {"committed":True,"state_sha256":sha256_bytes(json_bytes(candidate)),"reconciliation": rec, "scope":args.scope,"generation": candidate["generation"]}), 0


def read_state_candidate(raw: bytes, root: Path, args: argparse.Namespace) -> dict:
    try:
        state = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=strict_pairs, parse_constant=reject_constant)
        validate_state(state, root, args)
        return state
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, CoreError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc, CoreError):
            raise
        raise CoreError("INVALID", "JSON_INVALID", str(exc))


def recovery_info(root: Path, args: argparse.Namespace) -> dict:
    paths = state_paths(root)
    result: dict = {"current": {"exists": paths["current"].exists()}, "previous": {"exists": paths["previous"].exists()}, "pending_commit": False}
    for key in ("current", "previous"):
        path = paths[key]
        if not path.exists():
            continue
        raw = path.read_bytes()
        result[key]["sha256"] = sha256_bytes(raw)
        try:
            state = read_state_candidate(raw, root, args)
            result[key].update({"valid": True, "generation": state["generation"], "task_id": state["task_id"], "owner_context": state["owner_context"]})
        except CoreError as exc:
            result[key].update({"valid": False, "error_code": exc.code})
    cur,prev=result["current"],result["previous"]
    result["recovery_pair_ok"] = bool(cur.get("valid") and ((cur["generation"] == 1 and not prev["exists"]) or (cur["generation"] > 1 and prev.get("valid") and prev["generation"] < cur["generation"])))
    result.update({"pending_commit_phase":"NONE", "logical_previous_sha256":prev.get("sha256") if result["recovery_pair_ok"] else None,"staged_current_valid":None,"staged_previous_valid":None})
    marker_path = root / ".pending-commit.json"
    if marker_path.exists():
        result["pending_commit"] = True
        result["recovery_pair_ok"] = False
        result["logical_previous_sha256"] = None
        try:
            marker = read_json(marker_path)
            exact_keys(marker, {"journal_version", "task_id", "owner_context", "stage_id", "before_current_sha256", "before_previous_sha256", "candidate_current_sha256", "required_previous_sha256", "replace_previous"}, "pending commit")
            valid_hash_or_none = lambda value: value is None or (isinstance(value, str) and HEX64_RE.fullmatch(value) is not None)
            if marker.get("journal_version") != 1 or not isinstance(marker.get("replace_previous"), bool) or not isinstance(marker.get("stage_id"), str) or not re.fullmatch(r"state-commit-[0-9a-f]{32}", marker["stage_id"]) or any(not valid_hash_or_none(marker.get(field)) for field in ("before_current_sha256", "before_previous_sha256", "candidate_current_sha256", "required_previous_sha256")):
                result.update({"pending_commit_phase": "COMMIT_STATE_UNCERTAIN", "marker_error_code": "COMMIT_MARKER_INVALID", "staged_current_valid": False})
                return result
            if marker.get("task_id") != args.task_id or marker.get("owner_context") != owner(args,root):
                result.update({"pending_commit_phase":"COMMIT_STATE_UNCERTAIN","marker_error_code":"OWNER_MISMATCH"})
                return result
            if marker.get("candidate_current_sha256") is None or (not marker["replace_previous"] and marker.get("required_previous_sha256") != marker.get("before_previous_sha256")):
                result.update({"pending_commit_phase":"COMMIT_STATE_UNCERTAIN","marker_error_code":"COMMIT_MARKER_INVALID"})
                return result
        except CoreError as exc:
            result.update({"pending_commit_phase": "COMMIT_STATE_UNCERTAIN", "marker_error_code": exc.code, "staged_current_valid": False})
            return result
        result["pending_stage_id"] = marker.get("stage_id")
        observed_current = result["current"].get("sha256")
        if observed_current == marker.get("before_current_sha256") and prev.get("sha256") == marker.get("before_previous_sha256"):
            result["pending_commit_phase"] = "BEFORE_CURRENT_COMMIT"
        elif observed_current == marker.get("candidate_current_sha256"):
            result["pending_commit_phase"] = "CURRENT_COMMITTED"
        else:
            result["pending_commit_phase"] = "COMMIT_STATE_UNCERTAIN"
        stage_id = marker.get("stage_id")
        if isinstance(stage_id, str) and re.fullmatch(r"state-commit-[0-9a-f]{32}", stage_id):
            stage = paths["staging"] / stage_id
            staged_current = stage / "current.json"
            def staged_valid(path,expected):
                if not path.exists(): return None
                if not path.is_file() or not inside(resolved(path),root): return False
                try:
                    raw=path.read_bytes()
                    if sha256_bytes(raw)!=expected:return False
                    read_state_candidate(raw,root,args)
                    return True
                except (CoreError,OSError):return False
            result["staged_current_valid"] = staged_valid(staged_current,marker.get("candidate_current_sha256"))
            if marker.get("replace_previous"):
                staged_previous = stage / "previous.json"
                result["staged_previous_valid"] = staged_valid(staged_previous,marker.get("required_previous_sha256"))
        else:
            result["pending_commit_phase"] = "COMMIT_STATE_UNCERTAIN"
            result["staged_current_valid"] = False
        if result["staged_current_valid"] is False or result["staged_previous_valid"] is False:
            result["pending_commit_phase"]="COMMIT_STATE_UNCERTAIN"
            return result
        if result["pending_commit_phase"] == "BEFORE_CURRENT_COMMIT":
            result["logical_previous_sha256"] = prev.get("sha256")
        elif result["pending_commit_phase"] == "CURRENT_COMMITTED" and cur.get("valid"):
            if prev.get("sha256") == marker.get("required_previous_sha256") and ((cur["generation"]==1 and not prev["exists"]) or (prev.get("valid") and prev["generation"] < cur["generation"])):
                result["pending_commit_phase"]="CURRENT_COMMITTED_COMPLETE"
                result["logical_previous_sha256"]=prev.get("sha256")
            elif marker["replace_previous"] and prev.get("sha256") == marker.get("before_previous_sha256") and result["staged_previous_valid"]:
                try:
                    staged=read_state_candidate(staged_previous.read_bytes(),root,args)
                    if staged["generation"] >= cur["generation"]: raise CoreError("INVALID","GENERATION_INVALID","staged previous generation is not older")
                    result["pending_commit_phase"]="CURRENT_COMMITTED_NEEDS_PREVIOUS"
                    result["logical_previous_sha256"]=marker["required_previous_sha256"]
                except CoreError:
                    result["pending_commit_phase"]="COMMIT_STATE_UNCERTAIN"
            else:
                result["pending_commit_phase"]="COMMIT_STATE_UNCERTAIN"
        else:
            result["pending_commit_phase"]="COMMIT_STATE_UNCERTAIN"
    return result


def op_recovery_status(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    if not root.is_dir():
        raise CoreError("ABSENT", "STATE_ABSENT", "state root is not initialized")
    with writer_lock(root):
        data = recovery_info(root, args)
    if any(data[k].get("error_code") in {"OWNER_MISMATCH","ROOT_FINGERPRINT_MISMATCH"} for k in ("current","previous")) or data.get("marker_error_code")=="OWNER_MISMATCH":
        status="MISMATCH"
    elif data["pending_commit_phase"]=="COMMIT_STATE_UNCERTAIN": status="COMMIT_STATE_UNCERTAIN"
    elif data["pending_commit"]: status="RECOVERY_REQUIRED"
    elif data["recovery_pair_ok"]: status="OK"
    elif not data["current"]["exists"] and not data["previous"]["exists"]: status="ABSENT"
    elif not data["current"].get("valid") and data["previous"].get("valid"): status="RECOVERY_REQUIRED"
    else: status="INVALID"
    return result_envelope("recovery-status", args, status, data["current"].get("generation"), False, [], data), 0 if status == "OK" else 1


def op_recover(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    paths = state_paths(root)
    if not root.is_dir():
        raise CoreError("ABSENT", "STATE_ABSENT", "state root is not initialized")
    if not args.expected_previous_sha256:
        raise CoreError("INVALID", "STATE_PRECONDITION_REQUIRED", "expected previous SHA-256 is required", 2)
    with writer_lock(root):
        finish_pending_commit(root, args)
        if paths["previous"].exists() and not paths["previous"].is_file():
            raise CoreError("INVALID", "PREVIOUS_PATH_INVALID", "previous.json is not a regular file")
        if not paths["previous"].is_file():
            raise CoreError("ABSENT", "PREVIOUS_ABSENT", "previous.json is missing")
        previous_raw = paths["previous"].read_bytes()
        if not isinstance(args.expected_previous_sha256, str) or not HEX64_RE.fullmatch(args.expected_previous_sha256):
            raise CoreError("INVALID", "PREVIOUS_HASH_INVALID", "expected previous SHA-256 is required", 2)
        if sha256_bytes(previous_raw) != args.expected_previous_sha256:
            raise CoreError("STALE", "PREVIOUS_HASH_MISMATCH", "expected previous SHA-256 differs", 3)
        previous = read_state_candidate(previous_raw, root, args)
        if paths["current"].exists() and not paths["current"].is_file():
            raise CoreError("INVALID", "CURRENT_PATH_INVALID", "current.json is not a regular file")
        current_exists = paths["current"].is_file()
        current_raw = paths["current"].read_bytes() if current_exists else b""
        if args.expected_generation is not None:
            if args.expected_state_sha256 is None:
                raise CoreError("INVALID", "STATE_PRECONDITION_REQUIRED", "expected state SHA-256 is required for a valid current state", 2)
            if not current_exists:
                raise CoreError("ABSENT", "STATE_ABSENT", "current.json is missing")
            current = read_state_candidate(current_raw, root, args)
            require_state_cas(args, current_raw, current)
            if previous["generation"] >= current["generation"]:
                raise CoreError("INVALID", "RECOVERY_PAIR_INVALID", "previous generation must precede current")
            if sha256_bytes(previous_raw) == sha256_bytes(current_raw):
                raise CoreError("ABSENT", "PREVIOUS_NOT_DISTINCT", "previous state is identical to current")
            generation = current["generation"] + 1
            previous_to_keep = current_raw
        else:
            if not current_exists:
                raise CoreError("ABSENT", "STATE_ABSENT", "current.json is missing")
            if not isinstance(args.current_invalid_sha256, str) or not HEX64_RE.fullmatch(args.current_invalid_sha256):
                raise CoreError("INVALID", "CURRENT_HASH_INVALID", "invalid-current SHA-256 is required", 2)
            if sha256_bytes(current_raw) != args.current_invalid_sha256:
                raise CoreError("STALE", "CURRENT_HASH_MISMATCH", "expected invalid-current SHA-256 differs", 3)
            try:
                read_state_candidate(current_raw, root, args)
            except CoreError as exc:
                if exc.status == "MISMATCH" or exc.code == "SCHEMA_VERSION":
                    raise
            else:
                raise CoreError("MISMATCH", "CURRENT_IS_VALID", "current.json is valid; use generation and state-hash recovery")
            generation = previous["generation"] + 1
            previous_to_keep = previous_raw
        transaction_id = uuid.uuid4().hex
        candidate = json.loads(json.dumps(previous, ensure_ascii=False))
        if candidate["schema_version"] == "1.0":
            candidate.update({"schema_version":STATE_SCHEMA_V2,"evidence_history":[],"finding_events":[],"reactivation_events":[]})
            for item in candidate["items"]:
                item["basis_receipt_id"]=None
                item["receipt_refs"]=[dict(r,operation_key=None,committed_generation=None,retain_current=False) for r in item["receipt_refs"]]
            for entry in candidate["unresolved"]: entry.update({"kind":"GENERAL","history_id":None})
        candidate["generation"] = generation
        candidate["updated_at"] = now_utc()
        candidate["diagnostics"].append({"code": "RECOVERY_APPLIED", "severity": "WARNING", "summary": f"Recovered from previous state; transaction_id={transaction_id}", "item_id": None, "recorded_at": now_utc()})
        validate_state(candidate, root, args)
        if current_exists:
            recovery_dir=root / "recovery" / transaction_id
            recovery_dir.mkdir(parents=True,exist_ok=False)
            original_path=recovery_dir / "original-current.bin"
            write_immutable(original_path,current_raw)
            original_hash,original_bytes=sha256_file(original_path)
            if original_hash!=sha256_bytes(current_raw) or original_bytes!=len(current_raw):
                raise CoreError("FAILED","RECOVERY_COPY_VERIFY_FAILED","pre-recovery copy failed verification",4,{"recovery_path":str(recovery_dir)})
            manifest={"version":1,"kind":"PRE_RECOVERY_COPY","recovery_id":transaction_id,"task_id":previous["task_id"],"owner_context":previous["owner_context"],"original_sha256":original_hash,"original_bytes":original_bytes,"recorded_at":now_utc(),"source_previous_sha256":sha256_bytes(previous_raw)}
            write_bytes_atomic(recovery_dir/"manifest.json",json_bytes(manifest))
        expected_current = sha256_bytes(current_raw) if current_raw else None
        commit_state(root, previous_to_keep, candidate, expected_current_sha256=expected_current)
    return result_envelope("recover", args, "OK", candidate["generation"], True, [], {"generation": candidate["generation"], "transaction_id": transaction_id,"committed":True,"state_sha256":sha256_bytes(json_bytes(candidate))}), 0


def _reference_kind(item: dict, kind: str, ref_id: str) -> tuple[list, Optional[dict]]:
    key = {"ARTIFACT": "artifact_refs", "RECEIPT": "receipt_refs"}.get(kind)
    if key is None:
        return [], None
    refs = item[key]
    for ref in refs:
        current_id = ref.get("artifact_id") if kind == "ARTIFACT" else ref.get("receipt_id")
        if current_id == ref_id:
            return refs, ref
    return refs, None


def _history_reference(state: dict, kind: str, iid: Optional[str], ref_id: str) -> tuple[list, Optional[dict]]:
    if kind == "AUTHORITY":
        refs = state["authority_refs"]
        key = "authority_id"
    else:
        item = next((x for x in state["items"] if x["item_id"] == iid), None)
        if item is None: raise CoreError("ABSENT", "ITEM_MISSING", "reference item does not exist", 1)
        key = "artifact_id" if kind == "ARTIFACT" else "receipt_id"
        refs = item["artifact_refs"] if kind == "ARTIFACT" else item["receipt_refs"]
    for ref in refs:
        if ref.get(key) == ref_id: return refs, ref
    return refs, None


def _retire_into(state: dict, kind: str, iid: Optional[str], ref_id: str, reason: str,
                 generation: int, timestamp: str, retained_copy: Optional[dict] = None,
                 successor: Optional[dict] = None) -> dict:
    refs, ref = _history_reference(state, kind, iid, ref_id)
    if ref is None: raise CoreError("ABSENT", "REFERENCE_MISSING", f"current {kind.lower()} reference not found: {ref_id}", 1)
    hid = "h-" + uuid.uuid4().hex
    history = {"history_id": hid, "kind": kind, "item_id": iid, "reference": json.loads(json.dumps(ref)),
               "reason": reason, "retired_at": timestamp, "retired_generation": generation,
               "successor": successor, "retained_copy": retained_copy}
    refs.remove(ref)
    state["evidence_history"].append(history)
    if kind in {"ARTIFACT", "RECEIPT"}:
        item = next(x for x in state["items"] if x["item_id"] == iid)
        if item["basis"] in {"MACHINE_VERIFIED","MACHINE_OBSERVED"}:
            item["basis"] = "UNVERIFIED"; item["basis_receipt_id"] = None
    open_events={}
    for event in state["finding_events"]:
        if event["event"] == "RESOLVE": open_events.pop(event["scope_key"],None)
        else: open_events[event["scope_key"]]=event
    for scope_key,event in open_events.items():
        f=event["finding"]
        if f["source_kind"]==kind and f["item_id"]==iid and f["ref_id"]==ref_id:
            state["finding_events"].append({**event,"event_id":"fe-"+uuid.uuid4().hex,"event":"RESOLVE","recorded_at":timestamp,"generation":generation,"reason":"RETIRED"})
    if kind == "AUTHORITY":
        uid = "u-ac-" + hashlib.sha256(compact_json([hid, generation])).hexdigest()[:40]
        if not any(x.get("history_id") == hid for x in state["unresolved"]):
            state["unresolved"].append({"unresolved_id": uid, "summary": f"Review impact of authority change: {ref_id}", "affects_item_ids": [], "basis": "UNVERIFIED", "unlock_condition": "Review affected items and complete required revalidation", "updated_at": timestamp, "kind": "AUTHORITY_CHANGE", "history_id": hid})
    return history


def _supersede_same_operation(state: dict, item_id: str, operation_key: str, successor_ref: dict, generation: int, timestamp: str) -> None:
    item=next(x for x in state["items"] if x["item_id"]==item_id)
    prior=[r for r in item["receipt_refs"] if r.get("operation_key")==operation_key and not r.get("retain_current",False)]
    successor={"kind":"RECEIPT","item_id":item_id,"ref_id":successor_ref["receipt_id"],"reference_sha256":sha256_bytes(compact_json(successor_ref))}
    for ref in prior:
        _retire_into(state,"RECEIPT",item_id,ref["receipt_id"],"SUPERSEDED_SAME_OPERATION",generation,timestamp,None,successor)


def op_migrate(args: argparse.Namespace) -> Tuple[dict, int]:
    root = resolved(args.root)
    with writer_lock(root):
        finish_pending_commit(root, args)
        old_raw, current = read_current(root, args)
        require_state_cas(args, old_raw, current)
        if current["schema_version"] == STATE_SCHEMA_V2:
            return result_envelope("migrate", args, "OK", current["generation"], False, [], {"committed": False, "generation": current["generation"], "state_sha256": sha256_bytes(old_raw), "state_schema_version": STATE_SCHEMA_V2}), 0
        if current["schema_version"] != "1.0": raise CoreError("INVALID", "SCHEMA_VERSION", "unsupported migration source")
        candidate = json.loads(json.dumps(current, ensure_ascii=False))
        candidate["schema_version"] = STATE_SCHEMA_V2
        candidate["generation"] += 1; candidate["updated_at"] = now_utc()
        candidate["evidence_history"] = []; candidate["finding_events"] = []; candidate["reactivation_events"] = []
        for item in candidate["items"]:
            item["basis_receipt_id"] = None
            item["receipt_refs"] = [dict(r, operation_key=None, committed_generation=None, retain_current=False) for r in item["receipt_refs"]]
        for entry in candidate["unresolved"]: entry.update({"kind": "GENERAL", "history_id": None})
        try: validate_state(candidate, root, args)
        except CoreError as exc: raise CoreError("INVALID", "MIGRATION_DATA_CONFLICT", f"legacy state conflicts with v2 invariants: {exc.code}: {exc.message}", 1, {"field": exc.code})
        commit_state(root, old_raw, candidate)
    return result_envelope("migrate", args, "OK", candidate["generation"], True, [], {"committed": True, "generation": candidate["generation"], "state_sha256": sha256_bytes(json_bytes(candidate)), "state_schema_version": STATE_SCHEMA_V2}), 0


def op_retire(args: argparse.Namespace) -> Tuple[dict, int]:
    spec = load_spec(args, {"spec_version", "references"})
    refs_in = spec.get("references")
    if not isinstance(refs_in, list) or not refs_in: raise CoreError("INVALID", "RETIRE_REFERENCES_INVALID", "references must be a non-empty array", 2)
    root = resolved(args.root)
    with writer_lock(root):
        finish_pending_commit(root, args); old_raw, snapshot = read_current(root, args); require_state_cas(args, old_raw, snapshot)
        if snapshot["schema_version"] != STATE_SCHEMA_V2: raise CoreError("BLOCKED", "MIGRATION_REQUIRED", "state schema 1.0 requires explicit migrate")
    prepared: dict[tuple, dict] = {}
    seen = set()
    for entry in refs_in:
        exact_keys(entry, {"kind", "item_id", "ref_id", "reason", "retained_path"}, "retire reference")
        kind = entry.get("kind"); iid = entry.get("item_id"); rid = valid_id(entry.get("ref_id"), "ref_id")
        if kind not in {"ARTIFACT", "RECEIPT", "AUTHORITY"}: raise CoreError("INVALID", "RETIRE_KIND_INVALID", "invalid reference kind", 2)
        if (kind == "AUTHORITY") != (iid is None): raise CoreError("INVALID", "RETIRE_ITEM_INVALID", "item_id must be null only for authority", 2)
        if iid is not None: valid_id(iid, "item_id")
        key=(kind,iid,rid)
        if key in seen: raise CoreError("INVALID", "DUPLICATE_ID", "duplicate retire reference", 2)
        seen.add(key)
        reason=entry.get("reason")
        if not isinstance(reason,str) or not reason.strip(): raise CoreError("INVALID", "RETIRE_REASON_REQUIRED", "reason is required", 2)
        _, current_ref = _history_reference(snapshot,kind,iid,rid)
        if current_ref is None: raise CoreError("ABSENT", "REFERENCE_MISSING", f"reference not found: {rid}", 1)
        retained=None
        if entry.get("retained_path") is not None:
            if kind not in {"ARTIFACT","AUTHORITY"}: raise CoreError("INVALID", "RETAINED_COPY_INVALID", "only artifacts and authorities can be retained")
            p=resolved(entry["retained_path"]); roots=artifact_roots_from(snapshot)
            if not p.is_file() or not find_artifact_root(p, roots): raise CoreError("INVALID", "RETAINED_COPY_INVALID", "retained copy must be within artifact_roots")
            h,n,_=sha256_file_stable(p)
            if h != current_ref["sha256"] or n != current_ref["bytes"]: raise CoreError("STALE", "RETAINED_COPY_MISMATCH", "retained copy fingerprint differs", 1)
            retained={"path":str(p),"sha256":h,"bytes":n}
        prepared[key]={"reason":reason,"retained_copy":retained}
    with writer_lock(root):
        finish_pending_commit(root, args); check_raw, current = read_current(root, args); require_state_cas(args, check_raw, current)
        if check_raw != old_raw: raise CoreError("STALE", "STATE_VERSION_CHANGED", "state changed during retained-copy verification", 3)
        candidate = json.loads(json.dumps(current, ensure_ascii=False)); candidate["generation"] += 1; candidate["updated_at"] = now_utc()
        timestamp = candidate["updated_at"]; retired = []
        for entry in refs_in:
            kind = entry.get("kind"); iid = entry.get("item_id"); rid = valid_id(entry.get("ref_id"), "ref_id")
            plan=prepared[(kind,iid,rid)]
            retired.append(_retire_into(candidate,kind,iid,rid,plan["reason"],candidate["generation"],timestamp,plan["retained_copy"]))
        candidate["items"].sort(key=lambda x:x["item_id"]); candidate["unresolved"].sort(key=lambda x:x["unresolved_id"])
        validate_state(candidate,root,args); commit_state(root,old_raw,candidate)
    data={"committed":True,"generation":candidate["generation"],"state_sha256":sha256_bytes(json_bytes(candidate)),"history_ids":[x["history_id"] for x in retired]}
    if any(x["kind"]=="AUTHORITY" for x in retired): data["authority_changes"]=authority_changes(candidate)
    return result_envelope("retire",args,"OK",candidate["generation"],True,[],data),0


def op_reactivate(args: argparse.Namespace) -> Tuple[dict, int]:
    spec=load_spec(args,{"spec_version","history_id","source"}); hid=valid_id(spec.get("history_id"),"history_id"); source=spec.get("source","original")
    if source not in {"original","retained"}: raise CoreError("INVALID","REACTIVATION_SOURCE_INVALID","source must be original or retained",2)
    root=resolved(args.root)
    with writer_lock(root):
        finish_pending_commit(root, args); old_raw,current=read_current(root,args); require_state_cas(args,old_raw,current)
        if current["schema_version"] != STATE_SCHEMA_V2: raise CoreError("BLOCKED","MIGRATION_REQUIRED","state schema 1.0 requires explicit migrate")
        hist=next((x for x in current["evidence_history"] if x["history_id"]==hid),None)
        if hist is None: raise CoreError("ABSENT","HISTORY_MISSING","history entry does not exist",1)
        if source=="retained" and hist.get("retained_copy") is None: raise CoreError("INVALID","RETAINED_COPY_MISSING","history has no retained copy")
        snapshot_raw=old_raw; snapshot=current
    hist=next(x for x in snapshot["evidence_history"] if x["history_id"]==hid)
    kind=hist["kind"]; iid=hist["item_id"]; original_ref=json.loads(json.dumps(hist["reference"]))
    measured=None
    if kind in {"ARTIFACT","AUTHORITY"}:
        p=resolved(hist["retained_copy"]["path"] if source=="retained" else original_ref["path"])
        if kind=="ARTIFACT":
            if not p.is_file() or not find_artifact_root(p,artifact_roots_from(snapshot)):
                raise CoreError("INVALID","ARTIFACT_OUTSIDE_ROOT","reactivated artifact is missing or outside roots")
        if kind=="AUTHORITY" and original_ref.get("sha256") is None and source=="original":
            measured={"path":str(p),"sha256":None,"bytes":None}
        else:
            if not p.is_file(): raise CoreError("INVALID","REACTIVATION_SOURCE_MISSING","reactivation source is missing")
            hh,nn,_=sha256_file_stable(p)
            expected_hash=hist["retained_copy"]["sha256"] if source=="retained" else original_ref.get("sha256")
            expected_bytes=hist["retained_copy"]["bytes"] if source=="retained" else original_ref.get("bytes")
            if expected_hash is not None and (hh!=expected_hash or nn!=expected_bytes):
                raise CoreError("STALE","REACTIVATION_FINGERPRINT_MISMATCH","reactivated reference fingerprint differs",1)
            measured={"path":str(p),"sha256":hh,"bytes":nn}
    elif kind=="RECEIPT":
        if source!="original": raise CoreError("INVALID","RECEIPT_RETAINED_UNSUPPORTED","receipt reactivation only supports original source")
        rp=receipt_path(root,original_ref["path"]); hh,nn,raw=sha256_file_stable(rp,include_bytes=True)
        if hh!=original_ref["sha256"]: raise CoreError("STALE","REACTIVATION_FINGERPRINT_MISMATCH","receipt fingerprint differs",1)
        try:
            receipt_obj=parse_json_bytes(raw)
            cache={}
            def measure_receipt_file(path: Path) -> Tuple[str,int]:
                before=path.stat(); key=(before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns,str(path.resolve()))
                if key not in cache:
                    h,n,_=sha256_file_stable(path);cache[key]=(h,n)
                return cache[key]
            validate_receipt(receipt_obj,root,measure_receipt_file)
            if receipt_obj.get("task_id")!=snapshot["task_id"] or receipt_obj.get("item_id")!=iid:
                raise CoreError("MISMATCH","RECEIPT_IDENTITY_MISMATCH","receipt identity mismatch")
        except (UnicodeDecodeError,json.JSONDecodeError,ValueError) as exc:
            raise CoreError("INVALID","RECEIPT_INVALID",str(exc))
        measured={"path":str(rp),"sha256":hh,"bytes":nn,"receipt":receipt_obj}
    else:
        raise CoreError("INVALID","REACTIVATION_KIND_INVALID","unsupported history kind")
    with writer_lock(root):
        finish_pending_commit(root, args); check_raw,current=read_current(root,args); require_state_cas(args,check_raw,current)
        if check_raw!=snapshot_raw: raise CoreError("STALE","STATE_VERSION_CHANGED","state changed during reference verification",3)
        candidate=json.loads(json.dumps(current,ensure_ascii=False)); candidate["generation"]+=1; candidate["updated_at"]=now_utc(); timestamp=candidate["updated_at"]
        hcur=next(x for x in candidate["evidence_history"] if x["history_id"]==hid); ref=json.loads(json.dumps(hcur["reference"]))
        kind=hcur["kind"]; iid=hcur["item_id"]
        if kind=="ARTIFACT":
            ref.update({"path":measured["path"],"sha256":measured["sha256"],"bytes":measured["bytes"],"observed_at":timestamp})
            item=next(x for x in candidate["items"] if x["item_id"]==iid)
            if any(x["artifact_id"]==ref["artifact_id"] for x in item["artifact_refs"]): raise CoreError("MISMATCH","CURRENT_REFERENCE_EXISTS","artifact ID is already current")
            item["artifact_refs"].append(ref); item["artifact_refs"].sort(key=lambda x:x["artifact_id"]); item["basis"]="MACHINE_OBSERVED"; item["basis_receipt_id"]=None
        elif kind=="AUTHORITY":
            if any(x["authority_id"]==ref["authority_id"] for x in candidate["authority_refs"]): raise CoreError("MISMATCH","CURRENT_REFERENCE_EXISTS","authority ID is already current")
            ref.update({"path":measured["path"],"sha256":measured["sha256"],"bytes":measured["bytes"],"observed_at":timestamp if measured["sha256"] is not None else None}); candidate["authority_refs"].append(ref); candidate["authority_refs"].sort(key=lambda x:x["authority_id"])
            uid="u-ac-"+hashlib.sha256(compact_json([hid,candidate["generation"]])).hexdigest()[:40]
            candidate["unresolved"].append({"unresolved_id":uid,"summary":f"Review impact of authority reactivation: {ref['authority_id']}","affects_item_ids":[],"basis":"UNVERIFIED","unlock_condition":"Review affected items and complete required revalidation","updated_at":timestamp,"kind":"AUTHORITY_CHANGE","history_id":hid})
        else:
            item=next(x for x in candidate["items"] if x["item_id"]==iid)
            if any(x["receipt_id"]==ref["receipt_id"] for x in item["receipt_refs"]): raise CoreError("MISMATCH","CURRENT_REFERENCE_EXISTS","receipt ID is already current")
            ref.update({"retain_current":True}); item["receipt_refs"].append(ref); item["receipt_refs"].sort(key=lambda x:x["receipt_id"]); item["basis"]="UNVERIFIED"; item["basis_receipt_id"]=None
        ev={"reactivation_id":"re-"+uuid.uuid4().hex,"history_id":hid,"kind":kind,"item_id":iid,"source":source,"reference":ref,"recorded_at":timestamp,"generation":candidate["generation"]}; candidate["reactivation_events"].append(ev)
        candidate["unresolved"].sort(key=lambda x:x["unresolved_id"]); validate_state(candidate,root,args); commit_state(root,old_raw,candidate)
    data={"committed":True,"generation":candidate["generation"],"state_sha256":sha256_bytes(json_bytes(candidate)),"reactivation_id":ev["reactivation_id"]}
    if kind=="AUTHORITY":data["authority_changes"]=authority_changes(candidate)
    return result_envelope("reactivate",args,"OK",candidate["generation"],True,[],data),0


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise CoreError("INVALID","CLI_ARGUMENT_INVALID",message,2)


def make_parser() -> argparse.ArgumentParser:
    parser = JsonArgumentParser(prog="dev_state.py")
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", required=True)
    common.add_argument("--task-id", required=True)
    common.add_argument("--environment", required=True, choices=sorted(ENVIRONMENTS))
    common.add_argument("--context-key", required=True)
    def add(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kwargs)
    p = add("init"); p.add_argument("--spec", required=True)
    p = add("status"); g = p.add_mutually_exclusive_group(required=True); g.add_argument("--compact", action="store_true"); g.add_argument("--full", action="store_true"); p.add_argument("--scope", choices=["current", "all"], default="all")
    p = add("resume")
    p = add("detail"); p.add_argument("--generation", type=int, required=True); p.add_argument("--state-sha256", required=True); p.add_argument("--section", choices=["phase", "next-action", "item", "items", "unresolved", "artifact-roots", "authority-refs", "diagnostics", "history", "reactivation-events", "finding-events", "findings"], required=True); p.add_argument("--item-id"); p.add_argument("--scope", choices=["current", "all"], default="all"); p.add_argument("--findings-sha256"); p.add_argument("--offset", type=int, default=0); p.add_argument("--page-chars", type=int, default=1024)
    p = add("update"); p.add_argument("--expected-generation", type=int); p.add_argument("--expected-state-sha256"); p.add_argument("--spec", required=True)
    p = add("observe"); p.add_argument("--expected-generation", type=int); p.add_argument("--expected-state-sha256"); p.add_argument("--spec", required=True)
    p = add("verify"); p.add_argument("--expected-generation", type=int); p.add_argument("--expected-state-sha256"); p.add_argument("--spec", required=True)
    p = add("validate"); p.add_argument("--full", action="store_true")
    p = add("reconcile"); p.add_argument("--commit", action="store_true"); p.add_argument("--scope", choices=["current", "all"], default="all"); p.add_argument("--expected-generation", type=int); p.add_argument("--expected-state-sha256")
    p = add("retire"); p.add_argument("--expected-generation", type=int, required=True); p.add_argument("--expected-state-sha256", required=True); p.add_argument("--spec", required=True)
    p = add("reactivate"); p.add_argument("--expected-generation", type=int, required=True); p.add_argument("--expected-state-sha256", required=True); p.add_argument("--spec", required=True)
    p = add("migrate"); p.add_argument("--expected-generation", type=int, required=True); p.add_argument("--expected-state-sha256", required=True)
    p = add("recovery-status")
    p = add("recover"); g = p.add_mutually_exclusive_group(required=True); g.add_argument("--expected-generation", type=int); g.add_argument("--current-invalid-sha256"); p.add_argument("--expected-state-sha256"); p.add_argument("--expected-previous-sha256")
    return parser


OPS = {"init": op_init, "status": op_status, "resume": op_resume, "detail": op_detail, "update": op_update, "observe": op_observe, "verify": op_verify, "validate": op_validate, "reconcile": op_reconcile, "recovery-status": op_recovery_status, "recover": op_recover, "retire": op_retire, "reactivate": op_reactivate, "migrate": op_migrate}


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["--version"]:
        sys.stdout.buffer.write(compact_json({"contract": "DEV_STATE", "contract_version": "0.3", "state_schema_versions": ["1.0", "2.0"], "write_schema_version": "2.0", "receipt_schema_versions": ["1.0"], "spec_schema_version": "1.0", "result_schema_version": "1.0", "detail_version": 2, "features": ["scoped_status", "history", "migrate", "committed_cas", "recovery_pair_validation"]}) + b"\n")
        return 0
    parser = make_parser()
    try:
        args = parser.parse_args(argv)
        if len(args.context_key.encode("utf-8")) < 1 or len(args.context_key.encode("utf-8")) > 256:
            raise CoreError("INVALID", "CONTEXT_KEY_INVALID", "context-key must be 1-256 UTF-8 bytes", 2)
        root = resolved(args.root)
        if args.command in {"update", "observe", "verify"} and (args.expected_generation is None or args.expected_state_sha256 is None):
            raise CoreError("INVALID", "STATE_PRECONDITION_REQUIRED", "expected generation and state SHA-256 are required", 2)
        if args.command == "reconcile" and args.commit and (args.expected_generation is None or args.expected_state_sha256 is None):
            raise CoreError("INVALID", "STATE_PRECONDITION_REQUIRED", "expected generation and state SHA-256 are required", 2)
        env, exit_code = OPS[args.command](args)
        return emit(env, exit_code)
    except CoreError as exc:
        data = dict(exc.data)
        task_id = getattr(locals().get("args", None), "task_id", "unknown")
        operation=getattr(locals().get("args", None), "command", "unknown")
        if operation=="verify" and "attempt_state" not in data:
            data.update({"attempt_state":"EXECUTION_UNCERTAIN" if exc.exit_code==4 else "NOT_STARTED","result":None})
        env = {"result_schema_version": "1.0", "operation": operation, "status": exc.status, "task_id": task_id, "generation": data.get("generation") if data.get("committed") else None, "changed": data.get("committed") is True, "diagnostics": [{"code": exc.code, "severity": "ERROR", "summary": exc.message}], "data": data}
        return emit(env, exc.exit_code)
    except Exception as exc:  # fail closed with one structured result
        env = {"result_schema_version": "1.0", "operation": getattr(locals().get("args", None), "command", "unknown"), "status": "FAILED", "task_id": getattr(locals().get("args", None), "task_id", "unknown"), "generation": None, "changed": False, "diagnostics": [{"code": "INTERNAL_ERROR", "severity": "ERROR", "summary": str(exc)}], "data": {}}
        return emit(env, 4)


if __name__ == "__main__":
    raise SystemExit(main())
