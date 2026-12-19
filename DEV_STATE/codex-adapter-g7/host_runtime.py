"""Configure and use a pinned common-core/Python pair for the Codex service."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

FEATURES = {"scoped_status", "history", "migrate", "committed_cas", "recovery_pair_validation"}
LEGACY_SHA = "1093ed433e23bfcccdf1b830a39a62a584d1784dfccb7a7b309dd23ce90c2295"
BINDING = "dev-state-binding.json"


class HostError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(code + (": " + detail if detail else ""))
        self.code = code


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_json(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    def invalid(value):
        raise ValueError("nonfinite value")
    if not raw.endswith(b"\n") or len(raw.splitlines()) != 1:
        raise ValueError("expected one JSON line")
    obj = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=pairs, parse_constant=invalid)
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    return obj


def valid_v03(data):
    return (data.get("contract") == "DEV_STATE" and data.get("contract_version") == "0.3"
            and data.get("write_schema_version") == "2.0" and data.get("detail_version") == 2
            and isinstance(data.get("features"), list) and FEATURES <= set(data["features"]))


def configure(base, python, core, *, legacy=False):
    python, core = Path(python).resolve(), Path(core).resolve()
    if not python.is_file(): raise HostError("PYTHON_ABSENT", str(python))
    if not core.is_file(): raise HostError("CORE_ABSENT", str(core))
    py = subprocess.run([str(python), "-B", "-c", "import sys; print('.'.join(map(str, sys.version_info[:3])))"], capture_output=True, timeout=6)
    if py.returncode or tuple(map(int, py.stdout.decode().strip().split("."))) < (3, 11):
        raise HostError("PYTHON_VERSION_UNSUPPORTED")
    core_hash = digest(core)
    version = subprocess.run([str(python), "-B", "-X", "utf8", str(core), "--version"], capture_output=True, timeout=6)
    if version.returncode == 0 and not version.stderr:
        contract = parse_json(version.stdout)
        if not valid_v03(contract): raise HostError("CORE_CONTRACT_UNSUPPORTED")
    elif legacy and core_hash == LEGACY_SHA:
        contract = {"contract":"DEV_STATE", "contract_version":"0.2", "write_schema_version":"1.0", "detail_version":1, "features":[]}
    else:
        raise HostError("CORE_VERSION_UNVERIFIED")
    try: core_path = str(core.relative_to(base.resolve()))
    except ValueError: core_path = str(core)
    binding = {"binding_version":1,"python":str(python),"python_version":py.stdout.decode().strip(),"core":core_path,"core_sha256":core_hash,"contract":contract}
    path=base/BINDING
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(binding,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    os.replace(temp,path)
    return binding


def load_binding(base):
    path=base/BINDING
    try: binding=json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError) as exc: raise HostError("CORE_BINDING_UNAVAILABLE",str(path)) from exc
    try:
        if binding["binding_version"]!=1: raise ValueError("binding version")
        python=Path(binding["python"])
        core=(base/Path(binding["core"])).resolve()
        contract=binding["contract"]
        legacy=(contract.get("contract_version")=="0.2" and binding["core_sha256"]==LEGACY_SHA)
        if not python.is_absolute() or not (valid_v03(contract) or legacy): raise ValueError("binding contract")
    except (KeyError,TypeError,ValueError) as exc: raise HostError("CORE_BINDING_INVALID",str(path)) from exc
    if not python.is_file(): raise HostError("PYTHON_ABSENT",str(python))
    if not core.is_file(): raise HostError("CORE_ABSENT",str(core))
    try: observed=digest(core)
    except OSError as exc: raise HostError("CORE_UNREADABLE",str(core)) from exc
    if observed!=binding["core_sha256"]: raise HostError("CORE_BINDING_CHANGED",str(core))
    return {**binding,"core":str(core)}


def argv(binding, root, sid, operation):
    return [binding["python"],"-B","-X","utf8",binding["core"],operation,"--root",str(root),"--task-id",sid,"--environment","CODEX","--context-key",sid]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python",default=sys.executable)
    parser.add_argument("--core",default=str(Path(__file__).resolve().parent.parent/"dev-state-core/dev_state.py"))
    parser.add_argument("--legacy-v02",action="store_true")
    a=parser.parse_args()
    try:
        print(json.dumps(configure(Path(__file__).resolve().parent,a.python,a.core,legacy=a.legacy_v02),ensure_ascii=False))
        return 0
    except (HostError,OSError,ValueError,subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status":"BLOCKED","reason":str(exc)},ensure_ascii=False));return 1


if __name__=="__main__": raise SystemExit(main())
