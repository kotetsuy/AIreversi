"""展開版（探索用）と参照実装が完全に一致することを確認する。

合法手生成と反転計算はエンジンのホットパスであり、シフトのマスクを
1つ間違えるだけで盤面の端で静かに壊れる。ランダム局面と、
端・角を含む構成局面の両方で総当たりに突き合わせる。
"""

import random

import pytest

from server.bitboard import (
    FULL,
    Board,
    apply_move,
    bits_to_squares,
    flips_bb,
    flips_bb_ref,
    initial_position,
    legal_moves_bb,
    legal_moves_bb_ref,
)


def _random_positions(count: int, seed: int = 20260812):
    """実戦的なランダム局面を生成する（ランダムなビット列ではなく実際の対局から）。"""
    rng = random.Random(seed)
    out = []
    while len(out) < count:
        black, white = initial_position()
        board = Board(black, white)
        while not board.is_game_over():
            out.append((board.black, board.white))
            out.append((board.white, board.black))
            if len(out) >= count:
                break
            board.play(rng.choice(board.legal_moves()))
    return out[:count]


@pytest.mark.parametrize("player,opponent", _random_positions(400))
def test_legal_moves_matches_reference(player, opponent):
    assert legal_moves_bb(player, opponent) == legal_moves_bb_ref(player, opponent)


def test_flips_match_reference_on_every_move():
    for player, opponent in _random_positions(200):
        moves = legal_moves_bb_ref(player, opponent)
        empty = ~(player | opponent) & FULL
        # 合法手だけでなく、全ての空きマスについて突き合わせる
        for sq in bits_to_squares(empty):
            move_bb = 1 << (ord(sq[0]) - ord("A") + (int(sq[1]) - 1) * 8)
            assert flips_bb(player, opponent, move_bb) == flips_bb_ref(
                player, opponent, move_bb
            ), sq
            assert bool(flips_bb(player, opponent, move_bb)) == bool(move_bb & moves)


def test_edge_and_corner_lines():
    """端・角をまたぐ回り込みが起きていないこと。"""
    # H1 の右隣は A2 ではない: 1行目が黒白で埋まっていても A2 は着手にならない
    b = Board.from_string(
        "BWWWWWW."
        "........"
        "........"
        "...BW..."
        "...WB..."
        "........"
        "........"
        "........", turn=Board().turn)
    moves = b.legal_moves()
    assert "H1" in moves          # 横方向に挟める
    assert "A2" not in moves       # 回り込みは起きない
    assert legal_moves_bb(b.black, b.white) == legal_moves_bb_ref(b.black, b.white)

    # A列とH列をまたぐ斜め方向
    b2 = Board.from_string(
        "......B."
        ".......W"
        "........"
        "...BW..."
        "...WB..."
        "........"
        "........"
        "........", turn="black")
    assert legal_moves_bb(b2.black, b2.white) == legal_moves_bb_ref(b2.black, b2.white)
    assert legal_moves_bb(b2.white, b2.black) == legal_moves_bb_ref(b2.white, b2.black)


def test_apply_move_matches_reference():
    for player, opponent in _random_positions(100):
        moves = legal_moves_bb(player, opponent)
        while moves:
            lsb = moves & -moves
            moves ^= lsb
            fast = apply_move(player, opponent, lsb)
            flips = flips_bb_ref(player, opponent, lsb)
            expected = (opponent & ~flips & FULL, player | lsb | flips)
            assert fast == expected
