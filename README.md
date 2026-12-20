# guarded-ai-dev-harness（ガード付き自律AI開発ハーネス）

[English README](README.en.md) | [アーキテクチャ・継承仕様](docs/architecture.md) | [外部OSS連携ガイド](integrations/README.md) | [セキュリティ方針](SECURITY.md)

特定のゲームエンジン、プログラミング言語、フレームワーク、製品、企業に依存しない汎用的な AI 自律開発ハーネスです。経験の浅いエンジニアでも AI を使って自律的に開発を進めながら、既存仕様の無断変更、実装漏れ、回帰バグ、テストの無断緩和、検収不足をプログラムで防ぎます。

> 設計原則: 判断と実装方法は AI、強制と証拠はプログラム、仕様と合格基準の承認は人間が担当します。

---

**利用には事前の書面許可が必要です。** [利用条件](LICENSE)と[導入審査資料](integrations/README.md)を確認してください。

## 最短導入手順（Quick Start）

```bash
# 1. パッケージをインストールする（Python 3.11 以上。full で MkDocs Material と Pillow を含む）
pip install -e ".[full]"

# 2. 既存プロジェクトの技術スタックを非破壊で検出する
guarded-harness detect --path /path/to/your-project

# 3. 導入予定と競合をドライランで確認する（ファイルは書き込まない）
guarded-harness init --path /path/to/your-project --dry-run

# 4. 既存プロジェクトへ導入する（競合ファイルは自動バックアップ、再実行しても重複しない）
guarded-harness init --path /path/to/your-project

# 5. 機械的品質ゲートを実行する
guarded-harness validate --strict --path /path/to/your-project
```

導入後は利用中の AI ツール（Antigravity / Codex / Cursor）に通常の自然言語で開発を依頼します。AI は `AGENTS.md` と `guarded-harness route` に従って必要最小限のルール・スキルだけを読み込み、仕様・テスト・正式画像を変更する必要がある場合は調査後に一括承認を求めます。承認取得後は承認範囲内で実装・テスト・レビュー・検収・仕様更新まで自律的に進めます。

---

## 解決する問題と通常のバイブコーディングとの違い

| 観点 | 通常のバイブコーディング | guarded-ai-dev-harness |
|---|---|---|
| 仕様とテストの保護 | 実装都合で仕様書やテスト期待値が無断変更・緩和されやすい | 保護対象の変更には人間の事前一括承認と SHA-256 固定を必須とし、`approval check` で未承認変更・skip 追加・期待値緩和を検出します |
| 完了判定の信頼性 | AI の完了報告だけで合格扱いになりやすい | テスト未実行、対象 0 件、結果ファイル欠損、古い結果の再利用、仕様リンク切れがあると `validate --strict` が非ゼロで終了します |
| コンテキスト消費 | 巨大なプロンプトをやり取りのたびに全量読み込みやすい | 最小限の `AGENTS.md` と `route` により、今回の依頼に必要なルール・スキル・テンプレートだけを段階的に読み込みます |
| 開発速度と承認のバランス | 無秩序か、毎回細かい確認で止まり続けるかの二択になりやすい | 開発開始時に調査結果を一括承認し、承認範囲内は自律実行します。範囲外が判明した場合だけ追加承認を求めます |
| 非エンジニアの確認しやすさ | コード差分しか残らない | Mermaid フローチャート・判断表付き仕様書、4 部構成の `review-diff`、MkDocs Material 仕様ポータルを自動生成します |

---

## 主な機能

- 技術非依存の Core: Unity、Laravel、React、Go などの個別技術へ直接依存しません。技術固有のコマンドやパスは `harness.yaml` とアダプターへ分離しています。
- 5 ルート開発ルーター（`route`）: 自然言語の依頼から `FAST` / `STANDARD` / `STRICT` / `RECOVERY` / `REFACTOR` を自動選択します。どのルートでも事前承認と危険操作禁止は省略しません。
- 仕様・テスト・スクリーンショットの一括承認と機械的ガード（`approval`）
  - 正式仕様、画面仕様、チェック仕様、DB/API 契約、テストコード、テストデータ、正式画像、品質ゲート、ガード設定を保護します。
  - 一括承認、部分承認（`--partial-path`）、追加承認（`approve-add`）に対応し、AI・サブエージェント識別子の自己承認、承認後の改ざん、基準ブランチからの `harness.yaml` 無効化や保護パス縮小を拒否します。
  - 承認内容の整合性ハッシュ検証（`unverified_local_claim`）と、OpenSSH 署名（`GUARDED_HARNESS_TRUST_DIR`）または信頼された CI 上の人間 PR 承認（`--ci --pr-approved-by`）による真正性証明を区別します。
  - 同一仕様ファイル内の `CHK-XXX`/`SPEC-XXX`/`preserved_specs` 単位の変更範囲と、同一テストファイル内のテスト関数変更・削除（Python/JS/TS/Go/C#）を検出し、Python、JS/TS、Go、C#、Java、PHP、Rust のテスト無効化（`skip`/`Ignore`）、弱いアサーション（`assert True` 等）、コメントアウト、同件数での厳格アサーション緩和、アサーション数の減少、品質ゲート設定の緩和（`true -> false`）を検出します。
