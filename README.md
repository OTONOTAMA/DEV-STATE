# DEV-STATE

[English](#english) · [日本語](#日本語)

## English

DEV-STATE helps an AI agent record the state of a development task and recover its working position after an interruption. It keeps the current stage, completed work, open issues, next action, and the files or test results supporting that record.

Each chat or session owns its own state. Projects can share the tool. For decisions, preferences and findings that should carry across chats, use project-shared auxiliary memory. [Codex](https://github.com/OTONOTAMA/Codex-Auxiliary-Memory) · [Bionic](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory)

### What changed in v1.3.0

The common core v0.3 is designed for long-running development tasks.

- **Faster routine work.** `resume` and ordinary `update` avoid scanning the entire evidence collection. Use `status --scope current` when the currently relevant evidence needs to be checked.
- **Keep evidence as the task grows.** Move superseded references into history, preserve original receipts, and retrieve full historical reconciliation when needed.
- **Explicit migration and recovery.** Existing v0.2 states can be read and migrated in place to state schema 2.0 with generation and SHA-256 checks. Preserve the old state and evidence before migrating.

The same v0.3 core is used in both Codex and Bionic. In a controlled two-chat workload, the new host integration completed in 6.34 seconds compared with 36.23 seconds previously (about 82% less elapsed time). Actual performance depends on the state, evidence, hardware, and workflow. See [validation scope](docs/VALIDATION.md).

### Download and set up

Download **DEV_STATE-v1.3.0.zip** and **SHA256SUMS.txt** from the [v1.3.0 release](https://github.com/OTONOTAMA/DEV-STATE/releases/tag/v1.3.0). Compare the ZIP's SHA-256 with the published checksum, then extract it to a new directory. The release ZIP contains the installation files and both host integration guides.

From the extracted package root, verify the manifest and run the isolated tests:

```text
python -B -X utf8 tools/release.py --verify
```

Use a working Python 3.11 or newer interpreter. Windows with Python 3.14 is the primary validation environment. Runtime code uses the Python standard library; `jsonschema` is optional for the isolated schema conformance test and a skipped test is reported separately.

> Read README.md and INTEGRATION.md, verify the package and set up DEV-STATE for the current chat. For an existing installation, back up the old state and migrate approved chats explicitly. Keep the existing hooks, checkpoint rules and memory. Verify the installed route, state and actual host events.

### Use it during development

- **Start a task** with `init`. Record the stage, work items and next action in the current chat's state. A temporary chat can leave DEV-STATE uninitialized.
- **Record a milestone** with `update`. Use `observe` to record file fingerprints, or `verify` to run a test within the user's authorized work and retain its result.
- **Resume after an interruption** with `resume`. Read additional sections using `detail` with the same generation and state SHA-256. Use `status --compact --scope current` when relying on the current evidence.
- **Manage growing evidence.** Use `retire` when a reference has served its purpose, `reactivate` when retained evidence becomes relevant again, and `status --full --scope all` for comprehensive evidence reconciliation. Use `validate --full` to check the state, evidence and recovery pair.

Routine writes use a recent `resume` response or the previous confirmed write response for their generation and state SHA-256. On a conflict, read the latest state and reconsider the update.

### Codex and Bionic

- **Codex** can install shared code at the project working root with chat state under `DEV_STATE/codex-sessions/<session_id>/`. The optional read-only SessionStart hook provides a resume preview at startup, resume, clear and after compaction. Configure the verified Python once and confirm actual hook delivery in the target client. [Codex adapter setup](DEV_STATE/codex-adapter-g7/SETUP.md)
- **Bionic** uses the same common core and each chat's own scratchpad. Integrate `resume` into the existing handoff/resume procedure, using its actual ownership and checkpoint rules. Direct Python invocation also works without automated hooks. [Bionic integration examples](examples/bionic/README.md)

The package provides portable project-local setup and manual integration guidance. Existing host-wide installations can use the same core with their own registered chat routes.

### Operating policy example

Put these rules in the project instructions Codex reads, such as `AGENTS.md`. In Bionic, keep them in the operating document referenced by the existing start and handoff procedures.

```markdown
- Split work into units small enough to resume after an interruption. Save each confirmed result before starting the next unit. Save a changed next action at phase changes and intentional stops.
- Record confirmed progress, results, evidence references, open items, and the next action. Distinguish the agent's assessment from machine-verified evidence.
- After compaction in Codex or a handoff in Bionic, read this chat's DEV-STATE using resume. Use detail for additional information. If relying on recorded validation, use status --compact --scope current to check relevant evidence.
- Use the generation and state SHA-256 from resume or the last confirmed write for ordinary updates. On a conflict, read the latest state and reconsider the update.
- Update when the task state materially changes. Perform tests within the scope of the current authorization. Keep each result in its receipt. Retire superseded evidence with a reason and retain its history.
- Treat current user instructions as authoritative. A saved state, receipt, or handoff does not authorize further execution.
```

### Example: resume a CSV export task

1. **Save at the end of a work item.** The agent finishes the CSV export implementation and runs its unit tests. It records the result, the receipt reference, and “open an exported sample in Excel” as the next action. The Excel check remains pending.
2. **After compaction in Codex.** Use the hook's same-chat `resume` preview or run `resume` manually. If the next action depends on the unit-test evidence, reconcile it using `status --compact --scope current`. Continue with the pending check when the record and current evidence agree.
3. **After a handoff in Bionic.** Use `resume` on the current chat's scratchpad state. If the handoff differs from the recorded state, use the relevant specification and evidence to decide where to resume.
4. **After later changes.** Save the new result and preserve previous evidence. Retire superseded references when they no longer support a current decision. The historical receipt is still available.

### Upgrade an existing installation

Back up the old code and state, check ownership and recovery status, then install the matching v0.3 core and host integration. Migrate each approved existing state explicitly using `migrate` with the latest generation and state SHA-256. Check the migrated state with `resume` and `validate --full`. Keep new state schema 2.0 connected to a compatible core.

[Integration guide](INTEGRATION.md) · [Validation scope](docs/VALIDATION.md) · [Removal](docs/UNINSTALL.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)

## 日本語

DEV-STATEは、AIが開発を中断しても、続きから作業できるようにするツールです。いまの工程、完了した作業、残っている課題、次にやること、その裏付けとなるファイルやテスト結果を記録します。

記録は**チャット単位**です。ツール本体はプロジェクト内で共用できます。複数のチャットで使う方針・好み・調査結果は、プロジェクト共有の補助記憶に残します。 [Codex版](https://github.com/OTONOTAMA/Codex-Auxiliary-Memory) · [Bionic版](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory)

### v1.3.0で変わったこと

共通コアv0.3は、長期にわたる開発での運用を重視しています。

- **普段の処理を軽量化。** `resume` と通常の `update` では、蓄積された証拠を毎回全量照合する処理を省きます。現在必要な証拠は `status --scope current` で確認します。
- **過去の証拠を保全。** 役割を終えた参照を履歴へ移し、元のテスト実行記録を保持します。必要に応じて過去の証拠を含めた照合も行えます。
- **移行と復旧の改善。** 旧v0.2の状態を読み取れます。移行前の記録を保全し、世代とSHA-256を照合して新しい状態形式2.0へ移行します。

CodexとBionicで同じv0.3コアを使用しています。2チャットの標準作業を比較した試験では、旧版36.23秒から新版6.34秒となり、処理時間は約82%減少しました。実際の効果は状態の規模、証拠、PC環境や運用方法によって異なります。[検証範囲](docs/VALIDATION.md)

### ダウンロードと導入

[v1.3.0のリリース](https://github.com/OTONOTAMA/DEV-STATE/releases/tag/v1.3.0)から **DEV_STATE-v1.3.0.zip** と **SHA256SUMS.txt** を取得します。ZIPのSHA-256を照合し、新しいフォルダーに展開します。導入用ファイルと両環境の連携ガイドはリリースZIPに含まれています。

展開したフォルダーで、配布ファイルの整合性確認と隔離テストを実行します。

```text
python -B -X utf8 tools/release.py --verify
```

Python 3.11以上の動作確認済みの実行環境を使用します。主な検証環境はWindowsとPython 3.14です。実行時はPython標準ライブラリを使用します。隔離テストのJSON Schema検証では任意で `jsonschema` を使用し、未実行の試験は分けて報告します。

> README.mdとINTEGRATION.mdを読んで、配布物を検証し、このチャット用にDEV-STATEを導入して。既存環境を更新する場合は旧状態を保全し、承認されたチャットの移行も実施して。既存のフック、チェックポイント、補助記憶は維持し、導入後の経路と状態、実際の動作を確認して。

### 普段の使い方

- **作業を始める**（`init`）。このチャットの工程、作業項目、次にやることを登録します。一時的に使うチャットでは初期化を省略できます。
- **区切りで進捗を残す**（`update`）。何が済み、何が残っているかを更新します。ファイルのハッシュは `observe`、許可されたテストの実行結果は `verify` で記録できます。
- **中断した作業を再開する**（`resume`）。まず概要を読み取り、詳細は同じ世代・状態SHA-256の `detail` で取得します。現在の証拠を確認する場合は `status --compact --scope current` を使います。
- **蓄積された証拠を整理する。** 役割を終えた参照は `retire` で履歴化し、再び必要になれば `reactivate` で戻します。履歴を含む証拠の照合は `status --full --scope all`、状態全体と復旧情報の確認は `validate --full` で行います。

通常の更新には `resume` または前回の確定した書き込み結果の世代・状態SHA-256を使います。書き込みが競合した場合は最新の状態を読み、更新する内容を判断し直します。

### CodexとBionicで使う

- **Codex**では、プロジェクトの作業ルートに共通コードを置き、状態を `DEV_STATE/codex-sessions/<session_id>/` に分ける構成を利用できます。任意の読み取り専用フックが起動・再開・クリア・圧縮後に概要を渡します。Pythonを設定して、導入先で実際にフックが動作することを確認します。 [Codexアダプターの設定](DEV_STATE/codex-adapter-g7/SETUP.md)
- **Bionic**では、共通コアを使い、状態はチャット固有の作業領域（scratchpad）に置きます。既存の引き継ぎ・再開手順に `resume` を組み込み、現在チャットの所有情報を使います。Pythonから直接呼び出すこともできます。 [Bionic連携の参考例](examples/bionic/README.md)

配布版にはプロジェクト内への導入方法と手動連携の説明が含まれています。既存の全チャット共通の導入環境も、それぞれのチャットの正規経路を維持したまま同じコアで更新できます。

### 運用ポリシーの設定例

Codexでは、AIが読む `AGENTS.md` などのプロジェクト指示に置きます。Bionicでは、既存の開始・引き継ぎ手順から参照する運用文書に置きます。

```markdown
- 中断しても復元できる大きさに作業を分ける。各作業の結果が確定したら、次へ進む前に保存する。工程を移るときや意図して中断するときも、確定した進捗と再開位置を保存する。
- 確定した進捗、結果、証拠の参照先、未解決事項、次にやることを記録する。AIが判断した進捗と、ツールで確認したテスト結果を区別する。
- Codexのコンテキスト圧縮直後やBionicの引き継ぎ直後は、このチャットのDEV-STATEをresumeで確認してから再開する。詳細はdetail、保存済みの検証結果に依拠する場合はstatus --compact --scope currentで必要な証拠を確認する。
- 通常更新に使う世代と状態SHA-256はresumeまたは前回の確定応答から取得する。書き込みが競合したら最新版を読み、更新内容を判断し直す。
- 状態に実質的な変化がある場合だけ更新する。承認された作業範囲内でテストを実行し、証跡を残す。役割を終えた証拠の参照は理由を添えて履歴化する。
- 現在のユーザー指示を優先する。保存済みの状態・実行記録・引き継ぎメモを実行許可として扱わない。
```

### 運用例　CSV出力の開発を途中から再開する

1. **作業が一区切りついたら保存する。** CSV出力の実装と単体テストが済んだら、実装の完了、テスト結果の参照先、次にやる「出力したサンプルをExcelで開いて確認する」を記録します。Excelでの確認は未実施のまま残します。
2. **Codexでコンテキスト圧縮が入ったら。** フックの `resume` の概要を確認します。概要が見えていなければ手動で `resume` を実行します。単体テストの結果に依拠して進める場合は `status --compact --scope current` で必要な証拠を照合し、現物と合っていれば残りの確認へ進みます。
3. **Bionicで引き継ぎから戻ったら。** このチャットの作業領域にあるDEV-STATEを `resume` で確認します。引き継ぎメモと記録が食い違う箇所は、該当する仕様や証拠を確かめて再開位置を判断します。
4. **その後に改修が入ったら。** 新しい結果を保存し、過去の証拠は保持します。現在の判断に使わなくなった参照は履歴化し、必要になったときに元の実行記録を確認できます。

### 既存環境の更新

旧コードと状態をバックアップし、所有情報と復旧状態を確認してから、v0.3の共通コアと対応する接続部品を導入します。承認された既存チャットの状態ごとに、最新の世代・状態SHA-256を確認して `migrate` で明示的に移行します。移行後は `resume` と `validate --full` で確認します。新しい状態形式2.0には対応するコアを接続してください。

[連携ガイド](INTEGRATION.md) · [検証範囲](docs/VALIDATION.md) · [撤去手順](docs/UNINSTALL.md) · [変更履歴](CHANGELOG.md) · [MITライセンス](LICENSE)
