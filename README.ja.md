<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
    <img alt="Learn Harness" src="./docs/assets/hero-light.svg" width="100%" />
  </picture>
</p>

<p align="center">
  <a href="./README.md">English</a> |
  <a href="./README.zh-CN.md">简体中文</a> |
  <strong>日本語</strong>
</p>

<p align="center">
  <img alt="Python & TypeScript" src="https://img.shields.io/badge/Python%20%2B%20TypeScript-Node%2022%2B-1D4ED8?style=flat-square" />
  <img alt="エージェントフレームワーク不使用" src="https://img.shields.io/badge/Labs%2001--09-フレームワーク不使用-1F2937?style=flat-square" />
  <img alt="オフラインテスト" src="https://img.shields.io/badge/オフラインテスト-34%20件成功%20(24%20Py%20%2B%2010%20TS)-047857?style=flat-square" />
  <a href="https://mazzen-z.github.io/Learn_Harness/"><img alt="ビジュアライザー" src="https://img.shields.io/badge/ライブデモ-12%20本%20(EN%2FZH)-374151?style=flat-square" /></a>
</p>

多くの AI エージェント入門は、ランタイムの挙動をフレームワークの裏側に隠してしまいます。しかし本番運用で KV Cache の無効化、作業ツリーの競合破壊、エラーの無限ループ、孤立サブプロセスの残留が起きたとき、ブラックボックスのラッパーでは原因を追えません。

**Learn Harness** は、生の HTTP リクエストから `git worktree` で物理隔離された非同期マルチエージェントチームまで、プラガブルなコーディングエージェント・ハーネスをゼロから段階的に実装する実践リポジトリです。システム・バックエンド・ゲームエンジン開発者の視点で、確率的な振る舞いを決定的な不変条件で制御する設計を学びます。

---

## このリポジトリの特徴

- **Lab 05 以降、`kernel/loop.py` の変更は 0 行**：ネイティブ `stdio` MCP、読み取り専用サブエージェント、永続 DAG タスクグラフ、非同期バックグラウンド実行、`git worktree` 実行レーン、非同期マルチエージェントチームをすべて可逆な RAII プラグインとして着脱できます。
- **API キー不要で全テストとデモを実行可能**：全 34 本のオフラインテスト（`pytest` 24 本 + `Vitest` 10 本）と各章の `--demo-offline` は、実際の `stdio` MCP サブプロセス、実際の `git worktree`、SQLite チェックポイント、マルチスレッドチームをローカルで完全動作させます（API 課金 \$0）。
- **全章にインタラクティブ HTML ビジュアライザーを付属**：全 12 章に CDN 依存なしの `visualizer.html` を同梱（中・英切替、キーボード操作 `←` / `→` / `Space`、アニメーション構成図、ソース行番号対応）。
- **システム工学からの明快な対応付け**：Append-Only リプレイログ、C++ RAII スコープガード、条件変数による Idle/Wake、ワークスペース隔離といった決定的な基盤概念でエージェント内部を整理しています。

---

## 全体アーキテクチャ

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/architecture-light.svg" />
    <img alt="Learn Harness 4層アーキテクチャ" src="./docs/assets/architecture-light.svg" width="100%" />
  </picture>
</p>

---

## クイックスタート（60 秒・API キー不要）

