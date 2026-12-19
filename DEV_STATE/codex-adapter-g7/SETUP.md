# Codex adapter setup / Codex連携部品の導入

The project-local adapter reads the current chat's DEV-STATE at startup, resume, clear and after compaction. The v0.3 `resume` preview is structural; it does not reconcile all evidence. See [INTEGRATION.md](../../INTEGRATION.md).

## Setup

1. Verify the ZIP and manifest. Use Python 3.11 or newer; Windows/Python 3.14 is the primary validation environment.
2. Place `DEV_STATE/dev-state-core/` and `DEV_STATE/codex-adapter-g7/` directly below the intended working root, preserving layout. Chat state is under `DEV_STATE/codex-sessions/<session_id>/`. Preserve existing state and other handlers.
3. Configure the verified interpreter and adjacent core once from the working root:

```text
python -B -X utf8 DEV_STATE/codex-adapter-g7/host_runtime.py --python <ABSOLUTE_PYTHON> --core <ABSOLUTE_CORE>
```

Check contract 0.3, write schema 2.0, required features and SHA-256. This writes `dev-state-binding.json`, a target-local file excluded from the release. Reconfigure after moving or changing the core/interpreter.

4. Replace the template placeholders with actual absolute paths and merge the SessionStart handler into the appropriate project configuration. Do not overwrite unrelated handlers or duplicate the same hook at multiple configuration levels. Test the exact launch syntax for the host shell. In Windows PowerShell use `& "<ABSOLUTE_PYTHON>" -B -X utf8 "<ABSOLUTE_ADAPTER_SCRIPT>"`; for cmd.exe use its native executable quoting. The template's `commandWindows` illustrates PowerShell syntax.
5. Have the user review/trust the actual definition in the host's normal UI. Do not copy trust records.
6. Confirm correct session ID and state. The adapter returns ABSENT for an uninitialized chat without creating state. Initialize only if needed, with the exact session ID as task ID and context key.

## Runtime checks and upgrade

- Check startup, resume, clear and compact previews, including exact session ID, state generation/SHA-256 and UNVERIFIED external evidence. Check the manual route after timeout/failure. The hook never updates the state.
- After compaction (including the first following turn), resume the same chat; check `status --compact --scope current` when relying on validated evidence. Use explicit current CAS for updates.
- For existing v0.2 state, preserve and explicitly migrate approved roots according to the integration guide. Run `resume`, `validate --full`, `recovery-status` after migration. Never attach a 2.0 state to an older 1.0-only core.

## 日本語

プロジェクトの作業ルートに共通コードとアダプターを配置し、実際に使うPythonと共通コアを `host_runtime.py` で一度登録します。登録済みのPythonとコアの指紋は移設・更新時に再確認してください。生成される設定は導入先固有です。

テンプレートの実行ファイルを実際の絶対パスに置き換え、実行シェルに適したコマンドを検証します。Windows PowerShellで引用符付きの実行ファイルを指定する場合は呼出し演算子 `&` を付けます。既存のフックと共存するように設定を統合し、利用者が正規の信頼確認を行います。

フックは起動・再開・クリア・コンテキスト圧縮後に同じチャットの `resume` の概要を取得します。未初期化の状態はそのままにし、進捗の書込は行いません。圧縮後には実際の通知を確かめてから運用してください。既存状態は所有情報・復旧情報を確認し、承認された範囲で明示的に移行します。手動イベント試験と実際のクライアント通知は分けて確かめます。
