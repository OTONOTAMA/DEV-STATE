"""DEV_STATE v0.3 acceptance probes for schema, history, scope, and light paths."""
import hashlib
import contextlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "dev_state.py"
RUNS = Path(__file__).resolve().parents[2] / "test-runs"


class V03Acceptance(unittest.TestCase):
    def setUp(self):
        RUNS.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="v03-accept-", dir=str(RUNS))
        self.base = Path(self.temp.name)
        self.root = self.base / "state"
        self.artifacts = self.base / "artifacts"
        self.artifacts.mkdir()
        self.sample = self.artifacts / "evidence.txt"
        self.sample.write_text("baseline", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def state_hash(self):
        return hashlib.sha256((self.root / "current.json").read_bytes()).hexdigest()

    def write_json(self, name, obj):
        p = self.base / name
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return p

    def call(self, op, *args, expect=0):
        args = list(args)
        argv = [sys.executable, "-B", "-X", "utf8", str(CORE), op,
                "--root", str(self.root), "--task-id", "acceptance", "--environment", "CODEX", "--context-key", "acceptance"]
        if op in {"update", "observe", "verify", "reconcile", "recover", "migrate", "retire", "reactivate"} and (self.root / "current.json").is_file() and "--expected-state-sha256" not in args and "--current-invalid-sha256" not in args:
            data = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
            args += ["--expected-generation", str(data["generation"]), "--expected-state-sha256", self.state_hash()]
        p = subprocess.run(argv + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.stderr, b"", p.stderr.decode("utf-8", "replace"))
        self.assertTrue(p.stdout.endswith(b"\n"), p.stdout[-80:])
        data = json.loads(p.stdout.decode("utf-8"))
        self.assertEqual(p.returncode, expect, data)
        return data

    def init(self):
        spec = {"spec_version":"1.0", "phase":"build", "active_item_id":"core", "next_action":"test",
                "artifact_roots":[str(self.artifacts)], "items":[{"item_id":"core","summary":"core","progress":"IN_PROGRESS","basis":"AI_DECLARED"}],
                "unresolved":[], "authority_declarations":[]}
        return self.call("init", "--spec", str(self.write_json("init.json", spec)))

    def verify_spec(self, command_id="same", retain=False):
        return {"spec_version":"1.0","item_id":"core","verification_surface":"acceptance","command_or_test_id":command_id,
                "argv":[sys.executable,"-c","print('ok')"],"cwd":str(self.artifacts),"success_exit_codes":[0],"required_artifacts":[],"retain_current":retain}

    def test_version_and_new_state_schema(self):
        p = subprocess.run([sys.executable, str(CORE), "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0); self.assertEqual(p.stderr, b"")
        version = json.loads(p.stdout)
        self.assertEqual((version["contract_version"], version["write_schema_version"], version["detail_version"]), ("0.3","2.0",2))
        self.init()
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema_version"], "2.0")
        self.assertEqual(state["evidence_history"], [])
        self.assertIsNone(state["items"][0]["basis_receipt_id"])

    def test_noop_update_keeps_generation_and_integrity_unverified(self):
        self.init()
        g = json.loads((self.root / "current.json").read_text(encoding="utf-8"))["generation"]
        spec = {"spec_version":"1.0", "set":{"next_action":"test"}}
        result = self.call("update", "--spec", str(self.write_json("noop.json", spec)))
        self.assertFalse(result["changed"]); self.assertEqual(result["generation"], g)
        # Update does not inspect prior external evidence to render STATUS.md.
        self.call("observe", "--spec", str(self.write_json("observe.json", {"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}]})))
        self.sample.unlink()
        update = {"spec_version":"1.0", "set":{"next_action":"continue"}}
        self.call("update", "--spec", str(self.write_json("update.json", update)))
        self.assertIn("Integrity: UNVERIFIED", (self.root / "STATUS.md").read_text(encoding="utf-8"))

    def test_migrate_v1_preserves_previous_bytes_and_receipt_shape(self):
        self.init()
        state_path = self.root / "current.json"
        old = json.loads(state_path.read_text(encoding="utf-8"))
        old["schema_version"] = "1.0"
        old.pop("evidence_history"); old.pop("finding_events"); old.pop("reactivation_events")
        for item in old["items"]: item.pop("basis_receipt_id")
        for unresolved in old["unresolved"]: unresolved.pop("kind"); unresolved.pop("history_id")
        raw = (json.dumps(old, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        state_path.write_bytes(raw)
        result = self.call("migrate", "--expected-generation", str(old["generation"]), "--expected-state-sha256", hashlib.sha256(raw).hexdigest())
        migrated = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertTrue(result["changed"]); self.assertEqual(migrated["schema_version"], "2.0")
        self.assertEqual((self.root / "previous.json").read_bytes(), raw)

    def _write_legacy_v1(self, *, verified=True):
        state_path = self.root / "current.json"
        old = json.loads(state_path.read_text(encoding="utf-8"))
        old["schema_version"] = "1.0"
        old.pop("evidence_history"); old.pop("finding_events"); old.pop("reactivation_events")
        for item in old["items"]:
            item.pop("basis_receipt_id")
            item["basis"] = "MACHINE_VERIFIED" if verified else "AI_DECLARED"
            for ref in item["receipt_refs"]:
                ref.pop("operation_key", None); ref.pop("committed_generation", None); ref.pop("retain_current", None)
        for unresolved in old["unresolved"]:
            unresolved.pop("kind"); unresolved.pop("history_id")
        raw = (json.dumps(old, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        state_path.write_bytes(raw)
        return old, raw

    def test_legacy_machine_basis_requires_equivalent_pass_and_explicit_pin(self):
        self.init()
        self.call("verify", "--spec", str(self.write_json("legacy-verify.json", self.verify_spec("legacy"))))
        old, raw = self._write_legacy_v1()
        status = self.call("status", "--full")
        row = status["data"]["item_basis_results"][0]
        self.assertEqual(row["effective_basis"], "MACHINE_VERIFIED")
        self.assertEqual(row["reason_code"], "MATCH")
        self.assertIsNotNone(row["candidate_receipt_id"])
        migrated = self.call("migrate", "--expected-generation", str(old["generation"],), "--expected-state-sha256", hashlib.sha256(raw).hexdigest())
        self.assertTrue(migrated["changed"])
        reconciled = self.call("reconcile", "--commit", "--scope", "all")
        self.assertTrue(reconciled["changed"])
        current = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        item = current["items"][0]
        self.assertEqual(item["basis"], "MACHINE_VERIFIED")
        self.assertEqual(item["basis_receipt_id"], row["candidate_receipt_id"])

    def test_legacy_machine_basis_without_proof_downgrades_on_commit(self):
        self.init()
        old, raw = self._write_legacy_v1()
        status = self.call("status", "--full")
        self.assertEqual(status["data"]["item_basis_results"][0]["effective_basis"], "UNVERIFIED")
        self.call("migrate", "--expected-generation", str(old["generation"]), "--expected-state-sha256", hashlib.sha256(raw).hexdigest())
        result = self.call("reconcile", "--commit", "--scope", "all")
        self.assertTrue(result["changed"])
        current = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(current["items"][0]["basis"], "UNVERIFIED")
        self.assertIsNone(current["items"][0]["basis_receipt_id"])
        events = [x for x in current["finding_events"] if x["finding"]["code"] == "LEGACY_BASIS_UNCERTAIN"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "OPEN")

    def test_c08_same_physical_file_is_measured_once_with_independent_expectations(self):
        self.init()
        observe = {"spec_version":"1.0", "item_id":"core", "artifacts":[
            {"artifact_id":"first", "path":str(self.sample), "role":"test"},
            {"artifact_id":"second", "path":str(self.sample), "role":"test"}]}
        self.call("observe", "--spec", str(self.write_json("same-file.json", observe)))
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        state["items"][0]["artifact_refs"][1]["sha256"] = "0" * 64
        module_spec = importlib.util.spec_from_file_location("dev_state_candidate_io_cache", CORE)
        module = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
        reads = []
        original = module.sha256_file_stable
        def counted(path, *, include_bytes=False):
            if Path(path).resolve() == self.sample.resolve(): reads.append(str(Path(path).resolve()))
            return original(path, include_bytes=include_bytes)
        module.sha256_file_stable = counted
        rec, findings, _ = module.reconcile_state(self.root, state, "current", {})
        self.assertEqual(reads, [str(self.sample.resolve())])
        stale = [f for f in findings if f["code"] == "ARTIFACT_STALE"]
        self.assertEqual(len(stale), 1)
        self.assertEqual(stale[0]["ref_id"], "second")

    def test_c13_full_validate_rejects_inventory_change_during_snapshot(self):
        self.init()
        module_spec = importlib.util.spec_from_file_location("dev_state_candidate_inventory_probe", CORE)
        module = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(module)
        calls = {"count":0}
        def changing_inventory(root):
            calls["count"] += 1
            return {"current.json": ("before" if calls["count"] == 1 else "after",)}
        module.managed_inventory = changing_inventory
        args = module.make_parser().parse_args(["validate", "--root", str(self.root), "--task-id", "acceptance", "--environment", "CODEX", "--context-key", "acceptance", "--full"])
        with self.assertRaises(module.CoreError) as raised:
            module.op_validate(args)
        self.assertEqual(raised.exception.code, "STATE_VERSION_CHANGED")
        self.assertEqual(calls["count"], 2)

    def test_retire_and_reactivate_preserve_reference_history(self):
        self.init()
        self.call("observe", "--spec", str(self.write_json("observe.json", {"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}]})))
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        rec = state["items"][0]["receipt_refs"][0]
        spec = {"spec_version":"1.0","references":[{"kind":"ARTIFACT","item_id":"core","ref_id":"evidence","reason":"test complete"},{"kind":"RECEIPT","item_id":"core","ref_id":rec["receipt_id"],"reason":"test complete"}]}
        self.call("retire", "--spec", str(self.write_json("retire.json", spec)))
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        hist = next(x for x in state["evidence_history"] if x["kind"]=="ARTIFACT")
        result = self.call("reactivate", "--spec", str(self.write_json("reactivate.json", {"spec_version":"1.0","history_id":hist["history_id"]})))
        final = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertTrue(result["changed"]); self.assertEqual(final["items"][0]["artifact_refs"][0]["artifact_id"], "evidence")
        self.assertEqual(len(final["reactivation_events"]), 1)

    def test_retire_reactivate_measure_external_files_outside_writer_lock(self):
        self.init()
        self.call("observe", "--spec", str(self.write_json("observe-lock.json", {"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}]})))
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        retire_spec = {"spec_version":"1.0","references":[{"kind":"ARTIFACT","item_id":"core","ref_id":"evidence","reason":"test lock boundary","retained_path":str(self.sample)}]}
        module_spec = importlib.util.spec_from_file_location("dev_state_candidate_lock_probe", CORE)
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
        depth = {"value":0}
        original_lock = module.writer_lock
        original_measure = module.sha256_file_stable

        @contextlib.contextmanager
        def tracking_lock(root):
            with original_lock(root):
                depth["value"] += 1
                try:
                    yield
                finally:
                    depth["value"] -= 1

        def tracking_measure(path, *, include_bytes=False):
            self.assertEqual(depth["value"], 0, "external file I/O must run outside writer lock")
            return original_measure(path, include_bytes=include_bytes)

        module.writer_lock = tracking_lock
        module.sha256_file_stable = tracking_measure
        args = module.make_parser().parse_args(["retire", "--root", str(self.root), "--task-id", "acceptance", "--environment", "CODEX", "--context-key", "acceptance", "--expected-generation", str(state["generation"]), "--expected-state-sha256", self.state_hash(), "--spec", str(self.write_json("retire-lock.json", retire_spec))])
        retired, code = module.op_retire(args)
        self.assertEqual(code, 0, retired)
        retired_state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        history_id = next(x["history_id"] for x in retired_state["evidence_history"] if x["kind"]=="ARTIFACT")
        reactivate_args = module.make_parser().parse_args(["reactivate", "--root", str(self.root), "--task-id", "acceptance", "--environment", "CODEX", "--context-key", "acceptance", "--expected-generation", str(retired_state["generation"]), "--expected-state-sha256", self.state_hash(), "--spec", str(self.write_json("reactivate-lock.json", {"spec_version":"1.0","history_id":history_id,"source":"retained"}))])
        reactivated, code = module.op_reactivate(reactivate_args)
        self.assertEqual(code, 0, reactivated)
        final_state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual([x["artifact_id"] for x in final_state["items"][0]["artifact_refs"]], ["evidence"])

    def test_scope_current_skips_tampered_history_but_all_detects_it(self):
        self.init()
        for n in range(2):
            self.call("verify", "--spec", str(self.write_json(f"verify{n}.json", self.verify_spec())))
        state = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(state["evidence_history"]), 1)
        old_receipt = self.root / state["evidence_history"][0]["reference"]["path"]
        old_receipt.write_bytes(old_receipt.read_bytes() + b" ")
        current = self.call("status", "--compact", "--scope", "current", expect=0)
        all_scope = self.call("status", "--full", "--scope", "all", expect=1)
        self.assertEqual(current["data"]["scope"], "current")
        self.assertEqual(all_scope["data"]["scope"], "all")
        self.assertTrue(any(f["source_kind"]=="HISTORY" for f in all_scope["data"]["findings"]))

    def test_reconcile_events_deduplicate_and_resolve(self):
        self.init()
        self.call("observe", "--spec", str(self.write_json("observe.json", {"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}]})))
        self.sample.write_text("changed", encoding="utf-8")
        result = self.call("reconcile", "--commit", "--scope", "all", expect=0)
        after = json.loads((self.root / "current.json").read_text(encoding="utf-8")); count=len(after["finding_events"]); gen=after["generation"]
        again = self.call("reconcile", "--commit", "--scope", "all", expect=0)
        stable = json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertFalse(again["changed"]); self.assertEqual(stable["generation"],gen); self.assertEqual(len(stable["finding_events"]),count)
        self.sample.write_text("baseline", encoding="utf-8")
        self.call("reconcile", "--commit", "--scope", "all", expect=0)
        final=json.loads((self.root / "current.json").read_text(encoding="utf-8"))
        self.assertEqual(final["finding_events"][-1]["event"],"RESOLVE")

    def test_repeated_verify_archives_prior_same_key_and_pins_latest(self):
        self.init()
        first=self.call("verify","--spec",str(self.write_json("v1.json",self.verify_spec())))
        second=self.call("verify","--spec",str(self.write_json("v2.json",self.verify_spec())))
        state=json.loads((self.root/"current.json").read_text(encoding="utf-8")); item=state["items"][0]
        self.assertEqual(len(item["receipt_refs"]),1); self.assertEqual(item["basis_receipt_id"],second["data"]["receipt_id"])
        self.assertEqual(state["evidence_history"][0]["successor"]["ref_id"],second["data"]["receipt_id"])
        self.assertEqual(len(list((self.root/"receipts").glob("*.json"))),2)

    def test_failed_verify_invalidates_previous_pin(self):
        self.init()
        self.call("verify","--spec",str(self.write_json("pass.json",self.verify_spec("pass"))))
        failed=self.verify_spec("fail");failed["argv"]=[sys.executable,"-c","raise SystemExit(7)"]
        result=self.call("verify","--spec",str(self.write_json("fail.json",failed)),expect=1)
        state=json.loads((self.root/"current.json").read_text(encoding="utf-8")); item=state["items"][0]
        self.assertEqual(result["data"]["attempt_state"],"COMMITTED")
        self.assertEqual(item["basis"],"UNVERIFIED");self.assertIsNone(item["basis_receipt_id"])

    def test_repeated_observation_keeps_retained_current_receipt(self):
        self.init()
        first={"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}],"retain_current":True}
        second={**first,"retain_current":False}
        self.call("observe","--spec",str(self.write_json("o1.json",first)))
        self.call("observe","--spec",str(self.write_json("o2.json",second)))
        state=json.loads((self.root/"current.json").read_text(encoding="utf-8"));item=state["items"][0]
        self.assertEqual(len(item["receipt_refs"]),2)
        self.assertFalse(any(x["reference"]["retain_current"] is False for x in state["evidence_history"] if x["kind"]=="RECEIPT"))

    def test_resume_detail_and_update_do_not_require_old_external_artifact(self):
        self.init()
        self.call("observe","--spec",str(self.write_json("observe.json",{"spec_version":"1.0","item_id":"core","artifacts":[{"artifact_id":"evidence","path":str(self.sample),"role":"test"}]})))
        self.sample.unlink()
        resume=self.call("resume")
        detail=self.call("detail","--generation",str(resume["generation"]),"--state-sha256",resume["data"]["state_sha256"],"--section","item","--item-id","core")
        self.assertEqual(detail["status"],"OK")
        self.call("update","--spec",str(self.write_json("update.json",{"spec_version":"1.0","set":{"next_action":"resume without old file"}})))

    def test_duplicate_upsert_is_rejected_without_mutation(self):
        self.init();before=self.state_hash()
        duplicate={"spec_version":"1.0","upsert_items":[{"item_id":"core","summary":"a","progress":"IN_PROGRESS","basis":"AI_DECLARED"},{"item_id":"core","summary":"b","progress":"IN_PROGRESS","basis":"AI_DECLARED"}]}
        self.call("update","--spec",str(self.write_json("duplicate.json",duplicate)),expect=2)
        self.assertEqual(self.state_hash(),before)


if __name__ == "__main__":
    unittest.main()
