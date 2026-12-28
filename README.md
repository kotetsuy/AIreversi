# AIreversi — a Reversi match between a search engine and a VLM

A demo where two local AIs play Reversi (Othello). **Player A** is a conventional
search engine; **Player B** is a VLM (Nemotron 3) that receives the board
**only as a screenshot**.

The specification is [`reversi_vlm_spec_v2.md`](./reversi_vlm_spec_v2.md) (Japanese);
design notes and measurements are in [`TECHNICAL.md`](./TECHNICAL.md).
日本語版は [`READMEJ.md`](./READMEJ.md).

> The point of the system is the constraint on Player B: like a human, it has to
> *look* at the board to work out the position and pick a move. By default it is
> never told the list of legal moves.

---

## Environment

- Ubuntu 26.04 / Ryzen AI MAX+ 395 (Radeon 8060S, gfx1151) / ROCm 10.2
- Python 3.12 (virtualenv via `uv`)
- llama.cpp (`~/llama.cpp/build/bin/llama-server`) plus the Nemotron 3 Nano Omni
  GGUF and its mmproj

## Setup

The llama-server endpoint defaults to `http://127.0.0.1:9931` (the game server
uses port 8000). Use a llama.cpp HIP build linked against the selected ROCm
version; rebuild it if needed. The launcher prefers `/opt/rocm/core-10.2`,
falling back to `/opt/rocm/core-10.0` and then `/opt/rocm`, and adds its `lib` directory
to `LD_LIBRARY_PATH`. Override `ROCM_PATH`, `LLAMA_BIN`, or
`HIP_VISIBLE_DEVICES` if your installation differs.

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
.venv/bin/playwright install chromium   # skip if it is already in ~/.cache/ms-playwright
```

## Running

```bash
./start_all.sh          # llama-server + game server + Chrome
./stop_all.sh           # stop everything
```

This creates a tmux session named `aireversi` with two windows (`vlm` for
llama-server, `serve` for the game server). Watch the logs with
`tmux attach -t aireversi` (`Ctrl-b 0` / `Ctrl-b 1` to switch, `Ctrl-b d` to detach).

| Option | Effect |
|---|---|
| `--no-vlm` | Do not start llama-server (no Player B) |
| `--no-browser` | Do not open Chrome |
| `--port 8100` | Change the game server's port |

To start the pieces yourself:

```bash
./scripts/start_vlm.sh --daemon    # the VLM (Player B) — skip if unused
.venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/> in Chrome, pick a mode and a strength for Player A,
then press 対局開始 (start game).

In modes that use Player B the server launches a second, headless Chromium
(Playwright) on the same page, screenshots the board from it and sends that image
to the VLM.

## The side panel

