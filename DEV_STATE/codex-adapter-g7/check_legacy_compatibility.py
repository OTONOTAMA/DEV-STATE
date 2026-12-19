#!/usr/bin/env python3
"""Read-only rollback guard for a bound state and the verified old v0.2 core."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

LEGACY_SHA = "1093ed433e23bfcccdf1b830a39a62a584d1784dfccb7a7b309dd23ce90c2295"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def check(args):
    root = Path(args.root)
    current = Path(args.current_core)
    legacy = Path(args.legacy_core)
    if not all(p.is_absolute() for p in (root,current,legacy)) or not current.is_file() or not legacy.is_file():
        raise ValueError("ABSOLUTE_ROOT_AND_BOTH_CORES_REQUIRED")
    if hashlib.sha256(legacy.read_bytes()).hexdigest() != LEGACY_SHA:
        raise ValueError("LEGACY_CORE_UNVERIFIED")
    if not root.exists():
        return {"status":"PASS", "reason":"NO_STATE_ROOT"}
    root = root.resolve()
    if not (root/".writer.lock").is_file():
        raise ValueError("WRITER_LOCK_STATE_UNKNOWN")
    module = load(current,"dev_state_current_gate")
    old = load(legacy,"dev_state_legacy_gate")
    ident = SimpleNamespace(task_id=args.task_id,environment=args.environment,context_key=args.context_key)
    checked = {}
    with module.writer_lock(root):
        info = module.recovery_info(root,ident)
        if not info.get("recovery_pair_ok") or info.get("pending_commit"):
            raise ValueError("RECOVERY_PAIR_UNRESOLVED")
        if (root/".staging").exists() and any((root/".staging").iterdir()):
            raise ValueError("STAGING_UNRESOLVED")
        for name in ("current", "previous"):
            path = root/(name+".json")
            if not path.exists():
                continue
            raw = path.read_bytes()
            state = module.read_state_candidate(raw,root,ident)
            if state["schema_version"] != "1.0":
                raise ValueError("SCHEMA_V2_ROLLBACK_BLOCKED")
            old.read_state_candidate(raw,root,ident)
            checked[name] = hashlib.sha256(raw).hexdigest()
    return {"status":"PASS", "reason":"V1_PAIR_COMPATIBLE", "checked":checked}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("current-core", "legacy-core", "root", "task-id", "environment", "context-key"):
        parser.add_argument("--"+field, required=True)
    try:
        value=check(parser.parse_args())
        print(json.dumps(value,ensure_ascii=False));return 0
    except Exception as exc:
        print(json.dumps({"status":"BLOCKED","reason":getattr(exc,"code",str(exc))},ensure_ascii=False));return 1


if __name__ == "__main__":
    raise SystemExit(main())
