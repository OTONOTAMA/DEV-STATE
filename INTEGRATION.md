# DEV_STATE portable integration contract

## 1. Boundaries

The shipped `dev_state.py` is the common state implementation. Do not recreate its logic in a Skill or Hook. Keep existing memory/checkpoint/authorization rules. DEV_STATE records progress and evidence; no stored state grants permission to execute. AI_DECLARED completion and machine test evidence remain separate.

Keep installation local and small. No daemon, transcript parser, model routing, extra database or automatic project scan. Deploy code separately from chat-owned state. Do not adopt the original development documents' historic paths or unfinished gate labels.

## 2. Preflight / integrity

### Installation scope contract / 導入スコープ契約

- Standard Codex setup = PROJECT-local code/Hook, CHAT / SESSION-owned state.
  Resolve the intended working/Git root and exact current session identity from
  current user intent and host evidence. If clear, proceed within standard setup
  authorization without extra questions. Bionic keeps its chat-owned scratchpad route.
- Installation location and data sharing are separate. Auxiliary Memory may
  share project facts; never use its shared current task or another session's
  DEV_STATE as this chat's progress/GO. Resume only the bound root/owner.
- Inspect existing user/project/plugin Hooks, code, memory, state and trust;
  preserve unrelated handlers and existing data. On conflicts, back up and plan
  the smallest authorized integration, not a blanket overwrite/migration/merge.
  Never forge/copy trust or duplicate a handler across config layers.
- Before creating live state/specs/receipts or private config, inspect Git tracked
  paths and establish appropriate local exclusions. Never stage personal data.
  Ignore rules do not remove already-tracked files; report any existing leak for
  explicit remediation. Package allowlists are not protection for arbitrary projects.
- Local files do not automatically share across users/PCs. Review local read access;
  use one local writer environment, not cloud-synchronized concurrent live state.
- GLOBAL is not a shipped configuration. For nonstandard scope, assess feasibility,
  affected chats, owner selection, duplicate Hooks, changes and test/rollback plan;
  confirm user intent and authorization before changing user-wide settings.

- Codex標準はPROJECT内のコード/HookとCHAT / SESSION別の状態。現在の意図と実機証拠で
  working/Git rootとセッションIDを確定する。明確な標準導入は不要な再質問をしない。
  Bionicはチャット固有scratchpadを維持する。
- 配置と共有は別。Auxiliary Memoryの共有事実・共有タスクや別セッションの進捗/GOを流用しない。
- user/project/pluginの既存Hook・コード・記憶・状態・信頼を確認し、無関係なものとデータを保持。
  競合は保全して最小の承認済み統合で扱う。全体上書き・移行・混合・信頼偽造/コピー・二重登録をしない。
- 実状態・spec・receipts・固有設定を作る前にGit追跡とローカル除外を確認し、個人情報をstageしない。
  ignoreは既存追跡を解除しない。既存混入は無断削除せず対処を確認する。
- ローカルファイルは複数人/複数PCへ自動共有されない。閲覧範囲を確認し、単一ローカル環境で書き込む。
- GLOBALは同梱構成ではない。対応可否・影響・所有・重複・変更・検証/復元を検討し、意図と承認を確認する。

1. Verify every file against `manifest.json` (SHA256 and byte count). `manifest.json` lists all other package files, not itself. The ZIP's externally supplied SHA256 protects the whole archive.
2. Find the actual host Python executable. Python 3.11 or newer is required. Windows/Python 3.14 was tested; another platform/interpreter needs local tests. The runtime has no pip dependencies. The optional jsonschema development test is reported separately if skipped.
3. Run tests from the extracted package root, with a verified interpreter: `python -B -X utf8 -m unittest discover -s DEV_STATE/dev-state-core/tests -v`.
4. Confirm stdout JSON is UTF-8. On Windows the portable launcher sets UTF-8 and calls the adjacent core. Set `DEV_STATE_PYTHON` to the verified executable; an invalid explicit override fails closed.
5. Edit JSON templates for the actual machine. Every path passed to the core, including `--spec`, MUST be absolute. Do not run unresolved placeholders.

Template edits are setup work, not changes to runtime source. Preserve JSON escaping for Windows paths. All identifiers use `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`.

## 3. Manual core route (works without Hooks/Skills)

Choose the current chat's verified absolute root, task ID, environment and context key. The CLI uses the following identity on every operation.

```text
<python> -B -X utf8 <absolute-core> <operation>
  --root <absolute-root> --task-id <task-id>
  --environment <CODEX|BIONIC|OTHER> --context-key <owner-context>
```

At installation, execute `<python> -B -X utf8 <absolute-core> --version`. Verify `contract=DEV_STATE`, `contract_version=0.3`, `write_schema_version=2.0`, `detail_version=2`, the features `scoped_status`, `history`, `migrate`, `committed_cas`, `recovery_pair_validation`, and the core SHA-256. Retain the verified interpreter and core configuration; do not search for Python on every invocation. The supplied PowerShell launcher is an optional Windows compatibility route. Direct Python with an argument array is preferred.

| Operation | Extra arguments | Effect |
|---|---|---|
| init | --spec <absolute-init.json> | Create a new owned state (minimum spec `{"spec_version":"1.0"}`) |
| resume | None | Read-only structural preview; external evidence UNVERIFIED |
| detail | --generation N --state-sha256 HASH --section item --item-id ID | Pinned detail from the same state |
| status | --compact --scope current, or --full --scope all | Reconcile current or all evidence |
| update | --expected-generation N --expected-state-sha256 HASH --spec <absolute-update.json> | Record changed progress using CAS |
| observe / verify | Same write preconditions; operation-specific spec | Capture fingerprints or authorized command evidence |
| retire / reactivate | Same write preconditions; respective operation spec | Manage current and historical references |
| migrate | --expected-generation N --expected-state-sha256 HASH | Explicit same-owner v1.0 to v2.0 migration |
| validate | --full for comprehensive checks | Check state, recovery pair, and evidence |
| recovery-status | None | Inspect recovery and pending-commit conditions |
| reconcile / recover | See CLI help | Explicit reconciliation or recovery |