- 内蔵の工程管理と仕様復元
  - `RECON` / `PLAN` / `APPROVAL` / `BUILD` / `VALIDATE` / `RECOVER` / `SHIP` / `RESUME` の 8 工程ゲート、独立レビュー（自己承認・`SKIPPED` 禁止、テスト意味確認および仕様同期判定の記録）、同一問題および全体の修復上限、SHA-256 整合性マニフェスト（空マニフェスト不合格）を実装しています。
  - 多言語コードグラフ生成（`code-graph`）、次期 `SPEC-XXX` 採番、旧新システムの独立比較差分分類に対応します。
- DB/API 契約検証・仕様同期検査・画像差分比較
  - OpenAPI / JSON Schema と SQLite テーブルの項目マッピング検証、破壊的 SQL マイグレーション検出、および DB `INSERT` の契約定義カラム欠落・未定義 `CHK-XXX`/API・画面仕様矛盾を検出する `SpecSyncGuard` を実行します。DB・API を持たないプロジェクトでは自動的に `NOT_APPLICABLE` となります。
  - `project.has_ui: true` のプロジェクトでは `commands.screenshot_capture` の実行、正式画像と撮影候補画像の RGBA ピクセル比較、UI ソース指紋による鮮度検査、検収後の正式画像昇格（`visual verify` / `visual promote`）を行います。未実行のまま `PASS` にはしません。`project.has_ui: false` のプロジェクトでは自動的に `NOT_APPLICABLE` となります。
- 安全な導入・更新・撤去と導入先 CI 配置: ドライラン、既存設定バックアップ、冪等な再導入、導入先プロジェクト向け品質ゲート CI（`.github/workflows/guarded-harness-gate.yml`）の配置、固有設定・個人モデル設定・正式仕様・テストを保護した更新と失敗時ロールバック、ハーネス追加ファイルのみの安全撤去を備えています。

---

## 対応 AI ツールと検証済みの範囲

### 対応 AI ツール一覧（事実ベース）

| AI ツール | 指示書 | スキル同期 | サブエージェント | フック・ローカル権限制御 | モデル指定 |
|---|---|---|---|---|---|
| Google Antigravity | `AGENTS.md` / `.agents/rules/`（標準対応） | `.agents/skills/`（標準対応） | 対応（`invoke_subagent`） | 部分対応（プラグイン/ワークスペース設定依存） | 階層指定（`pro`/`inherit`/`flash`/`flash_lite`）または標準 |
| OpenAI Codex | `AGENTS.md`（標準対応） | `.agents/skills/`（標準対応） | バージョン依存（未対応時は別セッションレビューで補完） | リポジトリファイル単体では保証不可（Git フック + CI 併用） | 標準モデル（`.harness/models.local.yaml` で上書き可） |
| Cursor | `.cursor/rules/00-guarded-harness.mdc` と `10-*.mdc`（`sync` で自動生成） | `.cursor/skills/`（`sync` で自動同期） | IDE バージョン依存（未対応時は別チャットレビューで補完） | ルールファイル単体では強制不可（Git フック + CI 併用） | IDE 側で管理 |

### 実際に動作確認した技術・OS

- 実測確認済み OS: Windows 11（PowerShell 5.1 / Python 3.12.1 / Node.js v24.11.1 / Git 2.51）。
- ローカル未検証 OS: macOS、Linux、WSL（POSIX 用ラッパー `installers/harness.sh` と `ubuntu-latest` 用 CI `.github/workflows/ci.yml` を同梱していますが、本作業環境では Windows のみ実実行しています）。
- 動作確認済みサンプル
  1. `examples/cli-calculator-py/`: UI・DB なしの Python CLI / ライブラリ（pytest + JUnit XML + MkDocs ポータル）。
  2. `examples/task-api-web-node/`: UI・REST API・SQLite を持つ Node.js Web アプリ（OpenAPI と SQLite の契約検証 + PNG 画像比較 + 画面仕様からのチェック ID 自動集約 + MkDocs ポータル）。
