# AIreversi — Reversi VLM対戦システム

ローカルAI同士でReversi（オセロ）を対戦させるデモ。
**Player A** は従来型の探索AI、**Player B** は VLM（Nemotron 3）で、
盤面情報を**スクリーンショット画像だけ**で受け取る。

仕様は [`reversi_vlm_spec_v2.md`](./reversi_vlm_spec_v2.md)、
設計と実測の詳細は [`TECHNICALJ.md`](./TECHNICALJ.md) を参照。
English version: [`README.md`](./README.md).

> 「Player B は VLM なので、人間と同じく“見て”盤面を認識し、指し手を決める」
> という制約がこのシステムの核心。合法手一覧を渡さないのが既定の動作。

---

## 動作環境

- Ubuntu 26.04 / Ryzen AI MAX+ 395 (Radeon 8060S, gfx1151) / ROCm 10.2
- Python 3.12（`uv` で venv を作る）
- llama.cpp（`~/llama.cpp/build/bin/llama-server`）と
  Nemotron 3 Nano Omni の GGUF ＋ mmproj

## セットアップ

llama-server の既定の接続先は `http://127.0.0.1:9931` です（ゲームサーバは8000番）。
llama.cpp は選択した ROCm バージョンにリンクした HIP ビルドを使用し、必要に応じて
再ビルドしてください。起動スクリプトは `/opt/rocm/core-10.2` を優先し、
存在しなければ `/opt/rocm/core-10.0`、次に `/opt/rocm` を使い、その `lib` を
`LD_LIBRARY_PATH` に追加します。
別の配置では `ROCM_PATH`、`LLAMA_BIN`、`HIP_VISIBLE_DEVICES` を指定できます。

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
.venv/bin/playwright install chromium   # ~/.cache/ms-playwright に既にあれば不要
```

## 起動

```bash
./start_all.sh          # llama-server + ゲームサーバ + Chrome
./stop_all.sh           # まとめて停止
```

tmux セッション `aireversi` に2つのウィンドウ（`vlm` = llama-server、
`serve` = ゲームサーバ）を作る。ログは `tmux attach -t aireversi` で見られる
（`Ctrl-b 0` / `Ctrl-b 1` で切り替え、`Ctrl-b d` で戻る）。

| オプション | 用途 |
|---|---|
| `--no-vlm` | Player B を使わない（llama-server を起動しない） |
| `--no-browser` | Chrome を開かない |
| `--port 8100` | ゲームサーバのポートを変える |

個別に起動する場合:

```bash
./scripts/start_vlm.sh --daemon    # VLM（Player B）— 使わないなら省略可
.venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

Chrome で <http://127.0.0.1:8000/> を開き、対局モードと Player A の強さを選んで「対局開始」。

Player B を使うモードでは、サーバがもう1枚 Chromium（Playwright・ヘッドレス）を
起動して同じページを開き、そこから盤面を撮影して VLM に渡す。

## 画面の使い方

| 項目 | 内容 |
|---|---|
| 対局モード | Player A vs Player B、人間 vs Player B、Player A 同士 など7通り |
| Player A の強さ | 5段階のスライダー。**対局開始前のみ**変更可（確定事項1） |
| ウエイト | ON で Player A の着手を1秒待つ演出。Player B は対象外（確定事項2） |
| 合法手を Player B に伝える | ON で撮影画像に合法手の印を描く（仕様 4.3 の前提を外すモード） |
| 合法手を表示 | 人間用のハイライト。Player B が見る画像とは無関係 |
| Player A の思考 | 読み深さ・完全読みか・探索した局面数 |
| Player B の応答 | 選んだ手、却下された回答とその理由、フォールバック発動 |

## テスト・計測

```bash
.venv/bin/python -m pytest -q                                      # 491 件
.venv/bin/python -m scripts.bench                                  # 各レベルの実効探索深さ
.venv/bin/python -m scripts.selfplay --games 12 --time-limit 0.3   # 強さの順序確認
.venv/bin/python -m scripts.vlm_probe --positions 6                # VLM の読み取り精度
.venv/bin/python -m scripts.vlm_bench --positions 16 --retries 3 6 # VLM の手が採用される割合
```

ルールエンジンは初期局面からの **perft**（深さ1〜7 = 4 / 12 / 56 / 244 / 1396 /
8200 / 55092）で公知の値と一致することを検証している。
探索のホットパスは、読みやすい参照実装とランダム局面で総当たり比較している。

---

## 実装状況

| Phase | 内容 | 状態 |
|---|---|---|
| 1 | ルールエンジン＋盤面UI | ✅ |
| 2 | Player A 強さ5段階 | ✅ |
| 3 | スクショ → Nemotron 3 パイプライン＋読み取り精度検証 | ✅ |
| 4 | 合法手検証＋リトライ＋ランダム合法手フォールバック | ✅ |
| 5 | サイドパネル（枚数・ウエイト・強さスライダー） | ✅ |
| 6 | 対局ログ（直近10対局ローテーション） | ✅ |

## 構成

```
server/
  bitboard.py    ルールエンジン（2x64bit、合法手生成・反転・パス/終局判定）
  evaluation.py  評価関数群（石数 / モビリティ / 位置評価＋確定石 / 上級）
  levels.py      強さ5段階の定義
  engine.py      Player A（反復深化 negamax + αβ + 置換表 + 終盤完全読み）
  vlm.py         Player B の llama-server クライアント（厳密JSONパース・自動復旧）
  capture.py     Playwright による盤面スクリーンショット
  vlm_player.py  Player B の1手（撮影→問い合わせ→検証→リトライ→フォールバック）
  logbook.py     対局ログと10対局ローテーション
  game.py        対局進行管理
  app.py         FastAPI + WebSocket サーバ
web/             盤面（SVG）＋サイドパネル
scripts/         bench / selfplay / vlm_probe / vlm_bench / start_vlm.sh
```

