# Technical details

This document explains how the design in
[`reversi_vlm_spec_v2.md`](./reversi_vlm_spec_v2.md) was implemented, why each
choice was made, and the pitfalls found along the way. For setup instructions see
[`README.md`](./README.md). 日本語版は [`TECHNICALJ.md`](./TECHNICALJ.md).

---

## 1. Process layout

```
┌──────────────────────────────────────────────────────────┐
│ Game server  (FastAPI + uvicorn, :8000)                   │
│                                                            │
│  server/bitboard.py    rules engine (moves, flips, endings) │
│  server/engine.py      Player A: iterative deepening + αβ    │
│  server/vlm_player.py  Player B: capture → ask → verify      │
│  server/logbook.py     game logs (last 10, rotated)          │
│  server/app.py         WebSocket broadcast, turn driver      │
└───────┬──────────────────────┬─────────────────┬──────────┘
        │ WebSocket            │ Playwright      │ HTTP
        │ (board state)        │ (element shot)  │ (image + prompt)
        ▼                      ▼                 ▼
┌───────────────┐   ┌────────────────────┐   ┌──────────────────┐
│ Chrome        │   │ Chromium           │   │ llama-server     │
│ (human view)  │   │ (headless capture) │   │ Nemotron 3 :8081 │
└───────────────┘   └────────────────────┘   └──────────────────┘
```