Use a recent resume or confirmed write response for CAS; request status when evidence must be checked. Do not infer the next generation. On conflicts, read the latest state. On `COMMIT_STATE_UNCERTAIN` or `POST_COMMIT_STATUS_FAILED`, inspect recovery and reread the state before any retry. A verify attempt's execution, committed result and current applicability are separate facts. Do not rerun an uncertain operation blindly. Never edit canonical JSON, receipts or derived STATUS.md directly.

Use actual paths, UTF-8 JSON, and schemas/templates. When task context is sufficient, derive the initial specification from it; ask only when a significant choice is unclear. Resume never initializes absent state. Observe or verify records the evidence for a particular item; keep the agent's semantic completion judgment separate.

For large findings, run the required full status once, capture its raw UTF-8 stdout to a local report using an argument-array subprocess, and retain report SHA-256, generation, state SHA-256, scope, findings SHA-256, and observation times. Read sections from the saved report as needed. Reconcile again only when current evidence is required. There is no fixed state storage cap.

## 4. Codex setup

The optional project-local adapter uses the common v0.3 projection and explicit interpreter/core binding. It reads only the session state belonging to the installed project. Install it under the target working root with the following layout.

```text
<working-root>/DEV_STATE/dev-state-core/dev_state.py
<working-root>/DEV_STATE/codex-adapter-g7/dev_state_codex_hook.py
<working-root>/DEV_STATE/codex-sessions/<session_id>/
```

Run the adapter's `host_runtime.py` once with the verified Python/core paths. The generated binding stays local, outside publication. Configure the appropriate command shell in the hook template, and merge only the SessionStart handler while preserving existing handlers. On Windows PowerShell a quoted executable needs the `&` call operator. Test the exact command using the executing shell before the user trusts the hook. A Windows cmd.exe host needs the corresponding native command syntax. Use the platform-specific `commandWindows` when appropriate.

The handler resolves the installed project's state directory and actual event session ID. It performs a structure-only resume for startup/resume/clear/compact. It never initializes state, runs full evidence reconciliation, or writes progress. On compaction, the event may arrive at the first following turn. The agent should use `resume` or the returned preview and reconcile current evidence only when relying on it. On a blocked call, use the same chat's manual route. Do not substitute another chat's root.

See [SETUP.md](DEV_STATE/codex-adapter-g7/SETUP.md). Review and trust the new definition through the host UI. Confirm both synthetic and actual target-client startup/resume/compaction. Existing user-wide integrations require the same identity/contract, explicit configuration, authority and migration checks; the release does not distribute personal user-wide settings.

## 5. Bionic setup

Use [examples/bionic/README.md](examples/bionic/README.md) and the included fragments. Deploy the common core and schemas at the approved local tool location, and configure the actual Python once. Keep state in the current chat scratchpad (`dev-state/<task-id>`), retaining the task ID, environment BIONIC and existing context key. The existing task-routing/checkpoint guard must resolve the live chat identity and validate the pointer; do not infer ownership from a directory name. The project-specific guard is not distributed.

Add a named structure-only `resume` step to the actual handoff/resume procedure. Preserve related Minimal Resume and host authorization rules. Obtain the preview, generation and state SHA-256 once. If the root is absent, leave it absent. If the adapter cannot obtain a state, use the validated manual route rather than another chat. Direct Python with argv is the ordinary code path; the PowerShell launcher remains optional. No new Skill selection or process-wide hook is necessary to use the core.

Update the operating policy to use `resume` or the last confirmed write response for CAS. Check `status --compact --scope current` when adopting recorded evidence, preserving necessary tests. Authorization applies to the approved work scope; do not require a separate approval list for commands already covered by that scope. Each verify receipt records the command, exit status and evidence.

## 6. Upgrade / migration / rollback

1. Confirm current host configuration, code version, ownership and the approved migration targets. Coordinate writers and preserve the old executable, configuration, current/previous state, receipts, logs and recovery files in a verified backup. Do not include real chat state in public packages.
2. Install the matching v0.3 common core and adapter. Confirm the contract and source hash. Read the existing owned state with resume, then check recovery status. Validate the recovery pair and resolve pending work before migration. Preserve existing orphan/staging data and diagnose its role without replaying old commands.
3. For each approved old 1.0 state, explicitly invoke `migrate --expected-generation N --expected-state-sha256 HASH` with its unchanged identity/root. Before migration, write operations that require v2 are blocked. Verify that the old current is preserved as previous, old receipts remain intact, schema is 2.0, and the new generation/hash match the response.
4. Run `resume`, `validate --full` and `recovery-status`. Check recovery pair, pending status and evidence reconciliation separately. Existing STALE evidence may require targeted revalidation; do not refresh fingerprints merely to clear an error. Keep absent chats uninitialized.
5. Never reconnect the old v0.2 core to a 2.0 state. Before rollback, preserve the latest progress and evidence. Use a compatible core/reader. The `check_legacy_compatibility.py` guard checks the exact old v0.2 core and both state generations in the original root; use its `--help` and supply actual owner identity. Reconnecting or restoring an older version must account for the intervening changes.

Migration above upgrades the format while preserving ownership and storage root. Moving state to a different root or chat requires a separate decision: copying files does not carry ownership. A summary can guide the destination chat; establish its state and relevant evidence independently.