### 盤面の座標系

bit index = `row * 8 + col`（col 0..7 = A..H、row 0..7 = 1..8）。
bit0 = A1（左上）、bit63 = H8（右下）。初期配置は D5/E4 が黒、D4/E5 が白。
WebSocket で配信する `board` は A1→H8 順の 64 文字（`B` / `W` / `.`）。

### 表示モード（URL パラメータ）

| パラメータ | 用途 |
|---|---|
| `?hints=0` / `?hints=1` | 合法手ハイライトの表示。Player B へは既定で 0 |
| `?cells=1` | 各マス内に座標（A1〜H8）を描く（VLM 撮影用） |
| `?board=<64文字>&turn=black` | 固定局面を表示（精度検証用） |
| `?moves=D3,C4` | 固定局面モードで合法手マーカーを描く位置 |

---

## 主な実測結果

### Player A の強さ

全10ペアの自己対戦で、下位レベルはすべての上位レベルに負け越した（順序は単調）。

純Pythonの実効速度は約10万局面/秒。完全読みのコストは
残り12マス=0.6秒 / 14マス=4.4秒 / 16マス=33秒 / 18マス=148秒。
仕様の「最強＝残り20マスで完全読み」は1手10分規模になるため、
反復深化＋思考時間上限で頭打ちにしている（実際に読み切れるのは残り12〜14マスから）。

### Player B（VLM）

盤面の読み取り精度は、**各マス内に座標を描く**のと
**「石があるマスの座標を列挙」させる**形式に変えたことで大きく改善した。

| 指標 | 変更前 | 変更後 |
|---|---|---|
| マス単位の読み取り正答率 | 35.9% | **74.7%** |
| 転写の JSON 成功率 | 33% | **100%** |

「VLM 自身の手が採用された割合」（＝ランダムフォールバックに落ちなかった割合）:

| 設定 | 採用率 | 平均問い合わせ | 平均秒 |
|---|---|---|---|
| 初期実装（リトライ3回） | 17% | 2.8 | 2.9 |
| ＋ フェンス禁止・リトライ6回・温度スケジュール | 50〜62% | 4.4 | 6.8 |
| ＋ 合法手を画像で開示 | **88%** | 2.0 | 2.4 |

実対局（Player A 中級者と60手）では 24% → **61%**。
ただし合法手を選べるようになっただけで、**強さには結びついていない**
（ほぼ最初に見つけた印を選ぶ）。

---

## VLM に関する既知の問題

llama.cpp b10364 + Nemotron 3 Nano Omni の組み合わせに固有の問題。
詳しい再現手順と切り分けは [`TECHNICALJ.md`](./TECHNICALJ.md#5-llamacpp--nemotron-3-の落とし穴) を参照。

1. **長いプロンプトを1回投げると llama-server が「以後ずっと空応答」になる。**
   プロセス再起動でしか復旧しない（`cache_prompt: false`・スロット消去・
   `--parallel 1` はいずれも**復旧手段としては**無効）。そのためプロンプトは
   短い日本語に固定し、検知したら自動で再起動する。実対局1局で10回発動することもある。
2. **`--parallel 1` は必須**（上の 1 とは別の現象）。既定の `n_slots=4` /
   `kv_unified=true` だと、マルチモーダル要求の出力が静かに壊れて JSON 以外の
   文字列が返るようになり、初回パース成功率が 100% → 12〜25% まで落ちる。
   単一スロットにすると再現しない。8局面 × 3回の実測:

   | 設定 | 採用率 | 初回パース | 形式エラー |
   |---|---|---|---|
   | 既定 (`n_slots=4`) | 38% / 0% / 0% | 75% / 12% / 25% | 14 / 22 / 17 |
   | `--parallel 1` | 38% / 25% / 62% | 50% / 100% / 100% | 12 / 1 / 1 |

   同じバグは Muse Glimmer 30B のマルチモーダル評価でも踏んでいる（llama.cpp
   10364 / HIP）。上流には未報告。
3. **`--reasoning off` は必須。** `--reasoning-format` は既定（auto）のままにする。
4. **`response_format` の JSON スキーマ指定は使えない**（`Failed to initialize samplers`）。
   スキーマ無しの `{"type": "json_object"}` は動作する。
5. **リトライは temperature を上げないと無意味。** 同じ温度だとモデルは
   一字一句同じ答えを返す。
6. **プロンプトを変えたら必ず `scripts/vlm_bench.py` で再測定すること。**
   少し変えるだけで空応答固定に落ちやすくなる。

GPU も llama.cpp ビルドも正常であることは確認済み（同じ GPU で LLaVA-NPU は
問題なく動作し、別モデルも正常）。

---

## 対局ログ（確定事項6）

`logs/games/<日時>/` に1対局1ディレクトリで保存し、**直近10対局分のみ**残す。

```
logs/games/20260812-142530-123456-a1b2/
  game.json      棋譜・Player Aの探索内容・VLMの応答とリトライ・フォールバック発動
  turn-003.png   その手で VLM が実際に見た画像
```

## ライセンス

本プロジェクトのコードは [Apache License 2.0](./LICENSE) で提供します。
外部依存ライブラリおよびモデルの重みには、それぞれのライセンスが適用されます。