**The capture browser is separate from the human's.** What Player B sees differs
from the human view (legal-move highlights, in-cell coordinates), so the same
page is opened in a second instance and switched with URL parameters
(see [section 6](#6-rendering-and-the-vlm-capture-mode)). It is created lazily,
once, when a game that uses the VLM starts (`Hub.vlm_player()`).

Player A's search is CPU-bound and runs in `asyncio.to_thread`. Without that the
WebSocket broadcast stalls during a search and even the "thinking" indicator
never appears.

---

## 2. Rules engine (`server/bitboard.py`)

### 2.1 Representation

The board is two 64-bit integers `(black, white)`. Bit position is
`index = row * 8 + col`, with `col` 0..7 = A..H and `row` 0..7 = 1..8, so bit0 is
A1 (top left) and bit63 is H8 (bottom right).

Python ints are arbitrary precision, so every left shift must be masked back with
`& 0xFFFF_FFFF_FFFF_FFFF`. Forgetting the mask breaks the board silently: a disc
shifted off the edge comes back on the next shift. All shifts go through helpers
for that reason.

### 2.2 Move generation — reference and unrolled

There are two implementations: a readable reference (`legal_moves_bb_ref` /
`flips_bb_ref`) and the unrolled version used by the search (`legal_moves_bb` /
`flips_bb`).

The reference loops over eight directions, masking after each shift. The unrolled
version instead **strips the edge files/ranks from the opponent mask up front**,
which removes the need for per-shift wrap protection and lets all eight
directions be written as branch-free straight-line code.

```python
_M_H = 0x7E7E7E7E7E7E7E7E  # horizontal: drop files A and H
_M_V = 0x00FFFFFFFFFFFF00  # vertical:   drop ranks 1 and 8
_M_D = 0x007E7E7E7E7E7E00  # diagonal:   drop the border
```

Nothing is lost, because **flipped discs never sit on the edge** — the bracketing
disc would have to be off the board. A disc on file A can never be flipped
horizontally. A *move* onto file A is still found, by the opposite direction
(`>>1`).

`tests/test_fastpath.py` proves the two agree: legal moves are compared over 400
realistic positions taken from random games, and flips are compared over 200
positions × **every empty square**. A single wrong mask breaks only the edges, so
positions that straddle edges and corners are also tested explicitly.

### 2.3 Passing and game end

`Board.play()` hands the turn to the opponent, then hands it straight back if the
opponent has no legal move (a pass). If neither side can move the game is over.
Keeping this inside `play()` means callers — engine, VLM, UI — never deal with
passes themselves.

### 2.4 Verification

**perft** from the initial position matches the published values.

| Depth | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| Leaf nodes | 4 | 12 | 56 | 244 | 1396 | 8200 | 55092 |

perft runs through the unrolled code, so passing it is also evidence for the fast
path.

---

## 3. Player A: the search engine

### 3.1 Evaluation (`server/evaluation.py`)

Every function is `f(player, opponent, empties) -> int` and returns a score
**from the side to move's point of view**. Values stay within roughly ±2000 so
they never collide with terminal scores (disc difference × 10000).

| Function | Content | Used by |
|---|---|---|
| `disc_diff` | disc count only | beginner |
| `disc_mobility` | discs + legal-move count × 10 | intermediate |
| `positional` | positional table + mobility×15 + stability×30 | advanced |
| `advanced` | the above + potential mobility, edge stability, parity | champion / strongest |

The **positional term is an 8×256 lookup table**, several times faster than
walking bits one at a time.

```python
_POS = tuple(tuple(sum(WEIGHTS[row*8+col] for col in range(8) if byte >> col & 1)
                   for byte in range(256)) for row in range(8))
```

**Stability is an edge/corner approximation**: on a given edge, if the whole line
is full then all of your discs there are stable; otherwise the run of your discs
anchored at an end (a corner) is stable. Folding a file into a byte uses the
multiply-gather trick:

```python
def file_byte(bb, file_mask, shift):
    return ((((bb & file_mask) >> shift) * 0x0102040810204080) & FULL) >> 56
```

Corners belong to two edges and are therefore counted twice, which pushes the
engine towards taking corners — a bias worth keeping.

### 3.2 Search (`server/engine.py`)

negamax + αβ, with:

- **iterative deepening** — deepen one ply at a time, abort on the time limit
  (`_TimeUp`) and use the last completed iteration;
- **a transposition table** keyed on `(player, opponent)` holding
  `(depth, flag, score, best move)`, cleared past 400k entries;
- **move ordering** — at depth ≥ 5 all children are expanded and sorted by the
  opponent's mobility after the move; at shallower depths only the positional
  table and the TT move are used and **applying the move is deferred**;
- **exact endgame** — when empties are at or below the level's threshold, search
  to `depth = empties`, which reaches the end of the game.

Deferring the move application mattered. Expanding all children up front meant
profiling showed **4.3 `flips_bb` calls per node** — every child cut off by β was
applied for nothing. Deferring plus the unrolled move generator took the engine
from about 50k to roughly **100k positions/second**.

### 3.3 The five levels (`server/levels.py`)

| Level | Depth | Evaluation | Noise | Exact from | Time limit |
|---|---|---|---|---|---|
| 初心者 (beginner) | 1 | `disc_diff` | 30% | — | — |
| 中級者 (intermediate) | 4 | `disc_mobility` | — | 8 empties | 3 s |
| 上級者 (advanced) | 7 | `positional` | — | 12 empties | 4 s |
| 世界チャンピオン (champion) | 11 | `advanced` | — | 16 empties | 6 s |
| 最強 (strongest) | 18 | `advanced` | — | 20 empties | 20 s |

`depth` and `exact_empties` are **targets**: iterative deepening plus the time
limit cap them, so ambitious thresholds cannot make thinking time explode.

### 3.4 Measurements

**Cost of an exact endgame solve** (pure Python):

| Empty squares | 12 | 14 | 16 | 18 |
|---|---|---|---|---|
| Mean time | 0.6 s | 4.4 s | 33 s | 148 s |
| Mean nodes | 75k | 511k | 3.9M | 17.6M |

The spec's "strongest = exact from 20 empty squares" would be about ten minutes
per move, so it is out of reach; exact play in practice starts at **12–14 empty
squares**. Mid-game depths are reported by `scripts/bench.py` (champion reaches
depth 8 in the middlegame and 11 in the opening within its 6 s budget).

**Self-play** (`scripts/selfplay.py`, all 10 pairs, 12 games each, 0.3 s limit):
every level lost the match to every stronger level — the ordering is monotonic.

```
beginner vs intermediate   8.3%    advanced vs champion   33.3%
intermediate vs advanced   0.0%    advanced vs strongest  25.0%
beginner/intermediate vs higher 0.0%   champion vs strongest 33.3%
```

Deterministic engines would otherwise replay the same game, so positions are
spread out with a few random opening plies, colour swapping, and a shuffle among
equal-scoring root moves.

---

## 4. Player B: the VLM agent

### 4.1 One move (`server/vlm_player.py`)

```
board updates
  → Playwright screenshots #board-capture (highlights off by default)
  → image + short Japanese prompt to llama-server
  → parse as strict JSON
  → the game server checks legality
      legal          → played
      illegal/unparsed → re-prompt with the reason (up to 6 tries)
      out of tries   → random legal move (fallback)
```

A retry says only **why the previous answer was rejected**; it never reveals a
correct candidate. Rejected squares accumulate but are trimmed to the **last
four** — longer notes lengthen the prompt and break the output format (section 5).

### 4.2 Capture (`server/capture.py`)

As the spec concludes, this uses Playwright's element screenshot rather than an
OS-level tool, so it does not depend on X11/Wayland differences.

The capture page stays open for the whole game (reopening per move would pay the
startup cost every time). To avoid photographing a **stale frame**, `web/app.js`
writes the rendered position into `document.body.dataset.board` and the capture
side waits until it matches the position it wants.

Screenshots are taken at `device_scale_factor = 2.0` (a 568 px board becomes a
1136 px PNG), addressing the resolution risk called out in the spec.

### 4.3 Parsing (`server/vlm.py`)

Only **strict JSON** is accepted: `json.loads()` must succeed, the result must be
an object, and `move` must be a string naming a square between A1 and H8.
Any surrounding prose or code fence is a parse error and feeds the retry loop.

llama.cpp's JSON mode (`response_format: {"type": "json_object"}`) is used as
well; without it the model wraps answers in ```json fences. Schema-constrained
output is **not** available in this build (section 5).

### 4.4 Tuning, measured (`scripts/vlm_bench.py`)

Fraction of moves where Player B's own answer was used, over the same 16
positions:

| Configuration | First parse | Accepted | Requests | Seconds |
|---|---|---|---|---|
| Initial (3 retries) | 0% | 17% | 2.8 | 2.9 |
| + "no code fence" in the base prompt | 100% | 17% | 2.8 | 2.9 |
| + 6 retries, temperature schedule, cumulative rejections | 100% | 50–62% | 4.4 | 6.8 |
| + **legal moves disclosed in the image** | 100% | **88%** | 2.0 | 2.4 |

In order of impact:

1. **Put "do not add ```" in the base prompt.** Breaking down a real game log,
   **65%** of all rejections were code-fence format errors — chances thrown away
   before Reversi ability even mattered.
2. **Raise the retry limit from 3 to 6.** The spec says "e.g. 3", so this is a
   tunable. Going to 10 does not help further.
3. **Raise the temperature per retry** (0.1 → 0.4 → 0.6 → 0.7, then flat). At a
   fixed temperature the model repeats itself byte for byte, which made retries
   useless. Above ~0.9 the output format degrades and half the rejections become
   format errors again.
4. **Name the rejected squares cumulatively** (last four only).

### 4.5 Disclosing legal moves (dropping the spec's constraint)

A side-panel toggle keeps the **legal-move markers (yellow rings) in the captured
image**. In a real game that lifts Player B's own-move rate from 24% to **61%**.

Disclosure must happen **in the image only** — do not touch the prompt. Measured
over 4 positions:

| Method | Result |
|---|---|
| Base prompt + unmarked image | legal 1/4 |
| **Base prompt + marked image** | **legal 3/4** |
| Adding "pick a marked square" to the prompt | parsed 0/4 (fences return) |
| Listing candidate squares as text | empty responses; llama-server breaks |

The model uses the markers without being told about them, but editing the prompt
breaks it.

---

## 5. llama.cpp + Nemotron 3 pitfalls

Environment: llama.cpp b10364,
`NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-Q4_K_XL` plus `mmproj-F16`.

### 5.1 The stuck "empty response" state

Given a long prompt — English especially — the model opens `<think>` and **none
of the tokens generated inside it turn into text**, until `max_tokens` is hit
(`content=''`, `finish_reason=length`). Streaming shows exactly one content
delta, `<think>`, and nothing after it.

The real problem: **once that happens every later request returns empty**, image
or not, chat or raw `/completion`. None of these helped:

- `cache_prompt: false`
- `POST /slots/{id}?action=erase` (even started with `--slot-save-path`)
- sending a different image, or `--parallel 1` for a single slot

> Note: `--parallel 1` is listed as ineffective here only **as a way to recover a
> server that is already stuck** in the empty-response state. It does have a
> separate, measured effect on output corruption during normal operation, so
> `scripts/start_vlm.sh` always passes it (see README.md, "Known issues with the
> VLM", item 2).

**Reproduction** (deterministic):

```
1. restart llama-server
2. ask about an image with a short Japanese prompt → valid JSON comes back
3. ask about an image with a long English prompt  → empty (finish_reason=length)
4. repeat step 2 → still empty, forever
```

The GPU, the build and the mmproj are all fine:

| Test | Result |
|---|---|
| LLaVA-NPU's own settings and prompt | ✅ three Japanese captions in a row |
| A different model on the same GPU (llm-jp-4-8b) | ✅ fine |
| Nemotron on CPU (`-ngl 0`), text only | ✅ fine (~30 tok/s) |
| Nemotron + a long English prompt | ❌ empty, and stuck afterwards |

**Mitigation**: pin prompts to short Japanese (which is effectively what
LLaVA-NPU's Japanese captioning prompt does), leave headroom in `max_tokens`, and
restart automatically when it happens anyway (5.4).

### 5.2 `--reasoning off` is required; leave `--reasoning-format` alone

Without `--reasoning off` the chat template always opens `<think>` and you get
the empty response above. Setting `--reasoning-format none` leaves an empty
`<think></think>` at the head of `content`, which fails strict JSON parsing. The
default (auto) strips it and leaves pure JSON.

The chat template does support `/think` and `/no_think` toggles and an
`enable_thinking` kwarg, but neither prevented the empty-response state.

### 5.3 Schema-constrained output is unavailable

Both `{"type": "json_schema", ...}` and `{"type": "json_object", "schema": ...}`
return 400 `Failed to initialize samplers` (with `pattern`, `enum` or
`additionalProperties` alike). Schema-less `{"type": "json_object"}` works.

### 5.4 Automatic recovery

```python
async def is_degraded(self) -> bool:
    """One short text-only question (~0.3 s) tells us whether the server is stuck."""
```

On an empty answer the client confirms with `is_degraded()` and, if stuck, runs
`scripts/start_vlm.sh --daemon` and asks for the same move again from scratch
(at most once per move).

**`start_vlm.sh` stops any running llama-server first.** Without that the new
process cannot bind the port and exits, while `/health` keeps returning 200 from
the old, broken process — "recovered" while still broken. This cost one round of
misleading measurements.

A single 60-move game (28 Player B moves) triggered **10** restarts, which is how
often the state occurs in practice.

---

## 6. Rendering and the VLM capture mode

The board is SVG; the capture target is `#board-capture` (board, coordinate
labels and padding). URL parameters switch the presentation.

| Parameter | Purpose |
|---|---|
| `?hints=0` / `?hints=1` | Legal-move highlights. Player B gets 0 by default |
| `?cells=1` | Draw each square's coordinate inside it (capture mode) |
| `?board=<64 chars>&turn=black` | Fixed position, no WebSocket (accuracy testing) |
| `?moves=D3,C4` | Where markers go in fixed-position mode |

### 6.1 Why in-cell coordinates helped

VLMs are **bad at counting rows and columns**; with labels only around the edge
the model misplaces discs. Writing the coordinate inside every square removes the
counting. Because all squares are labelled uniformly, nothing leaks about which
squares are empty, so the spec's "no legal-move list" constraint still holds.

The transcription format changed at the same time, from an 8×8 grid to
**listing the squares that hold a disc**: grids drift out of alignment, whereas
a list can read the labels directly.

| Metric | Before | After |
|---|---|---|
| Per-square accuracy | 35.9% | **74.7%** |
| Transcription parsed as JSON | 33% | **100%** |

### 6.2 Contrast and disc size

Discs are `#080808` / `#fdfdfd` on a `#1f7a4d` board with 12 px of padding inside
the capture area. In coordinate-label mode the disc radius drops from 26 to 24 so
labels stay readable. Legal-move markers are drawn differently for the two
audiences: a subtle translucent dot for humans, a bright yellow ring for capture
(`cellLabelsOn` selects between them).

---

## 7. Game logs

One directory per game under `logs/games/<timestamp>/`, keeping only the **last
ten**.

```
logs/games/20260812-142530-123456-a1b2/
  game.json      the full record
  turn-003.png   the image Player B actually saw for that move
```

Besides the moves, `game.json` holds Player A's search stats (depth, whether it
solved exactly, nodes, seconds) and Player B's answers (every retry's raw output,
rejection reasons, fallbacks, whether legal moves were disclosed, and whether
llama-server had to be restarted).

Directory names include **microseconds**. Rotation deletes the oldest by name, so
names must sort in creation order; with only milliseconds, games started back to
back collided and the UUID suffix decided the order, leaving old games behind.

---

## 8. Measurement tools

| Command | What it measures |
|---|---|
| `python -m pytest -q` | 491 tests (perft, fast-path equivalence, passing, parsers, retries, log rotation) |
| `python -m scripts.bench` | effective depth, nodes and time per level |
| `python -m scripts.selfplay --games 12 --time-limit 0.3` | win rates and estimated Elo between levels |
| `python -m scripts.vlm_probe --positions 6` | how accurately the VLM reads the board |
| `python -m scripts.vlm_bench --positions 16 --retries 3 6` | how often the VLM's own move is used |

`vlm_bench --compare-disclose` measures with and without disclosure side by side.
**Re-measure after any prompt edit** — small changes make the stuck state much
more likely (section 5).

One caveat: measuring a new configuration against an already-broken llama-server
produces meaningless numbers. Restart the server between configurations.

---

## 9. Deviations from the specification

| Spec | Implementation | Reason |
|---|---|---|
| Strongest solves exactly from 20 empties | in practice 12–14 | 20 empties is ~10 minutes/move in pure Python; capped by iterative deepening and the time limit |
| Champion searches 10+ ply | ~8 in the middlegame | same, within its 6 s budget |
| Retry limit "e.g. 3" | 6 | measured 17% → 50–62% acceptance; the spec's number is an example |
| Never give the VLM the legal moves | default off, optional toggle | without it the real-game acceptance rate sits at 24%, so both modes are kept for comparison |

---

## 10. Open problems

- **Move quality.** Disclosure makes Player B play legal moves, but it mostly
  takes the first marker it sees; it is not playing well. Judging positions would
  need a stronger vision model, or a configuration where thinking actually works.
- **Fixing the stuck state properly.** Restarting is a workaround; a different
  llama.cpp build or quantisation is worth trying.
- **Search speed.** ~100k positions/second in pure Python. Widening the exact
  endgame would mean a C extension or batching the bit operations.
