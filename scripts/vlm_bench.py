"""Player B の「自力で合法手を出せた割合」を測る（Phase 4 のチューニング用）。

    .venv/bin/python -m scripts.vlm_bench --positions 12 --retries 3 6

実際の ``VlmPlayer`` をそのまま使い、いろいろな局面で1手を選ばせて
   * VLM 自身の手が採用された割合（＝ランダムフォールバックにならなかった割合）
   * 1手あたりの問い合わせ回数と所要時間
   * 却下理由の内訳（形式エラー / 非合法手）
を集計する。リトライ上限を複数指定すると、その比較表を出す。

ゲームサーバ（既定 :8000）と llama-server（既定 :9931）を先に起動しておくこと。
"""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import Counter
from pathlib import Path

from server.bitboard import Board
from server.capture import BoardCapture, CaptureConfig
from server.vlm import VlmClient, VlmConfig
from server.vlm_player import VlmPlayer


def sample_positions(count: int, seed: int) -> list[Board]:
    """序盤〜終盤に散らした局面を作る。"""
    rng = random.Random(seed)
    boards = []
    for i in range(count):
        plies = 4 + (i * 50) // max(count - 1, 1)  # 4手目〜54手目あたりまで
        board = Board()
        for _ in range(plies):
            if board.is_game_over():
                break
            board.play(rng.choice(board.legal_moves()))
        if not board.is_game_over():
            boards.append(board)
    return boards


class StaticCapture:
    """任意の局面を固定局面表示モードで撮る（対局中のページを待たない）。

    ``VlmPlayer`` からは通常の ``BoardCapture`` と同じに見える。
    """

    def __init__(self, capture: BoardCapture) -> None:
        self.capture = capture
        self.turn = "black"
        self.legal: list[str] = []

    @property
    def config(self):
        return self.capture.config

    async def screenshot(self, board: str | None = None) -> bytes:
        return await self.capture.screenshot_position(board, self.turn, self.legal)


async def run_config(boards, client, capture, retries: int, seed: int,
                     disclose: bool = False) -> dict:
    player = VlmPlayer(capture, client, max_retries=retries,
                       rng=random.Random(seed), disclose_legal_moves=disclose)
    accepted = 0
    tries = 0
    seconds = 0.0
    first_ok = 0          # 1回目から厳密JSONとしてパースできた
    reasons: Counter = Counter()
    for board in boards:
        capture.turn = board.turn
        capture.legal = board.legal_moves()
        turn = await player.choose_move(board)
        tries += len(turn.attempts)
        seconds += turn.seconds
        if not turn.fallback:
            accepted += 1
        if turn.attempts and turn.attempts[0].move is not None:
            first_ok += 1
        for a in turn.attempts:
            if a.rejected is None:
                reasons["採用"] += 1
            elif a.move is None:
                reasons["形式エラー"] += 1
            else:
                reasons["非合法手"] += 1
    n = len(boards)
    return {
        "retries": retries,
        "accepted": accepted / n,
        "first_parse": first_ok / n,
        "avg_tries": tries / n,
        "avg_seconds": seconds / n,
        "reasons": reasons,
    }


async def main_async(args) -> int:
    boards = sample_positions(args.positions, args.seed)
    restart = None if args.no_restart else [
        str(Path(__file__).resolve().parent / "start_vlm.sh"), "--daemon"]
    client = VlmClient(VlmConfig(base_url=args.vlm_url, restart_command=restart))
    if not await client.health():
        print(f"ERROR: llama-server に繋がりません: {args.vlm_url}")
        await client.aclose()
        return 2

    results = []
    async with BoardCapture(CaptureConfig(url=args.game_url)) as browser:
        capture = StaticCapture(browser)
        for retries in args.retries:
            for disclose in ([False, True] if args.compare_disclose
                             else [args.disclose]):
                r = await run_config(boards, client, capture, retries, args.seed,
                                     disclose)
                r["disclose"] = disclose
                results.append(r)
                tag = "合法手あり" if disclose else "合法手なし"
                print(f"リトライ{retries} / {tag}: VLM の手が採用 {r['accepted']:.0%}  "
                      f"(初回パース {r['first_parse']:.0%}, "
                      f"平均 {r['avg_tries']:.1f}回 / {r['avg_seconds']:.1f}秒)")
    await client.aclose()

    print(f"\n=== 局面数 {len(boards)} ===")
    print(f"{'リトライ':<8}{'合法手開示':<12}{'採用率':>8}{'初回パース':>10}"
          f"{'平均問い合わせ':>14}{'平均秒':>8}   却下内訳")
    for r in results:
        breakdown = " / ".join(f"{k}{v}" for k, v in r["reasons"].most_common())
        tag = "あり" if r["disclose"] else "なし"
        print(f"{r['retries']:<8}{tag:<12}{r['accepted']:>8.0%}{r['first_parse']:>10.0%}"
              f"{r['avg_tries']:>14.1f}{r['avg_seconds']:>8.1f}   {breakdown}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--positions", type=int, default=12)
    ap.add_argument("--retries", type=int, nargs="+", default=[3])
    ap.add_argument("--game-url", default="http://127.0.0.1:8000/")
    ap.add_argument("--vlm-url", default="http://127.0.0.1:9931")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--disclose", action="store_true",
                    help="合法手一覧をプロンプトで開示する（仕様 4.3 の前提を外す）")
    ap.add_argument("--compare-disclose", action="store_true",
                    help="開示あり/なしの両方を測って比較する")
    ap.add_argument("--no-restart", action="store_true",
                    help="空応答固定を検知しても llama-server を再起動しない")
    args = ap.parse_args()
    raise SystemExit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
