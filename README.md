# flix-pr-review

github actions for flix projects

Flix プロジェクトの PR に「定型レビュー」コメントを付ける GitHub Action です。
PR で **追加された** `.flix` の差分を見て、次を報告します。

1. effect を持つ関数 — 追加行が触れた `def` のうち、シグネチャに effect があるもの
2. 注意が必要な構文の使用数 — `unchecked_cast` / `bug!` / `unreachable!` / `unsafe`

結果は PR コメント（push のたびに同じコメントを更新）とジョブサマリに出力されます。
Flix のパースはせず、`def` キーワードと追加行だけを見るため、見落としより過剰報告を優先します。

## 使い方

```yaml
name: PR Routine Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: pr-review-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
        with:
          fetch-depth: 0   # 必須: base...head の差分を取るため
      - uses: Cj-bc/flix-pr-review@v1.0.0
```

## 入力

| 名前 | 既定値 | 説明 |
|---|---|---|
| `base` | `github.event.pull_request.base.sha` | 差分の基点 |
| `head` | `github.event.pull_request.head.sha` | 差分の終点 |
| `pr-number` | `github.event.pull_request.number` | コメント先の PR |
| `github-token` | `github.token` | コメント投稿用トークン（`pull-requests: write`） |
| `marker` | `<!-- flix-pr-review -->` | 更新対象のコメントを見分ける隠しマーカー |
| `post-comment` | `'true'` | `'false'` でジョブサマリのみに出力 |

出力 `review-file` に生成した markdown のパスが入ります。

fork からの PR では `pull_request` のトークンが読み取り専用なので、コメント投稿はスキップし、
ジョブサマリにのみ出力します。

## 開発

```sh
python3 -m unittest discover -p 'test_*.py'
```

`pr_review.py` / `test_pr_review.py` の履歴は
[Cj-bc/flix-agent](https://github.com/Cj-bc/flix-agent) の `.github/scripts/` から引き継いでいます。