- オプション技術アダプター: `src/harness/adapters/unity/` にゲーム固有情報を除去した Unity 用オプションアダプターを分離収録しています（本リポジトリ内では実 Unity Editor 起動テストは未実施です）。

---

## 機能実装・強制力ステータス（事実ベース）

| 機能・保護対象 | 区分 | 根拠・境界の説明 |
|---|---|---|
| 未承認変更、仕様・テストのファイル単位および `CHK-XXX`/テスト関数単位の範囲外変更、テスト skip・アサーション削減・意味緩和、`harness.yaml` ガード無効化・保護パス縮小の検出 | **実装済み（機械強制）** | `approval check` および `validate --strict` が基準コミット/ブランチとの実差分から検査します。 |
| 承認内容ハッシュ整合性と人間承認の真正性の区別 | **部分対応（信頼境界あり）** | ローカルの SHA-256 ハッシュは内容整合性（`unverified_local_claim`）のみを検証します。本人性の証明には `GUARDED_HARNESS_TRUST_DIR` による OpenSSH 署名検証、または信頼された CI 上の人間 PR 承認（`--ci --require-authentic-approval --pr-approved-by`）が必要です。 |
| スクリーンショット撮影・RGBA 差分比較・UI ソース指紋紐付け・昇格管理 | **実装済み（機械強制）** | `has_ui: true` で画像比較が未実行・古い結果・更新漏れの場合は `NOT_RUN` または `FAIL` になり、`PASS` にはなりません。 |
| DB `INSERT` カラム保存漏れ・未定義 `CHK-XXX`/API・画面要素/制約矛盾の検出 | **実装済み（機械強制）** | `SpecSyncGuard` と `DataContractGuard` が `docs/contracts/data-mapping.yaml`、OpenAPI、`docs/screens/scr-*.md` と実装を照合します。 |
| 条件分岐・業務ロジック全般と自然言語仕様書との意味的な同期確認、テスト期待値の妥当性レビュー | **AIへの指示依存（ガード補助あり）** | `SpecSyncGuard` が要レビュー候補を抽出し、`phase-gate` が独立レビュアーの判定フィールド（`spec_sync_decision`、`test_semantics_reviewed`）を必須化しますが、意味的な正しさの判断自体は独立 AI レビュアーおよび人間 PR レビューに依存します。 |
| 同一 OS ユーザー権限下のローカル AI による `--no-verify` 回避や任意人名での `approval approve` 実行の防止 | **部分対応（OS 境界）** | ローカルリポジトリ内ファイルだけでは防げません。導入先 CI（`.github/workflows/guarded-harness-gate.yml`）+ 保護ブランチ + CODEOWNERS + 人間による PR 承認（またはエージェント書き込み不可の OpenSSH 署名鍵）で強制します。 |
| macOS / Linux / WSL / 実 Unity Editor 上での動作 | **未検証** | 本リポジトリで実実行を確認した環境は Windows 11（Python 3.12 / Node.js 24 / Git）のみです。POSIX 用スクリプトと Linux 用 CI 定義を同梱していますが、ローカルでの実実行は未実施です。 |

---

## アーキテクチャ図

```mermaid
flowchart LR
    Request["自然言語の開発依頼"] --> Router["5ルート開発ルーター\n(FAST/STANDARD/STRICT/RECOVERY/REFACTOR)"]
    Router --> Plan["読み取り専用調査・計画作成"]
    Plan --> Approval["人間による一括承認\n(approval.json + SHA-256固定)"]
    Approval --> Build["承認範囲内での自律TDD・実装"]
    Build --> Gate["機械的品質ゲート\n(validate --strict)"]
    Gate --> Review["独立レビュー・AI検収"]
    Review --> Docs["仕様書・関連資料・ポータル・review-diff自動更新"]
```

詳細なモジュール依存境界と独自技術アダプターの作成方法は [docs/architecture.md](docs/architecture.md) を参照してください。

---

## 開発シーン別の利用方法