[`uv`](https://docs.astral.sh/uv/) を導入し、環境同期のあとオフラインテストと Lab 09 マルチエージェントデモを実行します。

```bash
git clone https://github.com/MazZen-z/Learn_Harness.git
cd Learn_Harness
uv sync

# Python の全 24 本オフラインテスト（Labs 02-09）と Lab 09 デモを実行
uv run pytest -v
uv run python labs/lab09_agent_teams/demo_runner.py --demo-offline

# Stage 2B TypeScript 型チェック・テスト・オフラインデモ（Labs 10-12, Node 22+）
npm install
npm run typecheck
npm run test:ts
npm run lab10:offline
npm run lab11:offline
npm run lab12:offline
```

<details>
<summary><strong>オプション：DeepSeek API を使ったライブ実行 / 全 12 本のビジュアライザー閲覧</strong></summary>

1. **DeepSeek API キーの設定**（`.env` は `.gitignore` 対象です）：

   ```bash
   cp .env.example .env
   # .env に DEEPSEEK_API_KEY を記入
   uv run python labs/lab01_raw_loop/main.py
   ```

2. **全 12 本のインタラクティブ HTML ビジュアライザーを開く**：

   任意の `labs/lab*/visualizer.html` をブラウザで直接開くか、ローカルサーバーで配信します。

   ```bash
   uv run python -m http.server 8000
   # ブラウザで http://localhost:8000/labs/lab12_harness_dissection/visualizer.html を開く
   ```

</details>

---

## カリキュラム構成

### Phase 1：コア・ハーネス・マイクロカーネル（Labs 01–06）

サードパーティのエージェントフレームワークを使わず、基礎レイヤーを 1 層ずつ手書きします。

| 章 | ディレクトリ | 実装と検証のポイント | 可視化 | 状況 |
| :---: | :--- | :--- | :---: | :---: |
| **01** | [`lab01_raw_loop`](./labs/lab01_raw_loop/README.md) | 生 `httpx` ループ、`ToolRegistry`、Wire キャプチャ、DeepSeek Prefix KV Cache 検証と `reasoning_content` 保持 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab01_raw_loop/visualizer.html) | 完了 |
| **02** | [`lab02_event_eval`](./labs/lab02_event_eval/README.md) | Append-Only `EventStore`、3 系統の決定的射影、クラッシュ復旧 `--resume`、タイムトラベル再生と不正防止評価器 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab02_event_eval/visualizer.html) | 完了 |
| **03** | [`lab03_aci_recovery`](./labs/lab03_aci_recovery/README.md) | ポカヨケ ACI ツール（`ast.parse` ロールバック + 94% テストノイズ圧縮）、3 段階エラー遮断と A/B ベンチマーク | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab03_aci_recovery/visualizer.html) | 完了 |
| **04** | [`lab04_context_skills`](./labs/lab04_context_skills/README.md) | 安全な Turn 境界での非破壊圧縮、3 層漸進ロード Skills（Prefix トークン 82.9% 削減）と外部ノート `PLAN.md` | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab04_context_skills/visualizer.html) | 完了 |
| **05** | [`lab05_cordis_plugins`](./labs/lab05_cordis_plugins/README.md) | 150 行 Cordis 風 RAII マイクロカーネル、LIFO 破棄スタック、サービス依存カスケード、5 標準シームと 20 回ホットスワップ検証 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab05_cordis_plugins/visualizer.html) | 完了 |
| **06** | [`lab06_mcp_subagent`](./labs/lab06_mcp_subagent/README.md) | ゼロ依存 JSON-RPC 2.0 `stdio` MCP（3 プリミティブ + RAII 終了）、読み取り専用サブエージェント隔離（90% 超ノイズ遮断）と K=3 ゲート | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab06_mcp_subagent/visualizer.html) | 完了 |

### Phase 2A：最先端 Coding Harness プラグイン拡張（Labs 07–09）

すべて Lab 05 の `AgentKernel` にそのままマウントし、**`kernel/loop.py` は 0 行変更を維持**します。

| 章 | ディレクトリ | 実装と検証のポイント | 可視化 | 状況 |
| :---: | :--- | :--- | :---: | :---: |
| **07** | [`lab07_taskgraph_bg`](./labs/lab07_taskgraph_bg/README.md) | 永続 DAG `TaskGraphStore`（DFS 循環検知 + 自動アンロック）、3.5ms 非同期ワーカー、KV Cache を壊さない二重シーム通知と RAII 孤立プロセス回収 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab07_taskgraph_bg/visualizer.html) | 完了 |
| **08** | [`lab08_worktree_lanes`](./labs/lab08_worktree_lanes/README.md) | 実 `git worktree` 実行レーン（同一ファイルの並行編集でも main は 100% クリーン）、`.pyc` 汚染防止 Diff 抽出、DAG 連動と RAII 選択的回収 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab08_worktree_lanes/visualizer.html) | 完了 |
| **09** | [`lab09_agent_teams`](./labs/lab09_agent_teams/README.md) | 非同期マルチエージェントチーム：CAS 排他タスク取得、カーソル永続 JSONL メールボックス、`Condition` Idle/Wake、独立 Verifier 差し戻し修正とグレースフル停止 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab09_agent_teams/visualizer.html) | 完了 |

### Phase 2B：商用 TypeScript ランタイムと最先端ハーネス解剖（Labs 10–12 · TypeScript）

商用コーディングハーネスは **TypeScript** へ収束しています（GIL のない非同期イベントループ、厳密な判別共用体 + Zod、`AbortSignal`）。Stage 2B から TypeScript に移行し、**Phase 3（実用 TS ハーネス自社開発）** に向けた公式 RFC を設計します。

