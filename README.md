# DEV-STATE

[English](#english) · [日本語](#日本語)

## English

DEV-STATE gives an AI agent a place to record the state of a development task. After an interruption, the agent can recover the current stage, what remains unresolved, what to do next, and which files or test results support that record.

Each chat or session owns its own state. Projects can share the tool itself. For decisions, preferences, and findings that should carry across chats, use project-shared auxiliary memory. [Codex](https://github.com/OTONOTAMA/Codex-Auxiliary-Memory) · [Bionic](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory)

### Download and set up

Download **DEV_STATE-v1.2.0.zip** and **SHA256SUMS.txt** from the [v1.2.0 release](https://github.com/OTONOTAMA/DEV-STATE/releases/tag/v1.2.0). Compare the ZIP's SHA-256 with the published checksum, then extract it to a new directory. The release ZIP is the package for installation.

From the extracted package root, verify the manifest and run the isolated tests:

```text
python -B -X utf8 tools/release.py --verify
```

Use a working Python interpreter. This release was validated on Windows with Python 3.14 and requires no pip packages.

> Read the package README and INTEGRATION.md. Verify the ZIP and the extracted package, then set up DEV-STATE for this chat. Preserve existing hooks and checkpoints. Use the current chat's identity, and confirm that the new state can be read. If you configure a hook, report isolated tests and live event delivery separately.

### Use it during development

- **Start a task** with `init`. Record the stage, work items, and next action in state owned by the current chat.
- **Record a milestone** with `update`. Summarize what changed and what remains. Use `observe` to capture file hashes, or `verify` to run an explicitly authorized command and retain its result.
- **Pick up where you left off** with `resume`. It gives a read-only preview. Use `detail` to read more from the same generation and `status` when you need to reconcile recorded evidence with current files.
- **Treat progress and evidence separately.** The agent's account of progress is a claim. A recorded test result tells you what that particular test established. Execution authorization comes from the current instruction.

### Codex and Bionic

- **Codex** installs shared code at the project working root. Chat state lives under `DEV_STATE/codex-sessions/<session_id>/`. The optional read-only SessionStart hook supplies a preview at startup or resume and a reminder after compaction. Verify actual delivery in the target client. [Codex adapter setup](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/DEV_STATE/codex-adapter-g7/SETUP.md)
- **Bionic** uses the common core with each chat's own scratchpad. The published examples show how to call it from an existing resume flow. The core also works from the command line. [Bionic integration examples](https://github.com/OTONOTAMA/DEV-STATE/tree/1b93f39a0dc7a49212db9ce80e8906db76ce9f39/examples/bionic)

### Operating policy example

Put these rules in the project instructions Codex reads, such as `AGENTS.md`. In Bionic, keep them in the operating document referenced by the existing start and handoff procedures.

```markdown
- Split work into units small enough to resume after an interruption. Save each confirmed result before starting the next unit. Save a changed next action when pausing work.
- Record confirmed progress, results, evidence references, open items, and the next action. Keep the agent's progress assessment distinct from a tool's test result.
- After compaction in Codex, check this chat's own DEV-STATE before resuming. Use the hook preview as a starting point. Read status when the preview is absent or you rely on a verified result.
- After a handoff in Bionic, check DEV-STATE in the current chat's scratchpad. If the handoff and state differ, check the relevant files and evidence before deciding where to resume.
- Update only when the task state has materially changed. On a conflicting write, read the latest state and reconsider the update. Get execution authorization from the current instruction.
```

### Example: resume a CSV export task

1. **Save at the end of a work item.** The agent finishes the CSV export implementation and runs its unit tests. It records the implementation as complete, points to the unit test result, and leaves “open an exported sample in Excel” as the next action. The Excel check is still pending.
2. **After compaction in Codex.** Read this chat's hook preview if available. If it is missing, or if the next action depends on a verified result, run `status --compact` for this chat. Open the recorded test result or use `detail` if more context is needed. Continue with the pending check once the record and current files agree.
3. **After a handoff in Bionic.** Find the DEV-STATE in this chat's scratchpad and check it with `status`. Use the handoff to locate the relevant files. If it disagrees with the recorded state, check the specification or evidence for that item before continuing. A new chat keeps its own state.

Checking the state on return is a read. Save again when the next work item has a result or when the plan materially changes.

### What changed in v1.2.0

Common core v0.2 adds `resume` and generation-pinned `detail` retrieval. The fixed 64 KiB state limit and 4 KiB CLI output limit have been removed. The Codex hook still has a bounded preview. Ordinary writes require both the last observed generation and state SHA-256 to detect concurrent or stale updates.

A state file is bound to its owner and storage root. Keep real chat state and receipts outside publication, and read the integration guide before moving a state to a different chat or root.

[Integration guide](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/INTEGRATION.md) · [Validation scope](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/docs/VALIDATION.md) · [Removal](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/docs/UNINSTALL.md) · [Changelog](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/CHANGELOG.md) · [MIT license](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/LICENSE)

## 日本語

DEV-STATEは、AIが開発を中断しても、続きから作業できるようにするツールです。いまの工程、残っている課題、次にやること、その裏付けとなるファイルやテスト結果を記録します。

記録は**チャット単位**です。ツール本体はプロジェクト内で共用できます。複数のチャットで使い回す方針・好み・調査結果は、プロジェクト共有の補助記憶に残します。 [Codex版](https://github.com/OTONOTAMA/Codex-Auxiliary-Memory) · [Bionic版](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory)

### ダウンロードと導入

[v1.2.0のリリース](https://github.com/OTONOTAMA/DEV-STATE/releases/tag/v1.2.0)から **DEV_STATE-v1.2.0.zip** と **SHA256SUMS.txt** を取得します。ZIPのSHA-256を照合し、新しいフォルダーに展開します。導入に使うのはリリース添付のZIPです。

展開したフォルダーで、配布ファイルの整合性確認と隔離テストを実行します。

```text
python -B -X utf8 tools/release.py --verify
```

公開版はWindowsとPython 3.14で検証しています。pipで追加のライブラリを入れる必要はありません。

> ZIPと展開したファイルを検証し、README.mdとINTEGRATION.mdを読んで、このチャット用にDEV-STATEを導入して。既存のフックとチェックポイントは維持し、このチャット専用の状態が読み取れることを確認して。フックを導入した場合は、隔離テストと実際のチャットでの動作を分けて報告して。

### 普段の使い方

- **作業を始める**（`init`）。このチャットの工程、作業項目、次にやることを登録します。
- **区切りで進捗を残す**（`update`）。何が済み、何が残っているかを更新します。ファイルのハッシュは`observe`、許可されたテストの実行結果は`verify`で記録できます。
- **中断した作業を再開する**（`resume`）。まず読み取り専用の概要を確認します。詳細が必要なら同じ世代を`detail`で読み、現物と証拠の照合には`status`を使います。
- **進捗と証拠を読み分ける**。AIによる完了申告と、個々のテストで確認できた結果を区別します。作業の実行許可は、その時点の指示で確認します。

### CodexとBionicで使う

- **Codex**では、プロジェクトの作業ルートに共通コードを置き、状態は`DEV_STATE/codex-sessions/<session_id>/`に分けます。任意の読み取り専用フックは、起動・再開時に概要を渡し、圧縮後は再確認を促します。実際に通知が届くことは導入先で確認します。 [Codexアダプターの設定](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/DEV_STATE/codex-adapter-g7/SETUP.md)
- **Bionic**では、共通コアを使い、状態はチャット固有の作業領域（scratchpad）に置きます。既存の再開手順へ組み込むための参考例があります。コマンドラインからの利用も可能です。 [Bionic連携の参考例](https://github.com/OTONOTAMA/DEV-STATE/tree/1b93f39a0dc7a49212db9ce80e8906db76ce9f39/examples/bionic)

### 運用ポリシーの設定例

Codexでは、AIが読む `AGENTS.md` などのプロジェクト指示に置きます。Bionicでは、既存の開始・引き継ぎ手順から参照する運用文書に置きます。

```markdown
- 中断しても復元できる大きさに作業を分ける。各作業の結果が確定したら、次へ進む前に保存する。意図して中断するときも、次にやることが変わっていれば記録する。
- 確定した進捗、結果、証拠の参照先、未解決事項、次にやることを記録する。AIが判断した進捗と、ツールで確認したテスト結果を分ける。
- Codexではコンテキスト圧縮直後に、このチャットのDEV-STATEを再確認してから作業を再開する。フックの概要を手掛かりにし、概要がないときや検証済みの結果に依拠するときはstatusで確認する。
- Bionicでは引き継ぎ直後に、このチャットの作業領域にあるDEV-STATEを確認する。引き継ぎメモと食い違ったら、関連するファイルと証拠を確かめて再開位置を判断する。
- 状態に実質的な変化がある場合だけ更新する。書き込みが競合したら最新版を読み、更新内容を判断し直す。作業の実行許可は現在の指示で確認する。
```

### 運用例　CSV出力の開発を途中から再開する

1. **作業が一区切りついたら保存する。** CSV出力の実装と単体テストが済んだら、実装の完了、テスト結果の参照先、次にやる「出力したサンプルをExcelで開いて確認する」を記録します。Excelでの確認は未実施のまま残します。
2. **Codexでコンテキスト圧縮が入ったら。** フックの概要が見えていれば最初の手掛かりにします。概要が見えないときや、検証済みの結果を前提に進めるときは、このチャットの `status --compact` を確認します。必要に応じて `detail` やテスト結果を読み、現物と合っていれば残りの確認へ進みます。
3. **Bionicで引き継ぎから戻ったら。** このチャットの作業領域にあるDEV-STATEを `status` で確認します。引き継ぎメモは資料を探す手掛かりに使い、記録と食い違う箇所は該当する仕様や証拠を確かめます。新しいチャットには、そのチャット専用の状態を使います。

再開時の確認は読み取りです。次の作業結果が確定したり、予定に実質的な変更があったりした時点で更新します。

### v1.2.0で変わったこと

共通コアv0.2で、再開用の`resume`と、同じ世代の詳細を取得する`detail`を追加しました。状態ファイルの固定64 KiB上限とCLI出力の固定4 KiB上限を撤廃しました。Codexフックの概要表示には引き続き上限があります。通常の更新は、取得済みの世代と状態のSHA-256を照合してから書き込みます。

状態は、保存先とそれを所有するチャットにひも付きます。実際の進捗やテスト証拠は公開物に含めず、別チャットや別の保存先へ移す場合は連携ガイドを確認してください。

[連携ガイド](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/INTEGRATION.md) · [検証範囲](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/docs/VALIDATION.md) · [撤去手順](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/docs/UNINSTALL.md) · [変更履歴](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/CHANGELOG.md) · [MITライセンス](https://github.com/OTONOTAMA/DEV-STATE/blob/v1.2.0/LICENSE)
