"""自己対戦でレベル間の強さを確認する（Phase 2 の受け入れ確認）。

    .venv/bin/python -m scripts.selfplay --games 12 --time-limit 0.3

隣り合うレベル同士（既定）または総当たりで対戦させ、勝率と推定Eloを出す。
思考時間の上限は ``--time-limit`` で上書きできる。実運用の上限（最大20秒）の
まま回すと1マッチに数時間かかるため、確認時は 0.2〜1.0 秒程度に落として
「相対的な強さの順序」を見る。

各対局は
  - ランダムな初手数手（``--opening``）で局面を散らす
  - 先手・後手を入れ替えて2局1組で行う
ことで、決定的なエンジン同士でも同じ棋譜の繰り返しにならないようにしている。
"""

from __future__ import annotations

import argparse
import itertools
import math
import random
import time
from dataclasses import replace

from server.bitboard import BLACK, WHITE, Board
from server.engine import SearchEngine
from server.levels import LEVELS, Level, get_level


def play_game(black: SearchEngine, white: SearchEngine, opening_plies: int,
              seed: int) -> tuple[str, dict[str, int]]:
    """1局を打ち切り、``(勝者, 石数)`` を返す。勝者は ``"draw"`` もありうる。"""
    rng = random.Random(seed)
    board = Board()
    for _ in range(opening_plies):
        if board.is_game_over():
            break
        board.play(rng.choice(board.legal_moves()))
    while not board.is_game_over():
        engine = black if board.turn == BLACK else white
        move = engine.choose_move(board)
        if move is None:  # 念のため（Board 側でパス処理済みのはず）
            break
        board.play(move)
    return board.winner() or "draw", board.counts()


def elo_diff(score: float) -> float:
    """得点率（勝1・分0.5）から Elo 差を推定する。"""
    score = min(max(score, 0.01), 0.99)
    return -400.0 * math.log10(1.0 / score - 1.0)


def match(a: Level, b: Level, games: int, opening: int, seed: int) -> dict:
    """``a`` から見た成績を返す。色を入れ替えながら ``games`` 局打つ。"""
    wins = losses = draws = 0
    started = time.perf_counter()
    for i in range(games):
        rng_a = random.Random(seed * 1000 + i)
        rng_b = random.Random(seed * 1000 + i + 500)
        ea, eb = SearchEngine(a, rng=rng_a), SearchEngine(b, rng=rng_b)
        a_is_black = i % 2 == 0
        black, white = (ea, eb) if a_is_black else (eb, ea)
        winner, _ = play_game(black, white, opening, seed=seed * 7919 + i)
        a_color = BLACK if a_is_black else WHITE
        if winner == "draw":
            draws += 1
        elif winner == a_color:
            wins += 1
        else:
            losses += 1
    score = (wins + draws * 0.5) / games
    return {
        "a": a.name, "b": b.name,
        "wins": wins, "losses": losses, "draws": draws,
        "score": score, "elo": elo_diff(score),
        "seconds": time.perf_counter() - started,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--games", type=int, default=12, help="1マッチの対局数（偶数推奨）")
    ap.add_argument("--opening", type=int, default=4, help="ランダムに進める初手数")
    ap.add_argument("--time-limit", type=float, default=0.3,
                    help="1手あたりの思考時間上限（秒）で全レベルを上書き")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--all-pairs", action="store_true",
                    help="隣接ペアだけでなく総当たりで対戦させる")
    ap.add_argument("--levels", nargs="*", default=None,
                    help="対象レベルのキー（既定: 全5段階）")
    args = ap.parse_args()

    levels = [get_level(k) for k in args.levels] if args.levels else list(LEVELS)
    if args.time_limit > 0:
        levels = [replace(lv, time_limit=args.time_limit) for lv in levels]

    pairs = (list(itertools.combinations(levels, 2)) if args.all_pairs
             else list(zip(levels, levels[1:])))

    print(f"自己対戦: {args.games} 局/ペア, 初手ランダム {args.opening} 手, "
          f"思考時間上限 {args.time_limit} 秒")
    print(f"{'対戦':<34}{'勝':>4}{'敗':>4}{'分':>4}{'得点率':>9}{'Elo差':>9}{'秒':>8}")
    print("-" * 72)
    results = []
    for a, b in pairs:
        r = match(a, b, args.games, args.opening, args.seed)
        results.append(r)
        print(f"{r['a'] + ' vs ' + r['b']:<34}{r['wins']:>4}{r['losses']:>4}"
              f"{r['draws']:>4}{r['score']:>9.1%}{r['elo']:>+9.0f}{r['seconds']:>8.1f}")

    print()
    ok = all(r["score"] < 0.5 for r in results) if not args.all_pairs else None
    if ok is not None:
        verdict = ("OK: 下位レベルが上位レベルに負け越している（強さの順序は単調）"
                   if ok else "NG: 強さの順序が単調になっていないペアがある")
        print(verdict)


if __name__ == "__main__":
    main()