| 章 | ディレクトリ | 実装と検証のポイント | 可視化 | 状況 |
| :---: | :--- | :--- | :---: | :---: |
| **10** | [`lab10_ts_langgraph`](./labs/lab10_ts_langgraph/README.md) | 商用 `@langchain/langgraph`（TS）：ネイティブコンパイル不要の `NodeSqliteSaver`（`node:sqlite` WAL + `WRITES_IDX_MAP`）、再計算 0 のクロスプロセス HITL `interrupt()` / `Command({ resume })`、Zod 契約検証と Time-Travel 分岐 | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab10_ts_langgraph/visualizer.html) | 完了 |
| **11** | [`lab11_ts_hybrid_arch`](./labs/lab11_ts_hybrid_arch/README.md) | TypeScript ハイブリッド本番構成：外層 LangGraph.js × 内層自作 TS RAII カーネル＆実 `stdio` MCP（96.5% ノイズ遮断・84ms `AbortSignal` キャンセル）＋ 2026 フレームワーク選定マトリクス | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab11_ts_hybrid_arch/visualizer.html) | 完了 |
| **12** | [`lab12_harness_dissection`](./labs/lab12_harness_dissection/README.md) | ソースコード水準の徹底比較：**Claude Agent SDK**（6 段階権限パイプラインの罠 + Deferred Tool Search -90.6% Prefix）vs **DeepSeek `dsh` / Cordis**（反応型 `inject()` LIFO カスケード + 4 層設定ロック + マルチモデル純射影）、融合プロトタイプ & **[`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md)** | [開く](https://mazzen-z.github.io/Learn_Harness/labs/lab12_harness_dissection/visualizer.html) | 完了 |

---

## システム工学・C++ からのメンタルモデル

| Agent / Harness 概念 | システム・C++・エンジン工学での本質 |
| :--- | :--- |
| **LLM 推論** | ステートレスな確率純関数 `NextTokens = f(Context)` |
| **Agent Loop (Harness)** | エンジンのメインループ `Tick()`（状態取得・推論・ツール実行・フィードバック） |
| **Context Window** | 容量が小さく劣化しやすい L1 キャッシュ（Context Rot はキャッシュスラッシング） |
| **EventStore + 射影** | Append-Only コマンド／リプレイログと決定的派生ビュー |
| **Cordis 可逆副作用** | C++ RAII スコープガード（登録で積まれ、解放時は厳密に LIFO で巻き戻す） |
| **3 層 Skills** | Soft Reference メタデータ常駐 + オンデマンド Lazy Load とスクリプト委譲 |
| **TaskGraph + Worktree** | 永続化された `FGraphEventRef` 依存グラフ + Perforce 風ワークスペース隔離 |
| **JSONL メールボックス + Idle/Wake** | 追記専用ディスクキュー + 読み取りカーソル + `std::condition_variable` 通知 |
| **独立 Verifier + K=3 ゲート** | 自己採点を禁じる独立 CI 検証器と統計的リグレッションゲート |

---

<details>
<summary><strong>リポジトリ構成</strong></summary>

```text
Learn_Harness/
├── README.md                     # 英語トップページ（デフォルト）
├── README.zh-CN.md               # 簡体字中国語トップページ
├── README.ja.md                  # 日本語トップページ
├── docs/assets/                  # ダーク／ライト対応 Hero・構成図 SVG
├── pyproject.toml                # 最小 Python 依存（httpx, pydantic, pytest）
├── package.json                  # Stage 2B TypeScript 構成（LangGraph.js, Zod, Vitest）
├── tsconfig.json                 # 厳格 ESM TypeScript 設定
└── labs/
    ├── lab01_raw_loop/           # 生 HTTP ループ + visualizer.html
    ├── lab02_event_eval/         # EventStore + クラッシュ復旧 + 評価器 + テスト
    ├── lab03_aci_recovery/       # ポカヨケ ACI + 復旧ガード + A/B 評価
    ├── lab04_context_skills/     # 安全圧縮 + 3 層 Skills + PLAN.md
    ├── lab05_cordis_plugins/     # 150 行 RAII マイクロカーネル + 6 プラグイン
    ├── lab06_mcp_subagent/       # ネイティブ stdio MCP + サブエージェント + K=3 ゲート
    ├── lab07_taskgraph_bg/       # 永続 DAG + 非同期バックグラウンド実行
    ├── lab08_worktree_lanes/     # 本番 git worktree 実行レーン
    ├── lab09_agent_teams/        # 非同期マルチエージェントチーム + JSONL メールボックス
    ├── lab10_ts_langgraph/       # TS LangGraph.js + node:sqlite WAL + クロスプロセス HITL
    ├── lab11_ts_hybrid_arch/     # 外層グラフ × 内層自作 TS RAII カーネル + stdio MCP
    └── lab12_harness_dissection/ # Claude SDK vs dsh/Cordis 徹底比較 + PHASE3_RFC.md
```

</details>

---

全 12 章（Phase 1・2A・2B）が完了し、オフライン検証を通過しました。ブラックボックスに頼らずエージェント基盤を深く理解したい方に役立てば幸いです。次の **Phase 3** では [`PHASE3_RFC.md`](./labs/lab12_harness_dissection/PHASE3_RFC.md) をベースに独立した商用 TypeScript ハーネスを開発します。
