"""ルールエンジンのテスト（perft による網羅検証を含む）。"""

import pytest

from server.bitboard import (
    BLACK,
    WHITE,
    Board,
    apply_move,
    bit,
    bits_to_squares,
    index_of,
    legal_moves_bb,
    popcount,
    square_of,
)


def test_square_index_roundtrip():
    assert index_of("A1") == 0
    assert index_of("H1") == 7
    assert index_of("A8") == 56
    assert index_of("H8") == 63
    assert index_of("D3") == 2 * 8 + 3
    for i in range(64):
        assert index_of(square_of(i)) == i


@pytest.mark.parametrize("bad", ["", "A", "I1", "A9", "A0", "11", "AA"])
def test_invalid_square(bad):
    with pytest.raises(ValueError):
        index_of(bad)


def test_initial_position():
    b = Board()
    assert b.counts() == {BLACK: 2, WHITE: 2}
    assert b.empty_count() == 60
    assert b.turn == BLACK
    assert sorted(b.legal_moves()) == ["C4", "D3", "E6", "F5"]


def test_first_move_flips():
    b = Board()
    assert b.play("D3") == ["D4"]
    assert b.counts() == {BLACK: 4, WHITE: 1}
    assert b.turn == WHITE
    assert sorted(b.legal_moves()) == ["C3", "C5", "E3"]


def test_illegal_move_raises():
    b = Board()
    with pytest.raises(ValueError):
        b.play("A1")
    with pytest.raises(ValueError):
        b.play("D6")  # 空きマスだが挟めない


def test_flips_in_all_directions():
    """E5 の周囲8マスを白、その外側8マスを黒にすると、E5 で8方向が一度に返る。"""
    grid = [["." for _ in range(8)] for _ in range(8)]
    cr, cc = 4, 4  # 中心 (row=4 -> '5', col=4 -> 'E')
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == dc == 0:
                continue
            grid[cr + dr][cc + dc] = "W"
            grid[cr + 2 * dr][cc + 2 * dc] = "B"
    b = Board.from_string("".join("".join(r) for r in grid), turn=BLACK)
    flips = b.play("E5")
    assert len(flips) == 8
    assert b.counts()[WHITE] == 0


def test_pass_keeps_turn_with_mover():
    """相手に合法手が無い局面では手番が戻る（パス）。実戦の終盤局面を使用。"""
    board_str = (
        "WWWWWBWW"
        "WWWWBBWW"
        "WBWWBBWW"
        "WBBWWBWW"
        "WBWWBWWW"
        "WWWWWBWW"
        "WBBBBBB."
        ".BBBBBB."
    )
    b = Board.from_string(board_str, turn=WHITE)
    b.play("A8")
    assert not b.is_game_over()
    assert b.has_legal_move(BLACK) is False  # 黒はパス
    assert b.turn == WHITE
    assert sorted(b.legal_moves()) == ["H7", "H8"]


def test_game_over_when_board_full():
    b = Board.from_string("B" * 32 + "W" * 32, turn=BLACK)
    assert b.is_game_over()
    assert b.legal_moves() == []
    assert b.winner() == "draw"


def test_winner_by_count():
    b = Board.from_string("B" * 40 + "W" * 24, turn=BLACK)
    assert b.winner() == BLACK
    b = Board.from_string("B" * 20 + "W" * 44, turn=BLACK)
    assert b.winner() == WHITE


def test_to_from_string_roundtrip():
    b = Board()
    assert Board.from_string(b.to_string()).to_string() == b.to_string()
    assert b.to_string()[index_of("D5")] == "B"
    assert b.to_string()[index_of("D4")] == "W"


def _perft(player: int, opponent: int, depth: int, passed: bool = False) -> int:
    """深さ ``depth`` までの葉ノード数。パスは手数に数えない。"""
    if depth == 0:
        return 1
    moves = legal_moves_bb(player, opponent)
    if not moves:
        if passed:
            return 1  # 終局
        return _perft(opponent, player, depth, True)
    total = 0
    while moves:
        lsb = moves & -moves
        moves ^= lsb
        np, no = apply_move(player, opponent, lsb)
        total += _perft(np, no, depth - 1)
    return total


@pytest.mark.parametrize("depth,expected", [
    (1, 4), (2, 12), (3, 56), (4, 244), (5, 1396), (6, 8200), (7, 55092),
])
def test_perft(depth, expected):
    """初期局面からの perft 値は公知の値と一致するはず。"""
    b = Board()
    assert _perft(b.black, b.white, depth) == expected


def test_apply_move_conserves_stones():
    b = Board()
    p, o = b.black, b.white
    total_before = popcount(p | o)
    np, no = apply_move(p, o, bit("D3"))
    assert popcount(np | no) == total_before + 1


def test_bits_to_squares_order():
    assert bits_to_squares(bit("H8") | bit("A1") | bit("D3")) == ["A1", "D3", "H8"]