| Control | What it does |
|---|---|
| 対局モード (mode) | Player A vs Player B, human vs Player B, Player A vs Player A, … (7 modes) |
| Player A の強さ (strength) | Five-step slider. Changeable **only before a game starts** |
| ウエイト (wait) | Delays Player A's move by one second for watchability. Player B is exempt |
| 合法手を Player B に伝える | Draws legal-move markers into the captured image (drops the spec's constraint) |
| 合法手を表示 (hints) | Highlights for the human viewer; unrelated to what Player B sees |
| Player A の思考 | Search depth, whether the endgame was solved exactly, nodes searched |
| Player B の応答 | The move it chose, every rejected answer with its reason, fallbacks |

## Tests and measurements

```bash
.venv/bin/python -m pytest -q                                      # 491 tests
.venv/bin/python -m scripts.bench                                  # effective search depth per level
.venv/bin/python -m scripts.selfplay --games 12 --time-limit 0.3   # strength ordering
.venv/bin/python -m scripts.vlm_probe --positions 6                # how well the VLM reads the board
.venv/bin/python -m scripts.vlm_bench --positions 16 --retries 3 6 # how often the VLM's own move is used
```

The rules engine is checked against the known **perft** values from the initial
position (depth 1–7 = 4 / 12 / 56 / 244 / 1396 / 8200 / 55092). The search hot
path is compared exhaustively against a readable reference implementation over
random positions.

---

## Status

| Phase | Content | State |
|---|---|---|
| 1 | Rules engine + board UI | ✅ |
| 2 | Five strength levels for Player A | ✅ |
| 3 | Screenshot → Nemotron 3 pipeline, board-reading accuracy | ✅ |
| 4 | Legality check + retries + random-legal fallback | ✅ |
| 5 | Side panel (counts, wait toggle, strength slider) | ✅ |
| 6 | Game logs (last 10 games, rotated) | ✅ |

## Layout

```
server/
  bitboard.py    rules engine (2x64bit, move generation, flips, pass/end detection)
  evaluation.py  evaluation functions (discs / mobility / positional + stability / advanced)
  levels.py      the five strength levels
  engine.py      Player A (iterative deepening negamax + αβ + TT + exact endgame)
  vlm.py         Player B's llama-server client (strict JSON parsing, auto-recovery)
  capture.py     board screenshots via Playwright
  vlm_player.py  one Player B move (capture → ask → validate → retry → fallback)
  logbook.py     game logs with 10-game rotation
  game.py        match progression
  app.py         FastAPI + WebSocket server
web/             board (SVG) and side panel
scripts/         bench / selfplay / vlm_probe / vlm_bench / start_vlm.sh
```

### Board coordinates

bit index = `row * 8 + col` (col 0..7 = A..H, row 0..7 = 1..8), so bit0 = A1
(top left) and bit63 = H8 (bottom right). The initial position has black on
D5/E4 and white on D4/E5. The `board` field sent over WebSocket is 64 characters
(`B` / `W` / `.`) in A1→H8 order.

### Display modes (URL parameters)

| Parameter | Purpose |
|---|---|
| `?hints=0` / `?hints=1` | Legal-move highlights. Player B gets 0 by default |
| `?cells=1` | Draw each square's coordinate (A1–H8) inside it — for VLM capture |
| `?board=<64 chars>&turn=black` | Render a fixed position (for accuracy testing) |
| `?moves=D3,C4` | Where to draw legal-move markers in fixed-position mode |

---

## Headline measurements

### Player A

In a full round robin (all 10 pairs), every level lost the match to every
stronger level: the ordering is monotonic.

Pure Python runs at roughly 100k positions/second. Solving the endgame exactly
costs 0.6 s with 12 empty squares, 4.4 s with 14, 33 s with 16 and 148 s with 18.
The spec's "strongest = solve exactly from 20 empty squares" would take about ten
minutes per move, so iterative deepening plus a time limit caps it in practice —
exact solutions start at around 12–14 empty squares.

### Player B (the VLM)

Board-reading accuracy improved substantially once each square carried its own
coordinate label and the transcription format changed from an 8×8 grid to
"list the squares that hold a disc".

| Metric | Before | After |
|---|---|---|
| Per-square accuracy | 35.9% | **74.7%** |
| Transcription parsed as JSON | 33% | **100%** |

How often Player B's *own* move is used (i.e. no random fallback):

| Configuration | Accepted | Requests/move | Seconds/move |
|---|---|---|---|
| Initial implementation (3 retries) | 17% | 2.8 | 2.9 |
| + no-code-fence instruction, 6 retries, temperature schedule | 50–62% | 4.4 | 6.8 |
| + legal moves disclosed in the image | **88%** | 2.0 | 2.4 |

In a real 60-move game against Player A (intermediate) this went from 24% to
**61%**. Note that this only makes Player B play *legal* moves — it does not make
it play *well*; it mostly picks the first marker it finds.

---

## Known issues with the VLM

These are specific to llama.cpp b10364 combined with Nemotron 3 Nano Omni.
Reproduction steps and the full analysis are in
[`TECHNICAL.md`](./TECHNICAL.md#5-llamacpp--nemotron-3-pitfalls).

1. **One long prompt puts llama-server into a state where every later response is
   empty.** Only restarting the process recovers it (`cache_prompt: false`,
   erasing slots and `--parallel 1` all fail *as a way out of this state*).
   Prompts are therefore pinned to short Japanese, and the client restarts the
   server automatically when it detects the state — which can happen ten times in
   a single game.
2. **`--parallel 1` is required** — a different problem from 1. With the default
   `n_slots=4` / `kv_unified=true`, multimodal output is silently corrupted and
   the model starts returning non-JSON text: the first-shot parse rate drops from
   100% to 12–25%. A single slot does not reproduce it. Measured over 8 positions
   × 3 runs:

   | Setting | Adopted | First-shot parse | Format errors |
   |---|---|---|---|
   | default (`n_slots=4`) | 38% / 0% / 0% | 75% / 12% / 25% | 14 / 22 / 17 |
   | `--parallel 1` | 38% / 25% / 62% | 50% / 100% / 100% | 12 / 1 / 1 |

   The same bug was hit while evaluating Muse Glimmer 30B in multimodal mode
   (llama.cpp 10364 / HIP). Not yet reported upstream.
3. **`--reasoning off` is required**; leave `--reasoning-format` at its default.
4. **JSON-schema `response_format` does not work** (`Failed to initialize
   samplers`). Schema-less `{"type": "json_object"}` does.
5. **Retries are pointless unless the temperature is raised** — at a fixed
   temperature the model returns a byte-identical answer.
6. **Re-measure with `scripts/vlm_bench.py` after touching the prompt.** Small
   edits make the empty-response state much more likely.

The GPU and the llama.cpp build are fine: LLaVA-NPU runs correctly on the same
GPU with the same model, and other models work as expected.

---

## Game logs

Each game gets a directory under `logs/games/<timestamp>/`, and only the **last
ten games** are kept.

```
logs/games/20260812-142530-123456-a1b2/
  game.json      moves, Player A's search stats, Player B's answers, retries, fallbacks
  turn-003.png   the image Player B actually saw for that move
```

## License

This project's code is licensed under the [Apache License 2.0](./LICENSE).
External dependencies and model weights remain under their respective licenses.
