# project-team

[English](README.md) | 日本語

## 概要

`project-team` は、依頼をコーディングエージェントのチームで進めるためのエージェントスキルです。チームは `pm`、`pmo`、複数のグループ（それぞれ leader と worker）で構成します。エージェントは [herdr](https://github.com/herdrdev/herdr) の pane に配置し、[agmsg](https://github.com/fujibee/agmsg) でやり取りします。Claude Code と Antigravity（`agy`）に対応し、どのプロジェクトでも使えます。

あなたが話す相手は `pm` です。`pm` はミッションごとに、確認方法のある目標を持つグループを作ります。git リポジトリでは、グループは専用の worktree で作業します。グループの leader が仕様を書き、worker を起動し、レビューと目標の確認をして、コードを変えた場合は pull request を作ります。マージするのはあなたです。

## インストール

[skills CLI](https://github.com/vercel-labs/skills) でグローバルにインストールします（[Node.js](https://nodejs.org/en/download) 22.20 以降が必要です）。

```bash
npx skills add sakamoto66/project-team-skill -g -a claude-code -a antigravity -y
```

ファイルは `~/.agents/skills/project-team/` に置かれ、`~/.claude/skills/project-team`（Claude Code）と `~/.gemini/config/skills/project-team`（Antigravity）からリンクされます。

スキルは `~/.agents/skills/project-team/` というパスを固定で参照するため、次の点を守ってください。

- 片方の CLI しか使わない場合も、`-a` は2つとも指定する。`-a` が1つだけだと、skills CLI（1.10.1 で確認）はそのエージェント専用のフォルダにコピーします。
- 同じ理由で `--copy` を付けない。
- グローバル（`-g`）にインストールする。プロジェクト単位のインストールではパスが合いません。

スクリプトが動くことを確認します。

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py --help
```

更新するときは、インストールのコマンドをもう一度実行します。削除するときは次のとおりです。

```bash
npx skills remove project-team -g
```

削除されるのはスキルのファイルだけです。`agmsgd` のバックグラウンドサービス、プロジェクトに書き込まれた hook、`trustedWorkspaces` への追記、worktree とブランチ（`~/.project-team-wt/`）、`.project-team/`、`.git/info/exclude` の行、agmsg のチームは残ります。[権限と安全上の注意](#権限と安全上の注意)を参照してください。`agmsg daemon disable` は、`agmsgd` を使うほかのプロジェクトにも影響します。

## 必要なもの

| 必要なもの | 補足 |
|---|---|
| Linux または macOS | |
| [herdr](https://github.com/herdrdev/herdr) | エージェントは herdr の pane の中で動かします（`HERDR_ENV=1`） |
| [agmsg](https://github.com/fujibee/agmsg) | `~/.agents/skills/agmsg/` にインストールします（例: `npx agmsg`。名前は既定のまま）。agmsg 自体の要件もあります。このスキルは agmsg の `agmsgd` 配信を使います。Node.js 22.13 以降と、systemd のユーザーサービス（Linux）または launchd（macOS）が必要です。ない場合、`pt.py` は警告を出すだけで続行し、メッセージの自動配信は設定されません |
| [Claude Code](https://code.claude.com/docs/en/overview) または [Antigravity CLI](https://antigravity.google/product/antigravity-cli) | エージェントを動かす CLI（`claude` または `agy`） |
| [Python](https://www.python.org/downloads/) 3.9 以降 | 標準ライブラリのみ使用 |
| [git](https://git-scm.com/downloads) 2.31 以降 | `pt.py init` はバージョンを確認しません |
| [GitHub CLI `gh`](https://cli.github.com/)（任意） | pull request と GitHub issue |
| `flock`（[util-linux](https://github.com/util-linux/util-linux)、任意） | 複数グループの重い処理を直列化 |

`pm` が herdr の中で実行する `pt.py init` は、herdr、agmsg、git、Python を確認し、足りないものをまとめて表示します。`gh` と `flock` がない場合は警告します。

Linux（WSL2）上の herdr 0.9.5 と agmsg 1.9.5 で使ってきました。macOS では確認していません。

## 使い方

1. プロジェクトで herdr の pane を開き、`claude` または `agy` を起動します。
2. pm として動くように頼みます。例: `project-team で pm として動いて`（Claude Code では `/project-team pm` も使えます）。
3. `pm` が `pt.py init` を実行し、プロジェクトの agmsg チームに参加して、`pmo` とダッシュボードを配置します。
4. やりたいことを `pm` に伝えます。何かを変える作業や長くかかる作業では、`pm` がグループを作り、グループには専用の herdr space が用意されます。
5. 仕様の質問が待っていると `pm` が知らせたら、leader の pane で答えます。権限の確認画面には、表示された pane で自分で答えます。
6. 結果と pull request を確認し、自分でマージします。

返信、報告、仕様書はあなたの言語で書かれます。

記録はメインのチェックアウトの `.project-team/` に保存され、git リポジトリではこのフォルダが `.git/info/exclude` に追加されます。worktree は `~/.project-team-wt/` の下に作られます（`PT_WT_HOME` で変更できます）。グループを閉じても worktree とブランチは残ります。

すべてのコマンドは次で確認できます。

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py -h
```

## 役割

| 名前 | 人数 | 役割 |
|---|---|---|
| `pm` | 1 | あなたの窓口。グループの作成、継続、終了と、ミッションの目標設定 |
| `pmo` | 1 | `pm` の支援、記録、グループ間の衝突の検出。指示は出しません |
| `<group>-leader` | グループごとに1 | 仕様と受け入れの責任者。worker の管理、レビュー、目標の確認、報告。実装はしません |
| `<group>-wk-<role>` | 0 以上 | 割り当てられた作業 |

手順は [`SKILL.md`](skills/project-team/SKILL.md) と [`references/`](skills/project-team/references/) にあります。

## Report UI

報告などの文書をブラウザで読むための、読み取り専用の Web サーバーです。`pm` が配置するダッシュボードが一緒に起動して URL を表示します。ダッシュボードの pane で `o` を押すと開きます。ダッシュボードを使わない場合は、プロジェクトで次を実行します（herdr は不要。Ctrl+C で停止）。

```bash
python3 ~/.agents/skills/project-team/scripts/pt.py ui [--port N]
```

- `127.0.0.1` だけで待ち受けます。ポートはプロジェクトごとに固定です（8700-9699。使用中なら後続のポート）。
- `.project-team/` と、`pm` が `pt.py artifact add` で登録したファイルやフォルダを表示します。`.` で始まる名前は配信しません。
- Markdown は、jsDelivr からバージョンとハッシュを固定して読み込む marked と mermaid で、ブラウザ側で整形します。オフラインではソースを表示します。

## 権限と安全上の注意

使う前に読んでください。このスキルは、あなたのアカウントであなたの端末を操作するコーディングエージェントを複数起動します。各エージェントは、使っている CLI の利用枠や課金を消費します。

**エージェントができること**

- エージェントは、あなたの CLI の権限設定のまま起動します。このスキルは権限の確認を省略するフラグを追加しません。agmsg の追加起動オプション（`~/.agmsg/config/spawn_options.yaml` または `AGMSG_SPAWN_OPTIONS_FILE`）を設定している場合は、これらのエージェントにも適用されます。
- スキルの指示では、グループのブランチ（`pt/<group>/...`）への commit と push、そのブランチからの pull request の作成と更新を、毎回の確認なしで行えます。
- スキルの指示は、pull request のマージ、既定ブランチへの直接 push、force push、チェックの回避を禁止しています。有料 API の呼び出し、その作業で作っていないものの削除、外部サービスの変更や外部への送信（上の push と pull request を除く）、範囲やユーザーに見える動作の変更、権限の確認画面への回答には、あなたの許可が必要としています。
- **これらはエージェントへの指示であり、技術的な強制ではありません。** 起きてはならないことは、CLI の権限設定やリポジトリのブランチ保護で防いでください。

**スクリプトが端末に加える変更**

- `pt.py` は、プロジェクトのディレクトリとエージェントを起動するディレクトリで agmsg の `agmsgd` 配信を有効にします（すでに有効な場合と、別の方法が選ばれている場合を除く）。このとき agmsg は、ログイン時に起動するバックグラウンドサービスを登録します（`~/.agents/skills/agmsg/scripts/agmsg daemon disable` で停止と削除ができます。`agmsgd` を使うすべてのプロジェクトが対象です）。
- このとき agmsg は、プロジェクトとグループの worktree に hook を書き込みます（Claude Code は `.claude/settings.local.json`、Antigravity は `.agent/rules/agmsg.md`）。スキルはこれらを git の除外に追加しないので、commit の前に確認してください。
- Antigravity のエージェントでは、プロジェクトが Antigravity CLI の設定の `trustedWorkspaces` にすでに含まれる場合、`pt.py` はグループの worktree もそのリストに追加します。
- `pt.py` は、git の worktree とブランチを作り、`.git/info/exclude` を編集し、herdr の pane と space を作成、改名、終了します。
- `pt.py issue github` は、`--yes` がなければプレビューだけです。`--yes` を付けると GitHub issue を作成します。

**Report UI**

- **認証はありません。** あなたの端末の `127.0.0.1` に接続できるユーザーやプログラムは、配信内容を読めます。
- HTML ファイルを登録すると、そのフォルダ以下も配信されます（未コミットのファイルを含む）。秘密情報や個人情報がある場所は登録しないでください。
- `.project-team/` 内のもの（エージェントが書いたものを含む）も含め、HTML ファイルはサンドボックスで表示しますが、その中のスクリプトは実行され、外部と通信できます。ブラウザで実行してよいファイルだけを開いてください。

## ライセンス

[MIT](LICENSE)