### 既存プロジェクトへの導入
```bash
guarded-harness detect --path .
guarded-harness init --path . --dry-run
guarded-harness init --path .
guarded-harness doctor --path .
```
既存プロジェクトに `AGENTS.md` がある場合はバックアップを作成したうえで、元の記述を保ったままハーネスブロックだけを追記します。

### 通常の機能追加・バグ修正
AI エージェントに通常の日本語で依頼します（例: 「割引率の上限チェックを追加し、境界値テストも整えてください」）。AI は `guarded-harness route` で `STANDARD` または `STRICT` を選び、調査後に一括承認要求を提示します。人間が承認して `guarded-harness approval approve` で範囲を固定すると、TDD から検収・仕様ポータル更新まで自律的に進行します。

### 仕様復元（`RECOVERY`）
```bash
guarded-harness code-graph --next-id
guarded-harness route --prompt "既存システムの仕様復元と旧新システムの移植漏れ調査を行う"
```
現行コードから確認した事実（`observed_from_code`）と承認済み正式仕様（`approved`）を分け、未確認事項は `UNKNOWN` として記録します。

### リファクタリング（`REFACTOR`）
```bash
guarded-harness route --prompt "既存仕様を維持したまま内部構造をリファクタリングする"
```
品質ベースライン計測 → Characterization Test の一括承認と動作固定 → 段階的な構造改善 → 前後比較と独立レビューの順に進めます。バグ修正と構造改善は同じ変更に混ぜません。

### 仕様ポータルの生成と閲覧
```bash
guarded-harness docs-build --strict
guarded-harness docs-serve --dev-addr 127.0.0.1:8000
```
`artifacts/portal-src/` や `site/` は生成物なので直接編集しません。

### モデル設定（個人設定の分離）
共通既定値（`profiles/models.default.yaml`）には未確認のモデル ID や API キーを入れず、すべてツール標準（`tool_default`）でそのまま動く設定にしています。個人ごとにモデルを割り当てる場合は `profiles/models.local.example.yaml` を `.harness/models.local.yaml`（`.gitignore` 対象）にコピーして上書きします。

### プロジェクトプロファイル（`harness.yaml`）
`schemas/project-profile.schema.json` で検証される YAML ファイルです。使用言語、テストコマンド、結果形式（`junit_xml` / `nunit_xml` / `json` / `exit_code`）、UI/DB/API の有無、保護対象パスを設定します。

仕様関連ファイルの既定の配置先はすべて `docs/` 配下です（機能・チェック仕様は `docs/specs/`、変更提案・承認記録は `docs/changes/`、画面仕様と正式画像は `docs/screens/`、API・データ契約は `docs/contracts/`、ポータル概要は `docs/overview/`）。OpenSpec CLI を併用する場合や既存の構成を維持したい場合は、`harness.yaml` の `paths.*` で `openspec/specs` や `openspec/changes` などを明示します。

### 外部 OSS との責務分担
同梱の16スキルだけで開発手順を実行できます。工程管理、仕様復元、整合性検証は本体に実装しています。OpenSpec CLI は任意です。ポータルは既定で図のソースを表示し、`external_oss.mermaid_cdn` を有効にした場合のみ CDN から描画用スクリプトを読み込みます。[依存ライブラリ・移行手順・審査資料](integrations/README.md)も参照してください。

### 更新と撤去
```bash
# 更新（harness.yaml、models.local.yaml、正式仕様、テストは保護されます）
guarded-harness update --dry-run
guarded-harness update --approve-guard-update

# 撤去（ハーネスが追加したファイルのみ削除し、プロジェクト本体・正式仕様・テストは削除しません）
guarded-harness uninstall --dry-run
guarded-harness uninstall
```

---

## 実装済み CLI コマンド一覧

