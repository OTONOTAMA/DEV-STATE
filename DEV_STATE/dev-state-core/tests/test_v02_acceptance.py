"""Focused DEV_STATE v0.2 acceptance checks (C01-C12)."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "dev_state.py"
RUNS = Path(__file__).resolve().parents[2] / "test-runs"


class V02Acceptance(unittest.TestCase):
    def setUp(self):
        RUNS.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v02-accept-", dir=str(RUNS))
        self.base = Path(self.temp.name)
        self.root = self.base / "state"
        self.artifacts = self.base / "artifacts"
        self.artifacts.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write_json(self, name, value):
        path = self.base / name
        path.write_bytes((json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        return path

    def state_hash(self):
        return hashlib.sha256((self.root / "current.json").read_bytes()).hexdigest()

    def call(self, operation, *args, expect=None):
        args = list(args)
        if operation in {"update", "observe", "verify", "reconcile", "recover"} and "--expected-state-sha256" not in args and "--current-invalid-sha256" not in args:
            if (self.root / "current.json").is_file():
                args += ["--expected-state-sha256", self.state_hash()]
        argv = [sys.executable, "-B", "-X", "utf8", str(CORE), operation,
                "--root", str(self.root), "--task-id", "acceptance", "--environment", "CODEX", "--context-key", "acceptance", *args]
        completed = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        self.assertEqual(completed.stderr, b"", completed.stderr.decode("utf-8", "replace"))
        self.assertTrue(completed.stdout.endswith(b"\n"), completed.stdout[-128:])
        result = json.loads(completed.stdout.decode("utf-8"))
        if expect is not None:
            self.assertEqual(completed.returncode, expect, result)
        return completed.returncode, result

    def init(self, **overrides):
        spec = {"spec_version": "1.0", "phase": "acceptance", "active_item_id": "main",
                "next_action": "continue", "artifact_roots": [str(self.artifacts)],
                "items": [{"item_id": "main", "summary": "acceptance item", "progress": "IN_PROGRESS", "basis": "AI_DECLARED"}],
                "unresolved": [], "authority_declarations": []}
        spec.update(overrides)
        return self.call("init", "--spec", str(self.write_json("init.json", spec)), expect=0)[1]

    def test_c01_resume_preserves_state_and_receipts_byte_for_byte(self):
        self.init()
        verify = {"spec_version": "1.0", "item_id": "main", "verification_surface": "test", "command_or_test_id": "c01", "argv": [sys.executable, "-c", "print('ok')"], "cwd": str(self.artifacts), "timeout_seconds": 10, "success_exit_codes": [0], "required_artifacts": []}
        self.call("verify", "--expected-generation", "1", "--spec", str(self.write_json("verify.json", verify)), expect=0)
        before = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in [self.root / "current.json", self.root / "previous.json", *sorted((self.root / "receipts").glob("*"))]}
        generation = json.loads((self.root / "current.json").read_text(encoding="utf-8"))["generation"]
        _, resume = self.call("resume", expect=0)
        after = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in [self.root / "current.json", self.root / "previous.json", *sorted((self.root / "receipts").glob("*"))]}
        self.assertEqual(resume["data"]["reconciliation"], "UNVERIFIED")
        self.assertEqual(resume["generation"], generation)
        self.assertEqual(before, after)

    def test_c02_large_fixture_crosses_all_former_capacity_limits(self):
        roots = []
        for index in range(17):
            path = self.base / f"root-{index:02d}"
            path.mkdir()
            roots.append(str(path))
        items = [{"item_id": f"item-{index:03d}", "summary": "概要" * 90,
                  "progress": "IN_PROGRESS", "basis": "AI_DECLARED"} for index in range(500)]
        unresolved = [{"unresolved_id": f"pending-{index:03d}", "summary": "未解決" * 30,
                       "affects_item_ids": ["item-000"], "basis": "AI_DECLARED",
                       "unlock_condition": "条件" * 40} for index in range(40)]
        long_text = "次の作業" * 300
        init_spec = {"spec_version": "1.0", "phase": "段階" * 300, "active_item_id": "item-000",
                     "next_action": long_text, "artifact_roots": roots, "items": items,
                     "unresolved": unresolved, "authority_declarations": []}
        spec_path = self.write_json("large-init.json", init_spec)
        self.assertGreater(spec_path.stat().st_size, 65536)
        self.call("init", "--spec", str(spec_path), expect=0)
        self.assertGreater((self.root / "current.json").stat().st_size, 65536)
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual((len(state["items"]), len(state["unresolved"]), len(state["artifact_roots"])), (500, 40, 17))
        self.assertEqual(state["next_action"], long_text)

        artifact_paths = []
        for index in range(40):
            path = Path(roots[0]) / f"evidence-{index:02d}.txt"
            path.write_text(f"evidence-{index}", encoding="utf-8")
            artifact_paths.append(path)
        observe_spec = {"spec_version": "1.0", "item_id": "item-000",
                        "artifacts": [{"artifact_id": f"evidence-{index:02d}", "path": str(path), "role": "capacity"}
                                      for index, path in enumerate(artifact_paths)], "authority_ids": []}
        self.call("observe", "--expected-generation", "1", "--spec", str(self.write_json("observe.json", observe_spec)), expect=0)
        for path in artifact_paths:
            path.write_text("changed evidence", encoding="utf-8")
        _, reconcile = self.call("reconcile", "--commit", "--expected-generation", "2", expect=0)
        self.assertEqual(len(reconcile["diagnostics"]), 40)

        verify_spec = {"spec_version": "1.0", "item_id": "item-000", "verification_surface": "test",
                       "command_or_test_id": "receipt-capacity", "argv": [sys.executable, "-c", "print('ok')"],
                       "cwd": roots[0], "timeout_seconds": 10, "success_exit_codes": [0], "required_artifacts": []}
        for index in range(33):
            self.call("verify", "--expected-generation", str(3 + index), "--spec",
                      str(self.write_json(f"verify-{index}.json", verify_spec)), expect=0)
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        item = next(item for item in state["items"] if item["item_id"] == "item-000")
        self.assertGreater(len(item["artifact_refs"]), 32)
        self.assertLessEqual(len(item["receipt_refs"]), 2)
        self.assertGreaterEqual(len(state["evidence_history"]), 30)
        self.assertGreater(len(state["finding_events"]), 0)
        self.assertGreater(len((self.root / "current.json").read_bytes()), 65536)

        _, compact = self.call("status", "--compact", expect=1)
        self.assertIsInstance(compact, dict)
        detail_hash = self.state_hash()
        detail_pages = []
        detail_offset = 0
        while True:
            _, detail = self.call("detail", "--generation", str(state["generation"]), "--state-sha256", detail_hash,
                                  "--section", "finding-events", "--offset", str(detail_offset), "--page-chars", "4096", expect=0)
            self.assertGreater(detail["data"]["total_chars"], 4096)
            detail_pages.append(detail["data"]["content"])
            detail_offset = detail["data"]["next_offset"]
            if detail_offset is None:
                break
        all_diagnostics = json.loads("".join(detail_pages))
        self.assertEqual(all_diagnostics, state["finding_events"])
        self.assertGreater(len(all_diagnostics), 0)
        validate_code, validate = self.call("validate", "--full", expect=1)
        self.assertEqual(validate["status"], "STALE")
        self.assertEqual(validate_code, 1)

        marker = {"spec_version": "1.0", "set": {"next_action": "recover-preserved-body"},
                  "upsert_items": [], "upsert_unresolved": [], "resolve_unresolved_ids": [],
                  "declare_authority_refs": [], "remove_authority_ids": []}
        current_generation = state["generation"]
        self.call("update", "--expected-generation", str(current_generation), "--spec", str(self.write_json("marker.json", marker)), expect=0)
        previous_hash = hashlib.sha256((self.root / "previous.json").read_bytes()).hexdigest()
        recovered_generation = json.loads((self.root / "current.json").read_text(encoding="utf-8"))["generation"]
        _, recovered = self.call("recover", "--expected-generation", str(recovered_generation),
                                 "--expected-previous-sha256", previous_hash, expect=0)
        restored = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        restored_item = next(item for item in restored["items"] if item["item_id"] == "item-000")
        self.assertEqual(restored["next_action"], long_text)
        self.assertGreater(len(restored_item["artifact_refs"]), 32)
        self.assertLessEqual(len(restored_item["receipt_refs"]), 2)
        self.assertGreaterEqual(len(restored["evidence_history"]), 30)
        self.assertGreater(len(restored["finding_events"]), 0)
        self.assertEqual(recovered["generation"], recovered_generation + 1)

    def test_c03_detail_pages_reassemble_unicode_and_boundaries(self):
        long_text = "日本語𠮷🙂" * 1100
        self.init()
        update = {"spec_version": "1.0", "set": {"next_action": long_text}, "upsert_items": [],
                  "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []}
        self.call("update", "--expected-generation", "1", "--spec", str(self.write_json("long-action.json", update)), expect=0)
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        digest = self.state_hash()
        _, one = self.call("detail", "--generation", str(state["generation"]), "--state-sha256", digest,
                           "--section", "next-action", "--page-chars", "1", expect=0)
        self.assertEqual(one["data"]["content"], long_text[0])
        chunks = []
        offset = 0
        while True:
            _, page = self.call("detail", "--generation", str(state["generation"]), "--state-sha256", digest,
                                "--section", "next-action", "--offset", str(offset), "--page-chars", "1024", expect=0)
            chunks.append(page["data"]["content"])
            self.assertEqual(page["data"]["content_sha256"], hashlib.sha256(long_text.encode("utf-8")).hexdigest())
            offset = page["data"]["next_offset"]
            if offset is None:
                break
        self.assertEqual("".join(chunks), long_text)
        _, end = self.call("detail", "--generation", str(state["generation"]), "--state-sha256", digest,
                           "--section", "next-action", "--offset", str(len(long_text)), expect=0)
        self.assertEqual(end["data"]["content"], "")
        self.assertIsNone(end["data"]["next_offset"])
        _, past = self.call("detail", "--generation", str(state["generation"]), "--state-sha256", digest,
                            "--section", "next-action", "--offset", str(len(long_text) + 1), expect=2)
        self.assertEqual(past["diagnostics"][0]["code"], "DETAIL_OFFSET_INVALID")
        _, full = self.call("status", "--full", expect=0)
        self.assertEqual(full["data"]["state"]["next_action"], long_text)

    def test_c04_detail_rejects_same_generation_byte_replacement(self):
        self.init()
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        old_hash = self.state_hash()
        state["next_action"] = "different bytes, same generation"
        (self.root / "current.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _, result = self.call("detail", "--generation", "1", "--state-sha256", old_hash,
                              "--section", "next-action", expect=3)
        self.assertEqual(result["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")

    def test_c06_c10_commit_fault_boundaries_are_recoverable_or_detected(self):
        update = {"spec_version": "1.0", "set": {"next_action": "fault-boundary-update"}, "upsert_items": [],
                  "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []}
        cases = ("stage-current", "marker-publish", "current-replace", "previous-replace", "marker-remove", "stage-cleanup")
        for case in cases:
            with self.subTest(boundary=case):
                self.root = self.base / case / "state"
                self.root.parent.mkdir(parents=True, exist_ok=True)
                self.init()
                before = (self.root / "current.json").read_bytes()
                script = '''import importlib.util,sys
from pathlib import Path
core,root,case,spec,expected=sys.argv[1:]
loader=importlib.util.spec_from_file_location("ds",core); m=importlib.util.module_from_spec(loader); loader.loader.exec_module(m)
root=Path(root); old=m.write_bytes_atomic
if case in {"stage-current","marker-publish","current-replace","previous-replace"}:
 count=0
 def injected(path,data):
  global count
  p=Path(path); match=False
  if case=="stage-current": match=p.name=="current.json" and p.parent.name.startswith("state-commit-")
  elif case=="marker-publish": match=p==root/".pending-commit.json"
  elif case=="current-replace": match=p==root/"current.json"
  elif case=="previous-replace": match=p==root/"previous.json"
  if match:
   count+=1
   if (case!="current-replace" or count==1): raise m.CoreError("FAILED","INJECTED_"+case.upper().replace("-","_"),"fault injected",4)
  return old(path,data)
 m.write_bytes_atomic=injected
elif case=="marker-remove":
 old_unlink=Path.unlink
 def injected_unlink(path,*args,**kwargs):
  if Path(path)==root/".pending-commit.json": raise OSError("fault injected")
  return old_unlink(path,*args,**kwargs)
 Path.unlink=injected_unlink
elif case=="stage-cleanup":
 old_remove=m.shutil.rmtree
 def injected_remove(path,*args,**kwargs):
  if Path(path).name.startswith("state-commit-"): raise OSError("fault injected")
  return old_remove(path,*args,**kwargs)
 m.shutil.rmtree=injected_remove
raise SystemExit(m.main(["update","--root",str(root),"--task-id","acceptance","--environment","CODEX","--context-key","acceptance","--expected-generation","1","--expected-state-sha256",expected,"--spec",spec]))
'''
                proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(CORE), str(self.root), case,
                                       str(self.write_json(f"{case}.json", update)), self.state_hash()],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(proc.returncode, 4, proc.stdout.decode("utf-8", "replace"))
                self.assertEqual(proc.stderr, b"")
                state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
                if case in {"stage-current", "marker-publish", "current-replace"}:
                    self.assertEqual((self.root / "current.json").read_bytes(), before)
                    self.assertEqual(state["generation"], 1)
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                elif case in {"previous-replace", "marker-remove"}:
                    self.assertEqual(state["generation"], 2)
                    self.assertTrue((self.root / ".pending-commit.json").exists())
                    _, recovery = self.call("recovery-status", expect=1)
                    self.assertTrue(recovery["data"]["pending_commit"])
                    retry = {**update, "set": {"next_action": "fault-boundary-recovered"}}
                    self.call("update", "--expected-generation", "2", "--spec", str(self.write_json(f"{case}-resume.json", retry)), expect=0)
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                    self.assertEqual(json.loads((self.root / "current.json").read_text(encoding="utf-8"))["generation"], 3)
                else:
                    self.assertEqual(state["generation"], 2)
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                    code, validation = self.call("validate", "--full", expect=1)
                    self.assertEqual(code, 1)
                    codes = {item.get("code") for item in validation.get("diagnostics", [])}
                    self.assertIn("ORPHAN_STAGING", codes)

    def test_c10_process_exit_at_journal_boundaries_preserves_a_readable_outcome(self):
        update = {"spec_version": "1.0", "set": {"next_action": "crash-boundary-update"}, "upsert_items": [],
                  "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []}
        cases = ("stage-current", "marker-publish", "current-replace", "previous-replace", "marker-remove", "stage-cleanup")
        for case in cases:
            with self.subTest(boundary=case):
                self.root = self.base / ("crash-" + case) / "state"
                self.root.parent.mkdir(parents=True, exist_ok=True)
                self.init()
                before = (self.root / "current.json").read_bytes()
                script = '''import importlib.util,os,sys
from pathlib import Path
core,root,case,spec,expected=sys.argv[1:]
loader=importlib.util.spec_from_file_location("ds",core); m=importlib.util.module_from_spec(loader); loader.loader.exec_module(m)
root=Path(root); old=m.write_bytes_atomic
if case in {"stage-current","marker-publish","current-replace","previous-replace"}:
 def wrapped(path,data):
  result=old(path,data); p=Path(path)
  match=(case=="stage-current" and p.name=="current.json" and p.parent.name.startswith("state-commit-")) or (case=="marker-publish" and p==root/".pending-commit.json") or (case=="current-replace" and p==root/"current.json") or (case=="previous-replace" and p==root/"previous.json")
  if match: os._exit(91)
  return result
 m.write_bytes_atomic=wrapped
elif case=="marker-remove":
 unlink=Path.unlink
 def wrapped_unlink(path,*args,**kwargs):
  result=unlink(path,*args,**kwargs)
  if Path(path)==root/".pending-commit.json": os._exit(91)
  return result
 Path.unlink=wrapped_unlink
elif case=="stage-cleanup":
 remove=m.shutil.rmtree
 def wrapped_remove(path,*args,**kwargs):
  result=remove(path,*args,**kwargs)
  if Path(path).name.startswith("state-commit-"): os._exit(91)
  return result
 m.shutil.rmtree=wrapped_remove
raise SystemExit(m.main(["update","--root",str(root),"--task-id","acceptance","--environment","CODEX","--context-key","acceptance","--expected-generation","1","--expected-state-sha256",expected,"--spec",spec]))
'''
                crashed = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(CORE), str(self.root), case,
                                           str(self.write_json(f"crash-{case}.json", update)), self.state_hash()],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(crashed.returncode, 91)
                self.assertEqual(crashed.stderr, b"")
                state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
                if case in {"stage-current", "marker-publish"}:
                    self.assertEqual((self.root / "current.json").read_bytes(), before)
                    self.assertEqual(state["generation"], 1)
                else:
                    self.assertEqual(state["generation"], 2)
                if case in {"marker-publish", "current-replace", "previous-replace"}:
                    self.assertTrue((self.root / ".pending-commit.json").is_file())
                    _, recovery = self.call("recovery-status", expect=1)
                    self.assertTrue(recovery["data"]["pending_commit"])
                    generation = state["generation"]
                    self.call("update", "--expected-generation", str(generation),
                              "--spec", str(self.write_json(f"crash-{case}-continue.json", update)), expect=0)
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                elif case == "marker-remove":
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                    _, validation = self.call("validate", "--full", expect=1)
                    codes = {item.get("code") for item in validation.get("diagnostics", [])}
                    self.assertIn("ORPHAN_STAGING", codes)
                elif case == "stage-cleanup":
                    self.assertFalse((self.root / ".pending-commit.json").exists())
                    self.assertFalse(any((self.root / ".staging").iterdir()))
                    self.call("status", "--compact", expect=0)

    def test_c07_exact_stream_caps_are_independent_and_overflow_is_not_verified(self):
        self.init(items=[{"item_id": "main", "summary": "acceptance item", "progress": "IN_PROGRESS", "basis": "AI_DECLARED"},
                         {"item_id": "limited", "summary": "output-limit case", "progress": "IN_PROGRESS", "basis": "AI_DECLARED"}])
        exact = {"spec_version": "1.0", "item_id": "main", "verification_surface": "test", "command_or_test_id": "exact-streams",
                 "argv": [sys.executable, "-c", "import sys; sys.stdout.write('o'*16); sys.stderr.write('e'*8)"],
                 "cwd": str(self.artifacts), "timeout_seconds": 10, "stdout_limit_bytes": 16, "stderr_limit_bytes": 8,
                 "success_exit_codes": [0], "required_artifacts": []}
        _, result = self.call("verify", "--expected-generation", "1", "--spec", str(self.write_json("exact.json", exact)), expect=0)
        receipt_path = self.root / "receipts" / f"{result['data']['receipt_id']}.json"
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual((receipt["stdout"]["bytes"], receipt["stderr"]["bytes"]), (16, 8))
        self.assertFalse(receipt["stdout"]["truncated"])
        self.assertFalse(receipt["stderr"]["truncated"])
        over = dict(exact)
        over["item_id"] = "limited"
        over["command_or_test_id"] = "one-byte-over"
        over["argv"] = [sys.executable, "-c", "import sys; sys.stdout.write('o'*17); sys.stderr.write('e'*3)"]
        _, limited = self.call("verify", "--expected-generation", "2", "--spec", str(self.write_json("over.json", over)), expect=1)
        self.assertEqual(limited["data"]["result"], "OUTPUT_LIMIT")
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        limited_item = next(item for item in state["items"] if item["item_id"] == "limited")
        self.assertNotEqual(limited_item["basis"], "MACHINE_VERIFIED")
        concurrent = {"spec_version": "1.0", "item_id": "main", "verification_surface": "test", "command_or_test_id": "concurrent-streams",
                      "argv": [sys.executable, "-c", "import sys; sys.stdout.write('o'*262144); sys.stderr.write('e'*262144)"],
                      "cwd": str(self.artifacts), "timeout_seconds": 10, "stdout_limit_bytes": 262144,
                      "stderr_limit_bytes": 262144, "success_exit_codes": [0], "required_artifacts": []}
        _, concurrent_result = self.call("verify", "--expected-generation", "3", "--spec",
                                         str(self.write_json("concurrent.json", concurrent)), expect=0)
        concurrent_receipt = json.loads((self.root / "receipts" / f"{concurrent_result['data']['receipt_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual((concurrent_receipt["stdout"]["bytes"], concurrent_receipt["stderr"]["bytes"]), (262144, 262144))

    def test_c09_recovery_hash_changes_and_old_cas_is_rejected(self):
        self.init()
        fixed = "2026-11-24T00:00:00.000000Z"
        update = {"spec_version": "1.0", "set": {"next_action": "generation-two"}, "upsert_items": [],
                  "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []}
        update_path = self.write_json("fixed-update.json", update)
        child = f'''import importlib.util,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location("ds", sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
m.now_utc=lambda: {fixed!r}
raise SystemExit(m.main(["update","--root",sys.argv[2],"--task-id","acceptance","--environment","CODEX","--context-key","acceptance","--expected-generation","1","--expected-state-sha256",sys.argv[3],"--spec",sys.argv[4]]))
'''
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", child, str(CORE), str(self.root), self.state_hash(), str(update_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((p.returncode, p.stderr), (0, b""), p.stdout)
        before_corruption = (self.root / "current.json").read_bytes()
        before_state = json.loads(before_corruption.decode("utf-8"))
        self.assertEqual((before_state["generation"], before_state["updated_at"]), (2, fixed))
        (self.root / "current.json").write_bytes(b"invalid-current")
        invalid_hash = hashlib.sha256(b"invalid-current").hexdigest()
        previous_hash = hashlib.sha256((self.root / "previous.json").read_bytes()).hexdigest()
        recover_child = f'''import importlib.util,sys
spec=importlib.util.spec_from_file_location("ds",sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
m.now_utc=lambda: {fixed!r}
raise SystemExit(m.main(["recover","--root",sys.argv[2],"--task-id","acceptance","--environment","CODEX","--context-key","acceptance","--current-invalid-sha256",sys.argv[3],"--expected-previous-sha256",sys.argv[4]]))
'''
        recovery = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", recover_child, str(CORE), str(self.root), invalid_hash, previous_hash], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((recovery.returncode, recovery.stderr), (0, b""), recovery.stdout)
        recovered = json.loads(recovery.stdout.decode("utf-8"))
        after = (self.root / "current.json").read_bytes()
        after_state = json.loads(after.decode("utf-8"))
        self.assertEqual(after_state["generation"], 2)
        self.assertEqual(after_state["updated_at"], fixed)
        self.assertNotEqual(hashlib.sha256(before_corruption).hexdigest(), hashlib.sha256(after).hexdigest())
        self.assertTrue(any(d["code"] == "RECOVERY_APPLIED" for d in after_state["diagnostics"]))
        old_hash = hashlib.sha256(before_corruption).hexdigest()
        _, stale = self.call("update", "--expected-generation", "2", "--expected-state-sha256", old_hash,
                             "--spec", str(self.write_json("old-cas.json", {"spec_version": "1.0", "set": {"next_action": "must reject"}, "upsert_items": [], "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []})), expect=3)
        self.assertEqual(stale["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")
        current_before_rejections = (self.root / "current.json").read_bytes()
        observe = {"spec_version": "1.0", "item_id": "main", "artifacts": [], "authority_ids": []}
        _, stale_observe = self.call("observe", "--expected-generation", "2", "--expected-state-sha256", old_hash,
                                     "--spec", str(self.write_json("old-observe.json", observe)), expect=3)
        self.assertEqual(stale_observe["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")
        verify = {"spec_version": "1.0", "item_id": "main", "verification_surface": "test", "command_or_test_id": "must-not-run",
                  "argv": [sys.executable, "-c", "raise SystemExit(90)"], "cwd": str(self.artifacts), "timeout_seconds": 10,
                  "success_exit_codes": [0], "required_artifacts": []}
        _, stale_verify = self.call("verify", "--expected-generation", "2", "--expected-state-sha256", old_hash,
                                    "--spec", str(self.write_json("old-verify.json", verify)), expect=3)
        self.assertEqual(stale_verify["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")
        _, stale_reconcile = self.call("reconcile", "--commit", "--expected-generation", "2", "--expected-state-sha256", old_hash, expect=3)
        self.assertEqual(stale_reconcile["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")
        previous_hash = hashlib.sha256((self.root / "previous.json").read_bytes()).hexdigest()
        _, stale_recover = self.call("recover", "--expected-generation", "2", "--expected-state-sha256", old_hash,
                                     "--expected-previous-sha256", previous_hash, expect=3)
        self.assertEqual(stale_recover["diagnostics"][0]["code"], "STATE_VERSION_CHANGED")
        self.assertEqual((self.root / "current.json").read_bytes(), current_before_rejections)

    def test_c11_resume_and_detail_do_not_hash_external_artifacts(self):
        artifact = self.artifacts / "observed.txt"
        artifact.write_text("unchanged", encoding="utf-8")
        self.init()
        observe = {"spec_version": "1.0", "item_id": "main", "artifacts": [{"artifact_id": "external", "path": str(artifact), "role": "probe"}], "authority_ids": []}
        self.call("observe", "--expected-generation", "1", "--spec", str(self.write_json("observe.json", observe)), expect=0)
        child = '''import importlib.util,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location("ds",sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
external=Path(sys.argv[3]).resolve(); old=m.sha256_file
def guarded(path):
 p=Path(path).resolve()
 if p==external: raise AssertionError("external artifact was read")
 return old(path)
m.sha256_file=guarded
common=["--root",sys.argv[2],"--task-id","acceptance","--environment","CODEX","--context-key","acceptance"]
if m.main(["resume",*common])!=0: raise SystemExit(10)
state=m.read_json(Path(sys.argv[2])/"current.json")
if m.main(["detail",*common,"--generation",str(state["generation"]),"--state-sha256",m.sha256_bytes((Path(sys.argv[2])/"current.json").read_bytes()),"--section","next-action"])!=0: raise SystemExit(11)
'''
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", child, str(CORE), str(self.root), str(artifact)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        envelopes = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(envelopes[0]["data"]["reconciliation"], "UNVERIFIED")
        self.assertNotEqual(envelopes[0]["data"]["reconciliation"], "HASH_MATCH")

    def test_c12_invalid_recovery_precondition_preserves_all_state_files(self):
        self.init()
        update = {"spec_version": "1.0", "set": {"next_action": "second"}, "upsert_items": [],
                  "upsert_unresolved": [], "resolve_unresolved_ids": [], "declare_authority_refs": [], "remove_authority_ids": []}
        self.call("update", "--expected-generation", "1", "--spec", str(self.write_json("second.json", update)), expect=0)
        before = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in [self.root / "current.json", self.root / "previous.json", *sorted((self.root / "receipts").glob("*"))]}
        _, rejected = self.call("recover", "--expected-generation", "2", "--expected-previous-sha256", "0" * 64,
                                expect=3)
        after = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in [self.root / "current.json", self.root / "previous.json", *sorted((self.root / "receipts").glob("*"))]}
        self.assertEqual(rejected["diagnostics"][0]["code"], "PREVIOUS_HASH_MISMATCH")
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
