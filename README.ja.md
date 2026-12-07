# honjin

[English](README.md) | 日本語

## 概要

`honjin` は、依頼を複数のコーディングエージェントで進めるためのエージェントスキルです。本陣（`honjin`）は `pm`、`pmo`、複数の squad（それぞれ lead と worker）で構成します。エージェントは [herdr](https://github.com/herdrdev/herdr) の pane に配置し、メッセージは [`herdr agent prompt`](https://herdr.dev/docs/agent-automation) で届けます。同じ仕組みで、どのプロジェクトでも Claude Code、Antigravity（`agy`）、OpenCode に対応します。

あなたが話す相手は `pm` です。`pm` はミッションごとに、確認方法のある目標を持つ squad を作ります。git リポジトリでは、squad は専用の worktree で作業します。squad の lead が仕様を書き、worker を起動し、レビューと目標の確認をして、コードを変えた場合は pull request を作ります。マージするのはあなたです。

## インストール

[skills CLI](https://github.com/vercel-labs/skills) でグローバルにインストールします。

```bash
npx skills add sakamoto66/honjin-skill -g
```

スクリプトが動くことを確認します。

```bash
python3 "<skill-folder>/scripts/hj.py" --help
```

`<skill-folder>` は、インストールされた `honjin` フォルダー（`SKILL.md` があるフォルダー）です。

削除するときは次のとおりです。

```bash
npx skills remove honjin -g
```

スキルを削除しても、実行中に加えた変更は元に戻りません。`trustedWorkspaces` への追記、worktree とブランチ（`~/.honjin-wt/`）、`.honjin/`、`.git/info/exclude` の行は残ります。[権限と安全上の注意](#権限と安全上の注意)を参照してください。

## 必要なもの

| 必要なもの | 補足 |
|---|---|
| Linux または macOS | |
| [herdr](https://github.com/herdrdev/herdr) | エージェントは herdr の pane の中で動かします（`HERDR_ENV=1`）。エージェント間のメッセージは `herdr agent prompt` で届けます |
| [Claude Code](https://code.claude.com/docs/en/overview)、[Antigravity CLI](https://antigravity.google/product/antigravity-cli) または [OpenCode](https://opencode.ai/) | エージェントを動かす CLI（`claude`、`agy` または `opencode`） |
| [Python](https://www.python.org/downloads/) 3.9 以降 | 標準ライブラリのみ使用 |
| [git](https://git-scm.com/downloads) 2.31 以降 | `hj.py init` はバージョンを確認しません |
| [GitHub CLI `gh`](https://cli.github.com/)（任意） | pull request と GitHub issue |
| `flock`（[util-linux](https://github.com/util-linux/util-linux)、任意） | 複数 squad の重い処理を直列化 |

`pm` が herdr の中で実行する `hj.py init` は、herdr、git、Python を確認し、足りないものをまとめて表示します。`gh` と `flock` がない場合は警告します。

Linux（WSL2）上の herdr 0.9.5 で使ってきました。macOS では確認していません。

## 使い方

1. プロジェクトで herdr の pane を開き、`claude`、`agy` または `opencode` を起動します。
2. pm として動くように頼みます。例: `honjin で pm として動いて`（Claude Code では `/honjin pm` も使えます）。
3. `pm` が `hj.py init` を実行し、自分の pane を pm にして、`pmo` とダッシュボードを配置します。
4. やりたいことを `pm` に伝えます。何かを変える作業や長くかかる作業では、`pm` が squad を作り、squad には専用の herdr workspace が用意されます。
5. 仕様の質問が待っていると `pm` が知らせたら、lead の pane で答えます。権限の確認画面には、表示された pane で自分で答えます。
6. 結果と pull request を確認し、自分でマージします。

エージェントは、起動元と同じ CLI で起動します。`init`、`pmo`、`squad-create`、`worker` の `--type claude-code|antigravity|opencode` で別の CLI を選べます（`herdr agent` が一覧に出す他の kind も指定できますが、このスキルでは未確認です）。herdr が起動できない CLI の場合、`hj.py` は何も起動せず、その旨を伝えます。

返信、報告、仕様書はあなたの言語で書かれます。

エージェント同士は `hj.py send <role> --body -`（または `--body-file`）でやり取りします。role を herdr の pane ラベルに解決し、本文を `herdr agent prompt` で届けます。メッセージがそのままプロンプトになるため、受信箱、バックグラウンドサービス、CLI ごとの通知設定はありません。

記録はメインのチェックアウトの `.honjin/` に保存され、git リポジトリではこのフォルダが `.git/info/exclude` に追加されます。worktree は `~/.honjin-wt/` の下に作られます（`HJ_WT_HOME` で変更できます）。squad を閉じても worktree とブランチは残ります。

すべてのコマンドは次で確認できます。

```bash
python3 "<skill-folder>/scripts/hj.py" -h
```

## 役割

| 名前 | 人数 | 役割 |
|---|---|---|
| `pm` | 1 | あなたの窓口。squad の作成、継続、終了と、ミッションの目標設定 |
| `pmo` | 1 | `pm` の支援、記録、squad 間の衝突の検出。指示は出しません |
| `<squad>-lead` | squad ごとに1 | 仕様と受け入れの責任者。worker の管理、レビュー、目標の確認、報告。実装はしません |
| `<squad>-wk-<role>` | 0 以上 | 割り当てられた作業 |

手順は [`SKILL.md`](skills/honjin/SKILL.md) と [`references/`](skills/honjin/references/) にあります。

## Report UI

報告などの文書をブラウザで読むための、読み取り専用の Web サーバーです。`pm` が配置するダッシュボードが一緒に起動して URL を表示します。ダッシュボードの pane で `o` を押すと開きます。ダッシュボードを使わない場合は、プロジェクトで次を実行します（herdr は不要。Ctrl+C で停止）。

```bash
python3 "<skill-folder>/scripts/hj.py" ui [--port N]
```

- `127.0.0.1` だけで待ち受けます。ポートはプロジェクトごとに固定です（8700-9699。使用中なら後続のポート）。
- `.honjin/` と、`pm` が `hj.py artifact add` で登録したファイルやフォルダを表示します。`.` で始まる名前は配信しません。
- Markdown は、jsDelivr からバージョンとハッシュを固定して読み込む marked と mermaid で、ブラウザ側で整形します。オフラインではソースを表示します。

## 権限と安全上の注意

使う前に読んでください。このスキルは、あなたのアカウントであなたの端末を操作するコーディングエージェントを複数起動します。各エージェントは、使っている CLI の利用枠や課金を消費します。

**エージェントができること**

- エージェントは、あなたの CLI の権限設定のまま起動します。このスキルは権限の確認を省略するフラグを追加しません。`hj.py` が渡す引数で、herdr の pane 内で `herdr agent start` により起動します。
- スキルの指示では、squad のブランチ（`hj/<squad>/...`）への commit と push、そのブランチからの pull request の作成と更新を、毎回の確認なしで行えます。
- スキルの指示は、pull request のマージ、既定ブランチへの直接 push、force push、チェックの回避を禁止しています。有料 API の呼び出し、その作業で作っていないものの削除、外部サービスの変更や外部への送信（上の push と pull request を除く）、範囲やユーザーに見える動作の変更、権限の確認画面への回答には、あなたの許可が必要としています。
- **これらはエージェントへの指示であり、技術的な強制ではありません。** 起きてはならないことは、CLI の権限設定やリポジトリのブランチ保護で防いでください。

**スクリプトが端末に加える変更**

- `hj.py` は、herdr の pane と workspace を作成、改名、終了し、`herdr agent start` でエージェントを起動し、`herdr agent prompt` でメッセージを送ります。バックグラウンドサービスをインストールしたり、プロジェクトに agent の hook を書き込んだりはしません。
- Antigravity のエージェントでは、プロジェクトが Antigravity CLI の設定の `trustedWorkspaces` にすでに含まれる場合、`hj.py` は squad の worktree もそのリストに追加します。
- `hj.py` は、git の worktree とブランチを作り、`.git/info/exclude` を編集します。
- `hj.py issue github` は、`--yes` がなければプレビューだけです。`--yes` を付けると GitHub issue を作成し、ローカル issue を自動でクローズします。

**Report UI**

- **認証はありません。** あなたの端末の `127.0.0.1` に接続できるユーザーやプログラムは、配信内容を読めます。
- HTML ファイルを登録すると、そのフォルダ以下も配信されます（未コミットのファイルを含む）。秘密情報や個人情報がある場所は登録しないでください。
- `.honjin/` 内のもの（エージェントが書いたものを含む）も含め、HTML ファイルはサンドボックスで表示しますが、その中のスクリプトは実行され、外部と通信できます。ブラウザで実行してよいファイルだけを開いてください。

## ライセンス

[MIT](LICENSE)
