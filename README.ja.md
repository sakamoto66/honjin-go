<p align="center">
  <img src="assets/honjin-icon.png" alt="honjin-go icon" width="220">
</p>

<h1 align="center">honjin-go</h1>

<p align="center">
  複数の開発タスクを AI コーディングエージェントのチームに並列で任せ、人間は仕様判断に集中するための開発ワークフロー。<br>
  （Claude Code / Antigravity / OpenCode 対応・<a href="https://github.com/herdrdev/herdr">herdr</a> 上で動作）
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/CLIs-Claude%20Code%20%7C%20Antigravity%20%7C%20OpenCode-6E40C9" alt="対応 CLI: Claude Code | Antigravity | OpenCode">
  <img src="https://img.shields.io/badge/OS-Linux%20%7C%20macOS-4EAA25" alt="OS: Linux | macOS">
</p>

<p align="center">
  <a href="README.md">English</a> | 日本語
</p>

## 目次

- [こんな用途で使えます](#こんな用途で使えます)
- [実際の流れ（イメージ）](#実際の流れイメージ)
- [仕組みと概要](#仕組みと概要)
- [主な特徴](#主な特徴)
- [必要なもの](#必要なもの)
- [インストール](#インストール)
- [使い方](#使い方)
- [役割](#役割)
- [Report UI](#report-ui)
- [権限と安全上の注意](#権限と安全上の注意)
- [ライセンス](#ライセンス)

## こんな用途で使えます

1. **複数タスクの並列処理と独立 PR 作成**: バグ修正・機能追加・ドキュメント更新などの複数タスクを、squad ごとの専用 git worktree（`~/.honjin-wt/`）に分離して同時に進め、タスクごとに独立した PR を作成できます。
2. **仕様確認〜実装〜独立レビュー〜テスト〜PR 作成の一貫委任**: `lead` が仕様整理・タスク分割・統合・検証を行い（実装は小さいミッションのみ自分で担当）、実装に関わっていない `review` worker が仕様対比で独立レビューを実施します。人間は仕様判断と最終マージだけに集中できます。
3. **コード変更を伴わない調査・設計・成果物比較（`--no-worktree` ＋ Report UI）**: コード変更なしの技術調査、設計ドキュメント作成、HTML や画像などの成果物作成・比較も、`pm` が `--no-worktree` で squad を編成し、ローカルの Report UI（`127.0.0.1`）上でレポートや成果物をまとめて閲覧できます。
4. **複数 CLI・モデルの役割別混在（`--type` / `--model`）**: Claude Code（`claude`）・Antigravity CLI（`agy`）・OpenCode（`opencode`）を 1 つの `honjin` 内で混在できます。設計やレビューに上位モデル、定型作業に軽量モデルなど、役割ごとに使い分けられます。
5. **作業中に見つかった別件課題の拾い上げ**: 実装・調査中に見つかったミッション外の課題は `pmo` がローカル issue（`HJ-N`）として記録し、スコープ外のまま放置されません。必要なものだけ人間が選んで承認のうえ GitHub Issue 化できます。

## 実際の流れ（イメージ）

<p align="center">
  <img src="assets/honjin-workflow.png" alt="honjin-go 並列開発ワークフローのイメージ" width="760">
</p>

たとえば、`pm` に **「GitHub Issue 3件を並列で直して、それぞれ PR を作って」** と伝えた場合、次の流れで進みます。

1. **チーム編成**: `pm` が 3 つの squad を作成し、それぞれ専用の herdr workspace と git worktree を用意します。
2. **必要時のみ仕様確認**: ユーザーに見える振る舞いの判断が必要な場合だけ、`pm` から待機中の herdr ワークスペース／pane を伝える簡潔なテキスト通知が届きます（`pm` 側で質問の再提示や質問 UI の起動は行いません）。回答は該当 squad の `lead` pane で直接行います。
3. **並列実装・独立レビュー・テスト検証**: 各 squad 内で `lead` が実装 worker（小さい作業は lead 自身が実装）と独立 `review` worker を動かして検証・統合します。作業中に見つかった別件課題は `pmo` が `HJ-N` として記録します。
4. **PR とレポートの提出**: 各 squad から 3 本の PR と検証根拠付きの完了レポート（Report UI で閲覧可能）が揃います。
5. **人間が確認してマージ・継続対応**: 人間が内容を確認して PR をマージします。PR を持つ squad は PR 作成時点で自動解散せず、マージ／クローズまたはユーザーからの明示的な終了指示まで維持されるため、レビュー指摘や追加修正もそのまま同じ squad に続けて依頼できます。

## 仕組みと概要

`honjin-go` は、依頼を複数のコーディングエージェントで進めるためのエージェントスキルです。本陣（`honjin`）は `pm`、`pmo`、複数の squad（それぞれ lead と worker）で構成します。エージェントは [herdr](https://github.com/herdrdev/herdr) の pane に配置し、メッセージは [`herdr agent prompt`](https://herdr.dev/docs/agent-automation) で届けます。同じ仕組みで、どのプロジェクトでも Claude Code、Antigravity（`agy`）、OpenCode に対応します。

あなたが話す相手は `pm` です。`pm` はミッションごとに、確認方法のある目標を持つ squad を作ります。git リポジトリでは、squad は専用の worktree で作業します。squad の lead が仕様を書き、作業量を見て小さい作業は自分で実装（solo）するか実装 worker を起動（team）するかを決め、独立した worker によるレビューと目標の確認をして、コードを変えた場合は pull request を作ります。マージするのはあなたです。

```mermaid
flowchart LR
  user["ユーザー"] <--> pm["pm（窓口）"]
  pm <--> lead["squad-lead（仕様・レビュー・PR、小さい作業は自分で実装）"]
  lead <--> worker["squad-wk-role（実装・作業）"]
  pm <--> pmo["pmo（記録・衝突検出 / 指示は出さない）"]
  pmo <--> lead
```

## 主な特徴

- 🤖 **複数 CLI 対応**: Claude Code（`claude`）、Antigravity CLI（`agy`）、OpenCode（`opencode`）を同じ仕組みで利用でき、`--type` で役割ごとの混在も可能です。
- 🌿 **Squad ごとの git worktree 分離**: ミッションごとに専用ワークツリー（`~/.honjin-wt/`）で作業するため、複数 squad が並列でも衝突しません。
- ⚡ **軽量・タイミング制御付きのメッセージ配送**: 送信可能なら `herdr agent prompt` でプロセス起動なしに即時配送し、受信側が `blocked` またはフォーカス中（`focused`）で入力中の場合のみ `.honjin/pmo/queue/` に積んでオンデマンド単一ワーカーで配送します（空になれば自動終了するため、常駐サービスや CLI 別通知設定は不要です）。
- 📊 **読み取り専用 Report UI**: ブラウザでレポートや登録済み成果物を閲覧できます（`127.0.0.1` 限定）。
- 🔄 **再起動後の確認と明示的な復旧**: `reconcile`（`doctor`）による生存確認と、`resume --dry-run` / `--yes` による保存プロンプトからの手動再開に対応しています（自動再起動はしません）。
- 🛡️ **人間中心の安全設計**: pull request のマージ、仕様変更、有料 API 呼び出し、外部への送信、権限確認への回答は人間が判断・承認します。
- 🌐 **多言語対応**: 返信・報告・仕様書はあなたの言語で出力されます。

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

## インストール

[skills CLI](https://github.com/vercel-labs/skills) でグローバルにインストールします:

```bash
npx skills add sakamoto66/honjin-go -g
```

### 削除

スキルを削除するときは次のとおりです:

```bash
npx skills remove honjin-go -g
```

スキルを削除しても、実行中に加えた変更は元に戻りません。worktree とブランチ（`~/.honjin-wt/`）、git 設定の worker ブランチの `pushRemote`、`.honjin/`、`.git/info/exclude` の行は残ります。[権限と安全上の注意](#権限と安全上の注意)を参照してください。

## 使い方

1. プロジェクトで herdr の pane を開き、`claude`、`agy` または `opencode` を起動します。
2. pm として動くように頼みます。例: `honjin-go で pm として動いて`（Claude Code では `/honjin-go pm` も使えます）。
3. `pm` が `pmo` とダッシュボードを配置します。
4. やりたいことを `pm` に伝えます。何かを変える作業や長くかかる作業では、`pm` が squad を作り、squad には専用の herdr workspace が用意されます。
5. 仕様の質問が待っていると `pm` が知らせたら、lead の pane で答えます。権限の確認画面には、表示された pane で自分で答えます。
6. 結果と pull request を確認し、自分でマージします。

<p align="center">
  <img src="assets/honjin-cli.png" alt="honjin-go 起動後の herdr 画面（pm・pmo・ダッシュボード）" width="760">
</p>

### 運用の詳細

- **CLI の指定**: エージェントは、起動元と同じ CLI で起動します。`init`、`pmo`、`squad-create`、`worker` の `--type claude-code|antigravity|opencode` で別の CLI を選べます（`herdr agent` が一覧に出す他の kind も指定できますが、このスキルでは未確認です）。herdr が起動できない CLI の場合、`hj.py` は何も起動せず、その旨を伝えます。
- **言語**: 返信、報告、仕様書はあなたの言語で書かれます。
- **エージェント間通信**: エージェント同士は `hj.py send <role> --body -`（または `--body-file`）でやり取りします。role を herdr の pane ラベルに解決し、`from: <role>` を付けて届けます（メッセージがそのままプロンプトになるため、受信箱や CLI ごとの通知設定はありません）。
  - **ファストパスとキュー配送**: 宛先に先行キューがなく、`blocked` でも `focused` でもない場合は（`working` 中を含め）`herdr agent prompt` で即時送信します。宛先が `blocked`、フォーカス中（`focused`: 画面出力が約 4 秒間変化しなくなるまで待機して入力割り込みを防止）、または先行キューがある場合は `.honjin/pmo/queue/` に積み、オンデマンドの単一ドレイナー（`hj.py queue drain`、空になれば終了。`hj.py dashboard --watch` からも配送トリガ）が宛先単位の FIFO で配送します。
  - **タイムアウトとキュー管理**: 既定 30 分（`--timeout SECONDS`）を超過したメッセージやペイン消失時のメッセージは `.honjin/pmo/queue/failed/` へ退避し、`hj.py dashboard`（`Needs attention`）と `hj.py queue list` に警告表示します。キューをバイパスして即時送信する `hj.py send --no-queue`、一覧表示の `hj.py queue list`、即時配送試行の `hj.py queue flush`、キャンセルの `hj.py queue cancel <id>` が使えます。
- **仕様質問の待機通知**: `lead` が自身の pane でユーザーに仕様質問を出す際は、質問本文や選択肢を含めず待機中の herdr ワークスペース／pane のみを伝える短い `[report]` を `pm` へ送ります。`pm` は質問の再提示や質問 UI の起動を行わず、プレーンテキストで待機場所のみを通知します。
- **任意の手動引き継ぎ**: 予定された worker／CLI の交代前、長いタスクの検証済み節目、完了報告時には、worker が [`handoff.md`](skills/honjin-go/references/handoff.md) を基にしたメモをメインcheckoutの`.honjin/YYYY-MM-DD/`に独立したMarkdownとして保存し、`hj.py report-path`の`report=`パス（`attachments=`ではない方）をleadへ報告します。毎ターンや短い単発作業では不要です。再利用テンプレートは英語ですが、実際のメモはそのミッションでユーザーが使っている言語で記入し、必要なら見出しも翻訳できます。必要な場合に限り、leadが次のtask fileにパスを記し、次担当にメインcheckoutの`.honjin/`内にあることを伝えます。`hj resume`はhandoff fileを自動読込しません。
- **記録と worktree**: 記録はメインのチェックアウトの `.honjin/` に保存され、git リポジトリではこのフォルダが `.git/info/exclude` に追加されます。worktree は `~/.honjin-wt/` の下に作られます（`HJ_WT_HOME` で変更できます）。squad を閉じても worktree とブランチは残ります。
- **ブランチ**: squad ごとに squad ブランチが 1 本あり、push して pull request にするのはこのブランチだけです。worktree を使う squad では、`pm` が `hj.py squad-create --branch <name>` で名前を付けます（`--no-worktree` とは併用できません）。名前はプロジェクトのブランチ命名規約（`AGENTS.md`、`CLAUDE.md`、`CONTRIBUTING.md`、`.github/`、`docs/`）に従い、規約がなければ `<type>/<短い説明>`（例: `feature/sign-in-form`）にします。`hj.py` は、不正な名前、`hj` と `hj/` で始まる名前（予約）、既存のローカル／リモートブランチと同じ名前やその親子のパスになる名前（例: `feature/x` があるときの `feature`）、既定ブランチと同じ名前を拒否します。squad の worktree ディレクトリが残っているときも `--branch` を拒否します。リモートブランチはローカルの remote-tracking ref で判定するので、`pm` は名前を決める前に `git fetch` します。`--branch` を省くと `hj/<squad>/main` になります。`hj.py` が新しく作る squad と worker のブランチには upstream を設定しません（既存の既定名ブランチを再利用するときは、そのブランチの設定のままです）。lead は squad ブランチの初回 push を `git push -u origin <branch>` で行います。worker のブランチ（`hj/<squad>/<role>`）はローカル専用で、lead がローカルで squad ブランチに取り込みます。
- **再起動後の確認と再開**: 再起動後は、`hj.py reconcile`（エイリアス: `doctor`）でアクティブな squad／メンバーの生存確認を行い、停止中のメンバー候補を表示します（自動再起動はしません）。`hj.py resume <squad> --dry-run` で計画を確認したうえで、`hj.py resume <squad> --yes` を実行すると、`.honjin/pmo/prompts/` に保存されたプロンプトから明示的に再開できます。
- **曖昧な pending prompt がある場合の workspace 再作成**: workspace が欠落し、active member に送信結果が曖昧な boot prompt があるとき、`hj.py resume <squad> --recreate-workspace` は workspace の再作成を中止し、保留状態を維持します。
- **Antigravity squad member の起動承認と再開**: 対象は `hj.py squad-create` による Antigravity lead の起動、`hj.py worker` による Antigravity squad worker の起動、およびそれら squad member の再開です。`pmo` の起動は今回の対象外です。これらの Antigravity squad member の起動または最初の boot prompt 送信が失敗し、初期化が完了しない場合（workspace trust や権限の承認待ちの可能性がある場合を含む）、honjin-go は確認できるよう pane、workspace、保留中のタスクを保持します。これは起動完了を意味せず、起動失敗を自動解決するものでもありません。まず `hj.py resume <squad> --dry-run` で保留中のメンバーを確認してください。案内に表示されたメンバー、pane、workdir をもとに対象を見つけ、pane を自分で確認します。trust や権限の確認が表示されている場合は、対象パスと要求内容を確認し、理解して承認できる場合に限って自分で承認してください。不明な要求は承認しないでください。確認画面に対応した後で `hj.py resume <squad> --yes` を実行すると、明示的に起動を続行して boot prompt を送ります。dry-run は計画を表示するだけです。boot prompt の送信が非0で終了した場合、実際に届いたかは不明なことがあります。対処前にpaneを自分で確認してください。通常の `--yes` resume はpromptを自動再送しません。paneを確認した後、明示的に再試行すると決めた場合に限り `hj.py resume <squad> --member <member> --retry-prompt --yes` を実行してください。`--retry-prompt` を使う場合は、保留中のメンバーが一人だけでも `--member <member>` が必須です。promptが実際には届いていた可能性があるため、この明示的な再試行で重複送信されることがあります。続行に失敗した場合も、確認・再試行できるよう pane と保留中のタスクは保持されます。Antigravity の設定変更、trust／権限チェックの回避、確認の自動承認は行いません。ただし例外として Workspace Trust ダイアログのみ、Antigravity（agy）の member に限り（Claude Code／OpenCode では行いません）、ペインの workdir が `~/.honjin-wt` 配下（realpath 解決後、`..`／symlink で外れない）で、可視画面に `Do you trust the contents of this project?` と `Yes, I trust this folder`（既定選択）が表示され（既知の本文行 `Antigravity CLI requires permission to read, edit, and execute files here.` は許容、`No, exit` が選択状態なら不承認）、他種のプロンプトがない場合に限り自動承認します（`herdr agent send-keys <agent> Enter` → `herdr agent wait <agent> --until idle --timeout 60000`）。不一致・失敗・タイムアウト時は承認せず上記の保留フローになります。承認時は stderr に 1 行出力します。
- **PR を持つ squad の継続運用**: PR を作成した squad は PR 作成時点で自動解散せず、PR のマージ／クローズ、またはユーザーからの明示的な終了指示があるまで維持されます。レビュー指摘への対応や追加修正を、そのまま同じ squad に続けて依頼できます。

すべてのコマンドは次で確認できます:

```bash
python3 "<skill-folder>/scripts/hj.py" -h
```

## 役割

| 名前 | 人数 | 役割 |
|---|---|---|
| `pm` | 1 | あなたの窓口。squad の作成、継続、終了と、ミッションの目標設定 |
| `pmo` | 1 | `pm` の支援、記録、squad 間の衝突の検出。指示は出しません |
| `<squad>-lead` | squad ごとに1 | 仕様と受け入れの責任者。solo/team の判断、worker の管理、レビュー、目標の確認、報告。実装は小さいミッションのみ自分で担当（solo: 目安 3 ファイル・100 行程度以内。solo でも独立 `review` worker がレビュー） |
| `<squad>-wk-<role>` | 0 以上 | 割り当てられた作業 |

手順は [`SKILL.md`](skills/honjin-go/SKILL.md) と [`references/`](skills/honjin-go/references/) にあります。

## Report UI

報告などの文書をブラウザで読むための、読み取り専用の Web サーバーです。`pm` が配置するダッシュボードが一緒に起動して URL を表示します。ダッシュボードの pane で `o` を押すと開きます（WSL では Windows ブラウザで開きます）。ダッシュボードを使わない場合は、プロジェクトで次を実行します（herdr は不要。Ctrl+C で停止）:

```bash
python3 "<skill-folder>/scripts/hj.py" ui [--port N]
```

- `127.0.0.1` だけで待ち受けます。ポートはプロジェクトごとに固定です（8700-9699。使用中なら後続のポート）。
- `.honjin/` と、`pm` が `hj.py artifact add` で登録したファイルやフォルダを表示します。`.` で始まる名前は配信しません。
- Markdown は、jsDelivr からバージョンとハッシュを固定して読み込む marked と mermaid で、ブラウザ側で整形します。オフラインではソースを表示します。

## 権限と安全上の注意

> [!IMPORTANT]
> 使う前に読んでください。このスキルは、あなたのアカウントであなたの端末を操作するコーディングエージェントを複数起動します。各エージェントは、使っている CLI の利用枠や課金を消費します。

### エージェントができること

- エージェントは、あなたの CLI の権限設定のまま起動します。このスキルは権限の確認を省略するフラグを追加しません。`hj.py` が渡す引数で、herdr の pane 内で `herdr agent start` により起動します。
- スキルの指示では、squad ブランチ（`hj.py squad-create` がその squad 用に作り、`.honjin/pmo/squads/<squad>.json` の `branch` に記録した 1 本）への commit と push、そのブランチからの pull request の作成と更新を、毎回の確認なしで行えます。worker のブランチ（`hj/<squad>/<role>`）には commit するだけで、push しません。
- スキルの指示は、pull request のマージ、既定ブランチへの直接 push、worker のブランチの push、force push、チェックの回避を禁止しています。有料 API の呼び出し、その作業で作っていないものの削除、外部サービスの変更や外部への送信（上の push と pull request を除く）、範囲やユーザーに見える動作の変更、権限の確認画面への回答には、あなたの許可が必要としています。
- **これらはエージェントへの指示であり、技術的な強制ではありません。** 起きてはならないことは、CLI の権限設定やリポジトリのブランチ保護で防いでください。

### スクリプトが端末に加える変更

- `hj.py` は、herdr の pane と workspace を作成、改名、終了し、`herdr agent start` でエージェントを起動し、`herdr agent prompt` でメッセージを送ります。常駐のバックグラウンドサービスをインストールしたり（キュー配送は空になると終了する一時的なオンデマンドドレイナーのみを使用）、プロジェクトに agent の hook を書き込んだりはしません。
- `hj.py` はエージェント CLI の設定ファイル（Antigravity CLI の設定等）を変更しません。worktree の信頼設定は CLI の通常プロンプトやユーザー自身の設定に委ねます。
- `hj.py` は、git の worktree とブランチを作り、`.git/info/exclude` を編集します。worker のブランチごとに、リポジトリの git 設定の `branch.<name>.pushRemote` を存在しないリモート `hj-local-only` に設定し、worker からの素の `git push` を失敗させます。`git push origin <name>` のように明示した push は防げません。`hj.py squad-create --branch` が途中で失敗した場合は、その実行で作った worktree とブランチだけを削除します（`git worktree remove`、`git branch -D`）。
- `hj.py issue github` は、`--yes` がなければプレビューだけです。`--yes` を付けると GitHub issue を作成し、ローカル issue を自動でクローズします。

### Report UI の注意点

- **認証はありません。** あなたの端末の `127.0.0.1` に接続できるユーザーやプログラムは、配信内容を読めます。
- HTML ファイルを登録すると、そのフォルダ以下も配信されます（未コミットのファイルを含む）。秘密情報や個人情報がある場所は登録しないでください。
- `.honjin/` 内のもの（エージェントが書いたものを含む）も含め、HTML ファイルはサンドボックスで表示しますが、その中のスクリプトは実行され、外部と通信できます。ブラウザで実行してよいファイルだけを開いてください。

## ライセンス

[MIT](LICENSE)
