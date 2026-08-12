"""各レベルの実効探索深さ・ノード数・思考時間を測る。

    .venv/bin/python -m scripts.bench

序盤・中盤・終盤の代表局面で1手ずつ思考させ、
反復深化が実際にどこまで到達できているかを確認する。
"""

from __future__ import annotations

import random
import time

from server.bitboard import Board
from server.engine import SearchEngine
from server.levels import LEVELS


def _advance(board: Board, plies: int, seed: int = 12345) -> Board:
    rng = random.Random(seed)
    for _ in range(plies):
        if board.is_game_over():
            break
        board.play(rng.choice(board.legal_moves()))
    return board


def main() -> None:
    positions = [
        ("序盤 (残り58)", _advance(Board(), 2)),
        ("中盤 (残り40)", _advance(Board(), 20)),
        ("終盤 (残り20)", _advance(Board(), 40)),
        ("終局間際 (残り12)", _advance(Board(), 48)),
    ]
    print(f"{'局面':<20}{'レベル':<20}{'深さ':>5}{'完全読み':>9}"
          f"{'ノード':>12}{'秒':>8}{'ノード/秒':>12}")
    print("-" * 88)
    for label, board in positions:
        for level in LEVELS:
            engine = SearchEngine(level, rng=random.Random(0))
            b = Board(board.black, board.white, board.turn)
            started = time.perf_counter()
            move = engine.choose_move(b)
            elapsed = time.perf_counter() - started
            if move is None:
                continue
            rate = engine.nodes / elapsed if elapsed else 0
            print(f"{label:<20}{level.name:<20}{engine.last_depth:>5}"
                  f"{'○' if engine.last_exact else '—':>9}"
                  f"{engine.nodes:>12,}{elapsed:>8.2f}{rate:>12,.0f}")
        print()


if __name__ == "__main__":
    main()
