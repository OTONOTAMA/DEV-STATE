"""Independent boundary regressions against frozen v0.3 acceptance clauses."""
import json
import sys
import unittest
import test_v03_acceptance as support


class Audit(unittest.TestCase):
    setUp = support.V03Acceptance.setUp
    tearDown = support.V03Acceptance.tearDown
    state_hash = support.V03Acceptance.state_hash
    write_json = support.V03Acceptance.write_json
    call = support.V03Acceptance.call
    init = support.V03Acceptance.init
    verify_spec = support.V03Acceptance.verify_spec
    _write_legacy_v1 = support.V03Acceptance._write_legacy_v1
    def read_state(self):
        return json.loads((self.root / 'current.json').read_text(encoding='utf-8'))

    def write_state(self, state):
        (self.root / 'current.json').write_text(json.dumps(state), encoding='utf-8')

    def verify(self, command='audit', code=0, **kwargs):
        spec = self.verify_spec(command)
        spec['argv'] = [sys.executable, '-c', f'raise SystemExit({code})']
        spec.update(kwargs)
        return self.call('verify', '--spec', str(self.write_json('audit-verify.json', spec)), expect=0 if code == 0 else 1)

    def test_c03_history_error_does_not_downgrade_independent_pin(self):
        self.init()
        self.verify(); self.verify()
        state = self.read_state()
        old = self.root / state['evidence_history'][0]['reference']['path']
        old.write_bytes(old.read_bytes() + b' ')
        result = self.call('status', '--full', '--scope', 'all', expect=1)
        self.assertEqual(result['data']['item_basis_results'][0]['effective_basis'], 'MACHINE_VERIFIED')

    def test_c11_nonpass_pin_cannot_be_effectively_verified(self):
        self.init(); self.verify(code=7)
        state = self.read_state(); item = state['items'][0]
        item['basis'] = 'MACHINE_VERIFIED'; item['basis_receipt_id'] = item['receipt_refs'][0]['receipt_id']
        self.write_state(state)
        row = self.call('status', '--full')['data']['item_basis_results'][0]
        self.assertEqual(row['effective_basis'], 'UNVERIFIED')
        self.assertIsNone(row['basis_receipt_id'])

    def test_c10_update_omitted_set_and_wrong_array_type(self):
        self.init()
        before = self.state_hash()
        self.call('update', '--spec', str(self.write_json('empty.json', {'spec_version':'1.0'})))
        self.assertEqual(before, self.state_hash())
        self.call('update', '--spec', str(self.write_json('bad.json', {'spec_version':'1.0','upsert_items':False})), expect=2)

    def test_c12_legacy_writes_require_migration(self):
        self.init(); self._write_legacy_v1(verified=False)
        before = self.state_hash()
        result = self.call('verify', '--spec', str(self.write_json('legacy.json', self.verify_spec())), expect=1)
        self.assertEqual(result['diagnostics'][0]['code'], 'MIGRATION_REQUIRED')
        self.assertEqual(before, self.state_hash())

    def test_c13_recovery_status_rejects_missing_previous(self):
        self.init()
        self.call('update','--spec',str(self.write_json('update.json',{'spec_version':'1.0','set':{'next_action':'next'}})))
        (self.root/'previous.json').unlink()
        result = self.call('recovery-status', expect=1)
        self.assertFalse(result['data']['recovery_pair_ok'])

    def test_c06_status_observed_interval_and_active_basis(self):
        self.init(); self.verify()
        result = self.call('status','--compact')['data']
        self.assertIsInstance(result['observed_from'],str)
        self.assertIsInstance(result['observed_until'],str)
        self.assertEqual(result['effective_basis'], 'MACHINE_VERIFIED')
        self.assertEqual(len(result['item_basis_results']),1)

    def test_c10_bool_generation_rejected(self):
        self.init(); state=self.read_state(); state['generation']=True; self.write_state(state)
        self.call('resume',expect=1)

    def test_c05_100_identical_reconciles_do_not_change_state(self):
        self.init()
        observe={'spec_version':'1.0','item_id':'core','artifacts':[{'artifact_id':'e','path':str(self.sample),'role':'test'}]}
        self.call('observe','--spec',str(self.write_json('observe.json',observe)))
        self.sample.write_text('changed',encoding='utf-8')
        self.call('reconcile','--commit','--scope','current')
        before=self.state_hash()
        for _ in range(100):
            result=self.call('reconcile','--commit','--scope','current')
            self.assertFalse(result['changed'])
            self.assertEqual(self.state_hash(),before)
        self.assertEqual(len(self.read_state()['finding_events']),1)

    def test_c04_authority_outside_artifact_root_and_change_resolution(self):
        self.init()
        authority=self.base/'authority.md'; authority.write_text('old',encoding='utf-8')
        self.call('update','--spec',str(self.write_json('declare.json',{'spec_version':'1.0','declare_authority_refs':[{'authority_id':'a','path':str(authority),'role':'requirements'}]})))
        obs=self.write_json('auth-observe.json',{'spec_version':'1.0','item_id':'core','authority_ids':['a']})
        self.call('observe','--spec',str(obs)); self.call('status','--compact')
        authority.write_text('new',encoding='utf-8')
        changed=self.call('observe','--spec',str(obs))
        self.assertEqual(len(changed['data']['authority_changes']),1)
        self.assertEqual(changed['data']['authority_changes'][0]['reason'],'AUTHORITY_REOBSERVED')
        data=self.call('resume')['data']; self.assertEqual(data['authority_review_count'],1)
        uid=self.read_state()['unresolved'][0]['unresolved_id']
        self.call('update','--spec',str(self.write_json('resolve.json',{'spec_version':'1.0','resolve_unresolved_ids':[uid]})))
        self.assertEqual(self.call('resume')['data']['authority_review_count'],0)

    def test_c13_previous_reference_is_not_orphan(self):
        self.init();self.verify()
        state=self.read_state()
        self.call('update','--spec',str(self.write_json('advance.json',{'spec_version':'1.0','set':{'next_action':'advance'}})))
        current=self.read_state(); current['items'][0]['receipt_refs']=[];current['items'][0]['basis_receipt_id']=None;current['items'][0]['basis']='UNVERIFIED'
        self.write_state(current)
        data=self.call('validate','--full')
        self.assertFalse(any(d.get('code')=='ORPHAN_RECEIPT' for d in data['diagnostics']))

    def test_c09_different_owner_current_even_when_structure_broken(self):
        self.init();self.call('update','--spec',str(self.write_json('advance.json',{'spec_version':'1.0','set':{'next_action':'next'}})))
        state=self.read_state();state['owner_context']['context_key']='someone-else';state['items']=False
        self.write_state(state); before=self.state_hash()
        result=self.call('resume',expect=1)
        self.assertEqual(result['status'],'MISMATCH')
        import hashlib
        prev=hashlib.sha256((self.root/'previous.json').read_bytes()).hexdigest()
        self.call('recover','--current-invalid-sha256',before,'--expected-previous-sha256',prev,expect=1)
        self.assertEqual(before,self.state_hash())

    def test_c10_json_schemas_accept_real_state_receipt_and_spec(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest('development-only jsonschema dependency unavailable')
        schemas=support.CORE.parent/'schemas'
        validators={}
        for path in schemas.glob('*.json'):
            schema=json.loads(path.read_text(encoding='utf-8'));Draft202012Validator.check_schema(schema)
            validators[path.name]=Draft202012Validator(schema)
        self.init();self.verify()
        state=self.read_state();validators['current-v2.schema.json'].validate(state)
        for p in (self.root/'receipts').glob('*.json'):
            validators['receipt-v1.schema.json'].validate(json.loads(p.read_text(encoding='utf-8')))
        for spec in (self.verify_spec(),{'spec_version':'1.0'},{'spec_version':'1.0','set':{'next_action':'日本語'}}):
            validators['operation-spec-v1.schema.json'].validate(spec)
        for invalid in ({'spec_version':'1.0','upsert_items':False},{'spec_version':'1.0','unknown':True}):
            self.assertFalse(validators['operation-spec-v1.schema.json'].is_valid(invalid))
            self.call('update','--spec',str(self.write_json('schema-invalid.json',invalid)),expect=2)
        state['generation']=True
        self.assertFalse(validators['current-v2.schema.json'].is_valid(state)); self.write_state(state)
        self.call('resume',expect=1)

    def test_c08_same_size_restored_mtime_is_rechecked(self):
        import os
        self.init()
        observe={'spec_version':'1.0','item_id':'core','artifacts':[{'artifact_id':'e','path':str(self.sample),'role':'test'}]}
        self.call('observe','--spec',str(self.write_json('observe.json',observe)))
        before=self.sample.stat(); self.sample.write_bytes(b'changed!');os.utime(self.sample,ns=(before.st_atime_ns,before.st_mtime_ns))
        result=self.call('status','--full',expect=1)
        self.assertTrue(any(f['code']=='ARTIFACT_STALE' for f in result['data']['findings']))

    def test_c07_light_update_does_not_read_old_evidence(self):
        import importlib.util
        self.init();self.verify()
        spec=importlib.util.spec_from_file_location('audit_io_core',support.CORE);core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
        def forbidden(*args,**kwargs):
            raise AssertionError('update must not run reconciliation')
        core.reconcile_state=forbidden
        state=self.read_state()
        update=self.write_json('light.json',{'spec_version':'1.0','set':{'next_action':'light'}})
        args=core.make_parser().parse_args(['update','--root',str(self.root),'--task-id','acceptance','--environment','CODEX','--context-key','acceptance','--expected-generation',str(state['generation']),'--expected-state-sha256',self.state_hash(),'--spec',str(update)])
        result,code=core.op_update(args)
        self.assertEqual(code,0);self.assertTrue(result['changed'])

    def test_c04_retained_copy_is_actual_reactivated_path(self):
        self.init()
        observe={'spec_version':'1.0','item_id':'core','artifacts':[{'artifact_id':'e','path':str(self.sample),'role':'test'}]}
        self.call('observe','--spec',str(self.write_json('observe.json',observe)))
        retained=self.artifacts/'retained.txt';retained.write_bytes(self.sample.read_bytes())
        self.call('retire','--spec',str(self.write_json('retire.json',{'spec_version':'1.0','references':[{'kind':'ARTIFACT','item_id':'core','ref_id':'e','reason':'preserved','retained_path':str(retained)}]})))
        hist=self.read_state()['evidence_history'][0]
        self.sample.write_text('new data',encoding='utf-8')
        self.call('reactivate','--spec',str(self.write_json('reactivate.json',{'spec_version':'1.0','history_id':hist['history_id'],'source':'retained'})))
        ref=self.read_state()['items'][0]['artifact_refs'][0]
        self.assertEqual(ref['path'],str(retained.resolve()))
        self.assertEqual(self.read_state()['evidence_history'][0],hist)

    def test_c13_legacy_recovery_copy_is_reported_separately(self):
        self.init()
        legacy=self.root/'.staging'/('recovery-'+'a'*32);legacy.mkdir(parents=True)
        (legacy/'invalid-current.json').write_bytes(b'{broken')
        result=self.call('validate','--full')
        self.assertEqual(result['data']['legacy_recovery_copies'][0]['status'],'LEGACY_RECOVERY_COPY_UNVERIFIED')
        (legacy/'other.bin').write_bytes(b'unknown')
        result=self.call('validate','--full',expect=1)
        self.assertTrue(any(d.get('code')=='ORPHAN_STAGING' for d in result['diagnostics']))
        self.assertEqual(result['data']['evidence_reconciliation'],'HASH_MATCH')

    def test_c12_migrate_cas_wrong_hash_leaves_legacy_unchanged(self):
        self.init();state,raw=self._write_legacy_v1(verified=False)
        self.call('migrate','--expected-generation',str(state['generation']),'--expected-state-sha256','0'*64,expect=3)
        self.assertEqual((self.root/'current.json').read_bytes(),raw)

    def test_c09_foreign_marker_cannot_be_cleared(self):
        self.init();state=self.read_state();current=self.state_hash()
        marker={'journal_version':1,'task_id':'other-task','owner_context':dict(state['owner_context'],context_key='other-chat'),'stage_id':'state-commit-'+'a'*32,'before_current_sha256':current,'before_previous_sha256':None,'candidate_current_sha256':'b'*64,'required_previous_sha256':None,'replace_previous':False}
        path=self.root/'.pending-commit.json';path.write_text(json.dumps(marker),encoding='utf-8')
        result=self.call('recovery-status',expect=1)
        self.assertEqual(result['status'],'MISMATCH')
        result=self.call('update','--spec',str(self.write_json('update.json',{'spec_version':'1.0','set':{'next_action':'bad'}})),expect=1)
        self.assertEqual(result['status'],'MISMATCH');self.assertEqual(self.state_hash(),current)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')),marker)
