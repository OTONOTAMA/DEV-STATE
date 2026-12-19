"""Read-only, bounded Codex SessionStart projection for the pinned DEV_STATE core."""
from __future__ import annotations
import json
import re
import subprocess
import time
from pathlib import Path
from host_runtime import HostError, argv, load_binding, parse_json

DEFAULT_PROJECTION_BUDGET = 3500
RESUME_WAIT_SECONDS = 5.0
COMPACT_REFRESH = (
    "DEV_STATE_REFRESH: 同じチャットの状態をresumeで確認し、保存済み完了・検証に依拠する時は"
    "status --compact --scope current（旧コアではscopeなし）で確認する。作業の実質変化がある場合は通常更新規則に従う。"
)

def json_size(value):
    return len(json.dumps(value,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf-8"))

def _base(base, root, session_id, source, entry):
    return {"source":"DEV_STATE common-core resume","hook_source":source,"progress_only":True,
            "execution_authorization":False,"session_id":session_id,"dev_state_root":str(root),
            "manual_entry":entry,"manual_cwd":str(base),"status":"UNVERIFIED","reconciliation":"UNVERIFIED",
            "generation":None,"state_sha256":None,"authority_review_required":None,"authority_review_count":None}

def _fit(value, budget):
    if json_size(value)<=budget: return value
    value["projection_truncated"]=True
    # Scope, ownership, state identity and authority review survive clipping.
    for key in ("next_action","active_item_summary","phase"):
        if isinstance(value.get(key),str) and len(value[key])>96:
            removed=len(value[key])-96
            value[key]=value[key][:96]
            value.setdefault("projection_omitted_chars",{})[key]=removed
        if json_size(value)<=budget:return value
    for key in ("active_item_summary","phase","next_action","omitted","manual_status_argv","manual_resume_argv","dev_state_root","manual_cwd","instruction"):
        if key in value:
            value.pop(key)
            value.setdefault("projection_omitted_fields",[]).append(key)
        if json_size(value)<=budget:return value
    value["projection_budget_exceeded"]=True
    return value

def _read_resume(binding, root, sid, base, timeout):
    try:
        p=subprocess.run(argv(binding,root,sid,"resume"),cwd=str(base),stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)
    except subprocess.TimeoutExpired:
        return {"status":"TIMEOUT","reason":"RESUME_TIMEOUT"}
    except OSError:
        return {"status":"BLOCKED","reason":"RESUME_EXECUTION_FAILED"}
    try:
        result=parse_json(p.stdout)
        if p.stderr or result.get("result_schema_version")!="1.0" or result.get("operation")!="resume" or result.get("task_id")!=sid:
            raise ValueError("envelope identity")
        if p.returncode not in (0,1,2,3,4) or (p.returncode==0)!=(result.get("status")=="OK") or result.get("changed") is not False:
            raise ValueError("envelope exit/changed")
        if not isinstance(result.get("data"),dict) or not isinstance(result.get("diagnostics"),list):raise ValueError("envelope data")
        if p.returncode==0:
            data=result["data"]
            if type(result.get("generation")) is not int or result["generation"]<1 or not isinstance(data.get("state_sha256"),str) or not re.fullmatch(r"[0-9a-f]{64}",data["state_sha256"]) or data.get("reconciliation")!="UNVERIFIED":raise ValueError("resume identity")
            if data.get("detail_version")!=binding["contract"]["detail_version"]:raise ValueError("detail contract")
        result["exit_code"]=p.returncode
        return result
    except (ValueError,TypeError,UnicodeError):
        return {"status":"BLOCKED","reason":"RESUME_OUTPUT_INVALID","exit_code":p.returncode}

def project_dev_state(base: Path, root: Path, session_id: str, source: str,
                      deadline: float, budget: int=DEFAULT_PROJECTION_BUDGET,
                      entry: str="", opted_out: bool=False):
    value=_base(base,root,session_id,source,entry)
    if source=="compact":value["instruction"]=COMPACT_REFRESH
    if opted_out:
        value.update(status="ABSENT",reason="OPT_OUT")
        return _fit(value,budget)
    try:
        binding=load_binding(base)
    except HostError as exc:
        value.update(status="BLOCKED",reason=exc.code,configuration_entry=str(base/"host_runtime.py"))
        return _fit(value,budget)
    value["contract_version"]=binding["contract"]["contract_version"]
    value["manual_resume_argv"]=argv(binding,root,session_id,"resume")
    value["manual_status_argv"]=argv(binding,root,session_id,"status")+["--compact"]
    if value["contract_version"]=="0.3":value["manual_status_argv"] += ["--scope","current"]
    remaining=min(RESUME_WAIT_SECONDS,deadline-time.monotonic()-0.15)
    if remaining<=0.05:
        value.update(reason="HOST_DEADLINE")
        return _fit(value,budget)
    started=time.monotonic()
    result=_read_resume(binding,root,session_id,base,remaining)
    value["resume_elapsed_ms"]=round((time.monotonic()-started)*1000,3)
    value["status"]=result.get("status","UNVERIFIED")
    if "exit_code" in result:value["exit_code"]=result["exit_code"]
    if value["status"]!="OK":
        diagnostics=result.get("diagnostics",[])
        value["reason"]=result.get("reason") or (diagnostics[0].get("code") if diagnostics and isinstance(diagnostics[0],dict) else "RESUME_UNAVAILABLE")
        return _fit(value,budget)
    data=result["data"]
    value.update(generation=result["generation"],state_sha256=data["state_sha256"],detail_version=data.get("detail_version"),
                 state_schema_version=data.get("state_schema_version"),reconciliation_pending=True,
                 active_item_id=data.get("active_item_id"),progress=data.get("progress"),persisted_basis=data.get("persisted_basis"),
                 effective_basis="UNVERIFIED",phase=data.get("phase"),next_action=data.get("next_action"),
                 active_item_summary=data.get("active_item_summary"),omitted=data.get("omitted",{}),unresolved_count=data.get("unresolved_count"))
    if value["contract_version"]=="0.3":
        value["authority_review_required"]=data.get("authority_review_required")
        value["authority_review_count"]=data.get("authority_review_count")
        if data.get("authority_review_count",0):value["authority_review_entry"]="detail --section unresolved (same generation/state_sha256)"
        if data.get("state_schema_version")=="1.0":value["authority_review_note"]="Legacy state: no v2 review records; applicability remains unverified."
    else:
        value["state_schema_version"]="1.0"
    return _fit(value,budget)
