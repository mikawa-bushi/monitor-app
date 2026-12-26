# precommit-bundle — push 前セキュリティ/品質チェックの配布版

monitor-app で使っている **push 前のローカルゲート**を、他の Python/poetry
リポジトリへ「コピーして導入」するための自己完結バンドルです。

## 中身

| ファイル | 役割 |
|---|---|
| `pre-commit-config.yaml` | gitleaks / detect-private-key / large-files / merge-conflict / ruff-check / ruff-format / 自作2フック |
| `scripts/check_commit_identity.py` | author/committer メールの許可リスト検査（pre-push） |
| `scripts/check_ai_traces.py` | AI エージェントツールの痕跡検出（commit + pre-push、`--all` 監査） |
| `install.sh` | 上記を対象リポジトリへ配置し pre-commit を有効化 |
| `INSTALL_PROMPT.md` | 導入を AI エージェントに任せるための貼り付け用プロンプト |

## 導入

### A. AI エージェントに任せる
`INSTALL_PROMPT.md` のプロンプトをコピーし、`{{BUNDLE_PATH}}` を置換して、対象リポジトリで
起動した Claude Code 等に貼り付けると、導入・バージョン整合・許可リスト調整・検証までを
行います（commit/push は許可を得てから実施するよう指示済み）。

### B. 手動（`install.sh`）

```sh
# 対象リポジトリのルートで（このバンドルを置いた場所から実行）
/path/to/precommit-bundle/install.sh
# もしくは対象パスを引数で
/path/to/precommit-bundle/install.sh /path/to/other-repo
```

`install.sh` は次を行います:
1. `scripts/check_*.py` を対象の `scripts/` へコピー
2. `.pre-commit-config.yaml` を配置（既存なら `*.bundle` として保存し手動マージを促す）
3. `.ai-trace-ignore` 雛形を作成（無ければ）
4. 使う `pre-commit` を決める。`PATH` にあればそれを使い、プロジェクトには何も足さない。
   無ければ、poetry と `pyproject.toml` があるときだけ `pre-commit` を poetry の dev 依存へ
   追加して使う。どちらでもなければ止まる（`pre-commit` を自分では入れない。
   `pipx install pre-commit` などで入れてから再実行する）
5. `pre-commit install --install-hooks` でフックを有効化（フックの環境を入れるためネットワークが
   要る）。入るのは対象の `.pre-commit-config.yaml` の `default_install_hook_types` が指定する
   フックで、バンドルの設定なら commit と pre-push の両方
6. `pre-commit autoupdate` で gitleaks と pre-commit-hooks の `rev:` を最新のタグに書き換える
   （ネットワークが要る。既存の `.pre-commit-config.yaml` でも書き換わる。失敗は表示せず無視）
7. `python3 scripts/check_ai_traces.py --all` で現状を監査

既存の `.pre-commit-config.yaml` があった場合、手順 5 は既存の設定でフックを入れます。その設定に
`default_install_hook_types: [pre-commit, pre-push]` が無ければ commit フックだけが入り、
pre-push のフック（`check-commit-identity`・`check-ai-traces-commits`）は動きません。
`.bundle` からフックをマージするときはこのキーも足し、`pre-commit install` をもう一度実行してください。

## 導入先での調整

- **ruff の `rev`** を対象リポジトリの CI バージョンに合わせる（食い違い防止）。
  black で整形しているリポジトリでは、`ruff-format` を black のフックに置き換える
  （整形の結果が少し違うため）。
- **メール許可リスト**: `scripts/check_commit_identity.py` の `ALLOWED_EXACT` か、
  環境変数 `MONITOR_ALLOWED_EMAILS="you@example.com,..."`。
- **検出対象ツール**: `scripts/check_ai_traces.py` の `TOOLS`、`MONITOR_AI_TRACE_EXTRA`、
  除外は `.ai-trace-ignore`。

## 限界

- ローカルフックは `git commit/push --no-verify` で回避可能・クローンごとに
  `pre-commit install` が必要。確実な担保には同じ gitleaks を CI 必須チェックに
  入れる「CI バックストップ」を併用してください。
- 秘密スキャナはファイル内容が対象で、コミットの著者メタデータは見ません
  （そこは `check_commit_identity.py` が担当）。
