"""Phase 3: スクショ → Nemotron 3 パイプラインの単体テスト（盤面読み取り精度の検証）。

    # 事前に2つ起動しておく
    .venv/bin/python -m uvicorn server.app:app --port 8000
    ./scripts/start_vlm.sh --daemon

    .venv/bin/python -m scripts.vlm_probe --positions 6

やること:

1. 対局のいろいろな段階の局面を作る
2. 固定局面表示モード（``/?board=...&hints=0``）で描画し、Playwright で
   ``#board-capture`` だけを撮る
3. その画像を Nemotron 3 に渡して
   a. 盤面を転写させる → 正解と1マスずつ突き合わせて読み取り精度を出す
   b. 着手を選ばせる → 厳密 JSON でパースできるか・合法手かを見る
4. 画像・生応答・集計を ``logs/vlm_probe/`` に保存する

VLM には合法手一覧を渡さない（仕様 4.3）。ハイライトも消してある。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from pathlib import Path

from server.bitboard import Board
from server.capture import BoardCapture, CaptureConfig
from server.vlm import VlmClient, VlmConfig

LOG_DIR = Path(__file__).resolve().parent.parent / "logs" / "vlm_probe"


def sample_positions(count: int, seed: int = 2026) -> list[Board]:
    """序盤〜終盤まで散らした局面を作る。"""
    rng = random.Random(seed)
    out: list[Board] = []
    # 石数が少ない序盤と、埋まってきた中終盤の両方を含める（仕様 8 のリスク確認）
    targets = [4, 10, 18, 28, 40, 52]
    for i in range(count):
        plies = targets[i % len(targets)]
        board = Board()
        for _ in range(plies):
            if board.is_game_over():
                break
            board.play(rng.choice(board.legal_moves()))
        out.append(board)
    return out


def cell_accuracy(truth: str, guess: str) -> tuple[int, list[str]]:
    """一致したマス数と、間違えたマスの一覧を返す。"""
    from server.bitboard import square_of

    correct = 0
    wrong = []
    for i, (t, g) in enumerate(zip(truth, guess)):
        if t == g:
            correct += 1
        else:
            wrong.append(f"{square_of(i)}:{t}->{g}")
    return correct, wrong


async def probe(args) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    client = VlmClient(VlmConfig(base_url=args.vlm_url))
    if not await client.health():
        print(f"ERROR: llama-server に繋がりません: {args.vlm_url}\n"
              f"       ./scripts/start_vlm.sh --daemon で起動してください。")
        await client.aclose()
        return 2

    positions = sample_positions(args.positions, seed=args.seed)
    results = []
    config = CaptureConfig(url=args.game_url, device_scale_factor=args.scale)
    async with BoardCapture(config) as capture:
        for i, board in enumerate(positions, start=1):
            truth = board.to_string()
            turn = board.turn
            png = await capture.screenshot_position(truth, turn)
            (LOG_DIR / f"pos{i:02d}.png").write_bytes(png)

            started = time.perf_counter()
            guess, raw_board, board_error = await client.ask_board(png)
            read_seconds = time.perf_counter() - started

            correct, wrong = (0, []) if guess is None else cell_accuracy(truth, guess)
            entry = {
                "index": i,
                "empties": board.empty_count(),
                "turn": turn,
                "truth": truth,
                "board_guess": guess,
                "board_raw": raw_board,
                "board_error": board_error,
                "cells_correct": correct,
                "wrong_cells": wrong,
                "read_seconds": round(read_seconds, 1),
            }

            if not args.read_only:
                started = time.perf_counter()
                reply = await client.ask_move(png, turn)
                entry["move_raw"] = reply.raw
                entry["move"] = reply.move
                entry["move_error"] = reply.error
                entry["move_legal"] = (
                    reply.move in board.legal_moves() if reply.move else False
                )
                entry["move_seconds"] = round(time.perf_counter() - started, 1)

            results.append(entry)
            legal_note = ""
            if not args.read_only:
                legal_note = (f"  着手 {entry['move'] or '—'}"
                              f" {'合法' if entry['move_legal'] else '不正'}")
            print(f"[{i}/{len(positions)}] 空き{board.empty_count():>2} "
                  f"読み取り {correct}/64 ({correct / 64:.0%}){legal_note}"
                  f"  {read_seconds:.0f}s")
            if board_error:
                print(f"      転写パース失敗: {board_error} / raw={raw_board[:120]!r}")

    await client.aclose()

    total_cells = 64 * len(results)
    total_correct = sum(r["cells_correct"] for r in results)
    parsed = sum(1 for r in results if r["board_guess"] is not None)
    perfect = sum(1 for r in results if r["board_guess"] == r["truth"])
    summary = {
        "positions": len(results),
        "cell_accuracy": total_correct / total_cells if total_cells else 0.0,
        "board_parse_rate": parsed / len(results),
        "perfect_boards": perfect,
    }
    if not args.read_only:
        summary["move_parse_rate"] = sum(
            1 for r in results if r.get("move")) / len(results)
        summary["move_legal_rate"] = sum(
            1 for r in results if r.get("move_legal")) / len(results)

    out = LOG_DIR / "result.json"
    out.write_text(json.dumps({"summary": summary, "results": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 集計 ===")
    print(f"局面数            : {summary['positions']}")
    print(f"マス単位の正答率  : {summary['cell_accuracy']:.1%}")
    print(f"転写のJSON成功率  : {summary['board_parse_rate']:.0%}")
    print(f"完全一致した盤面  : {summary['perfect_boards']} / {summary['positions']}")
    if not args.read_only:
        print(f"着手のJSON成功率  : {summary['move_parse_rate']:.0%}")
        print(f"着手が合法だった率: {summary['move_legal_rate']:.0%}")
    print(f"\n詳細: {out}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--positions", type=int, default=6)
    ap.add_argument("--game-url", default="http://127.0.0.1:8000/")
    ap.add_argument("--vlm-url", default="http://127.0.0.1:8081")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--scale", type=float, default=2.0,
                    help="撮影時の表示倍率（盤面の解像度。誤読対策の検証用）")
    ap.add_argument("--read-only", action="store_true",
                    help="盤面転写だけを試し、着手は聞かない")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(probe(args)))


if __name__ == "__main__":
    main()