| コマンド | 役割 |
|---|---|
| `detect` | プロジェクトの技術スタック自動検出とプロファイル候補提示 |
| `init [--dry-run]` | 既存・新規プロジェクトへの安全な導入（バックアップ・冪等） |
| `doctor` | Python / Git / プロファイル / 任意依存（OpenSpec, MkDocs, Pillow）の診断 |
| `setup` | 設定スキーマ検証、AI ツール同期、SHA-256 マニフェストとコードグラフ生成 |
| `sync [--check]` | `.agents/skills/` から Cursor 設定・スキル索引への同期とドリフト検証 |
| `update [--dry-run] [--approve-guard-update]` | ハーネスの安全更新（失敗時ロールバック付き） |
| `uninstall [--dry-run]` | ハーネス追加ファイルの安全撤去と元 `AGENTS.md` の保護 |
| `route --prompt "..."` | 5 ルート判定と段階的読み込みファイル選択 |
| `status [--change-id ...]` | 開発状態・承認ガード・モデル割り当て・再開状態の確認 |
| `approval attribution\|snapshot\|approve\|approve-add\|check` | 変更者取得、提案スナップショット、一括/部分/追加承認、保護差分検査（`guard` 別名、`--base`/`--head`/`--ci`/`--require-authentic-approval`/`--pr-approved-by` 対応） |
| `visual verify\|promote` | スクリーンショット撮影・RGBA 差分比較・UI ソース指紋検証および検収済み正式画像の昇格 |
| `validate --strict` | `SpecSyncGuard`・`ScreenshotGuard` を含む全品質ゲートの一括実行（`--base`/`--head`/`--ci` 対応、違反時は非ゼロ終了） |
| `test` | `harness.yaml` のテストコマンド実行と結果厳格検証 |
| `spec-check` | 仕様書 frontmatter・`path:line` 根拠・ID 一意性・表/Mermaid/OpenAPI/リンク検証 |
| `trace [--strict]` | 多言語テスト品質監査と `SPEC-XXX`/`CHK-XXX` トレーサビリティ集計 |
| `code-graph [--next-id]` | 多言語コードグラフ生成と次期仕様 ID 採番 |
| `docs-build` / `docs-serve` | MkDocs Material 仕様ポータルの決定生成とローカル閲覧 |
| `report` / `review-diff` | 検収・品質レポートおよび 4 部構成レビュー用差分生成 |
| `resume --change-id ...` | 中断作業の基準コミット・実差分・承認・鮮度の再検証 |
| `phase-gate --phase ... --change-id ...` | 工程ごとの成果物・承認・レビュー検証 |
| `workflow start\|validate\|finish` | ワークフロー開始、検証実行、完了判定 |

> 注記: 仕様執筆、実装、独立コードレビュー、AI 探索的テストといった AI による判断工程は AI エージェントが担当します。CLI 単体では機械的な検証・記録・同期・ビルドのみを実行します。

---

## 安全性と強制力の限界

- 本ハーネス自体はソースコード、仕様書、テスト、ログを独自の外部サービスへ送信しません。AI モデル提供元へのデータ送信は利用中の AI ツールの設定・契約に依存します。
- ローカル環境では AI エージェントと開発者が同じ OS ユーザー権限で動作するため、ファイルベースのガードや Git フックだけでは改変や `--no-verify` による回避を完全には防げません。
- 最終的な信頼境界として、**保護ブランチ + 導入先向け必須 CI（`init` で配置する `.github/workflows/guarded-harness-gate.yml`。ハーネス自身の `.github/workflows/ci.yml` とは別） + CODEOWNERS + 人間による PR 承認**（および必要に応じて `GUARDED_HARNESS_TRUST_DIR` を使った OpenSSH 署名検証）を組み合わせて運用してください。
- `approval.json` 内のハッシュ（`proposal_hash` / `scope_hash` / `approval_digest`）は内容と範囲の改変検出用であり、ローカル環境で AI が任意の人名を指定して `approval approve` を実行した場合、真正性区分は `unverified_local_claim` に留まります。`git config --get user.name` も変更担当者の記録用であり、本人認証の暗号的証明ではありません。詳細は [SECURITY.md](SECURITY.md) を参照してください。

---

## トラブルシューティング

- `MISSING_GIT_USER_NAME` エラーが出る: `git config user.name "<担当者名>"` を設定してください。推測や固定値での自動補完は行いません。
- `TestExecutionGuard: NOT_RUN` で品質ゲートが失敗する: `harness.yaml` の `commands.test` を設定してください。テスト未実行や 0 件実行は厳格モードで合格になりません。
- MkDocs や画像比較が使えない: `pip install -e ".[full]"` で任意依存をインストールしてください。
- pre-commit フックを有効にしたい: 対象リポジトリで `git config core.hooksPath .githooks` を実行します。

## ライセンス

本プロジェクトの独自部分は **All Rights Reserved（無断利用禁止）** です。適用法令やホスティングサービスの規約で認められる範囲を除き、利用・改変・再配布には著作権者の事前の書面による許可が必要です。詳細と第三者コンポーネントのライセンスは [LICENSE](LICENSE) と [NOTICE](NOTICE) を参照してください。
