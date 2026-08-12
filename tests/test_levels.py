"""強さ5段階（仕様 3.2）と評価関数のテスト。"""

import random

import pytest

from server.bitboard import BLACK, WHITE, Board, bit, popcount
from server.engine import TERMINAL_SCALE, SearchEngine
from server.evaluation import (
    FILE_A,
    FILE_H,
    advanced,
    disc_diff,
    disc_mobility,
    file_byte,
    positional,
    positional_score,
    stable_count,
)
from server.levels import LEVELS, get_level, level_from_index


def test_five_levels_in_spec_order():
    assert [lv.name for lv in LEVELS] == [
        "初心者", "中級者", "上級者", "世界チャンピオン", "最強",
    ]
    # 深さ・終盤完全読みの閾値は単調増加していること
    assert [lv.depth for lv in LEVELS] == sorted(lv.depth for lv in LEVELS)
    assert [lv.exact_empties for lv in LEVELS] == sorted(
        lv.exact_empties for lv in LEVELS
    )
    # 揺らぎがあるのは初心者のみ（仕様 3.2）
    assert LEVELS[0].noise == 0.30
    assert all(lv.noise == 0.0 for lv in LEVELS[1:])


def test_level_lookup():
    assert level_from_index(1).key == "beginner"
    assert level_from_index(5).key == "strongest"
    with pytest.raises(ValueError):
        level_from_index(0)
    with pytest.raises(ValueError):
        get_level("bogus")


# --- 評価関数 ---------------------------------------------------------------

def test_file_byte_gathers_column():
    """縦1列の gather（乗算トリック）が正しいこと。"""
    b = bit("A1") | bit("A3") | bit("A8")
    assert file_byte(b, FILE_A, 0) == 0b10000101
    h = bit("H2") | bit("H7")
    assert file_byte(h, FILE_H, 7) == 0b01000010
    # 全マス埋まっていれば 0xFF
    assert file_byte((1 << 64) - 1, FILE_A, 0) == 0xFF
    assert file_byte((1 << 64) - 1, FILE_H, 7) == 0xFF


def test_positional_score_favors_corners():
    assert positional_score(bit("A1")) == 120
    assert positional_score(bit("B2")) == -40
    assert positional_score(bit("A1") | bit("H8")) == 240


def test_stable_count_corners_and_full_edge():
    """角は2辺に属するので2重に数える（角の価値を強調する意図的な近似）。"""
    corner = bit("A1")
    assert stable_count(corner, corner) == 2
    # 角から連続する辺の石は確定石
    edge = bit("A1") | bit("B1") | bit("C1")
    assert stable_count(edge, edge) == 4  # A1が2回 + B1 + C1
    # 端に接していない辺の石は確定石にならない
    middle = bit("C1") | bit("D1")
    assert stable_count(middle, middle) == 0
    # 辺が埋まっていれば、端に接していなくても確定石
    top_row = 0xFF
    assert stable_count(bit("C1") | bit("D1"), top_row) == 2


def test_evaluations_are_zero_sum_ish():
    """同じ局面を両者視点で評価すると符号が反転する。"""
    b = Board()
    b.play("D3")
    p, o = b.white, b.black  # 白番
    empties = b.empty_count()
    for fn in (disc_diff, disc_mobility, positional, advanced):
        assert fn(p, o, empties) == -fn(o, p, empties)


def test_advanced_eval_prefers_corner_ownership():
    with_corner = Board.from_string(
        "B......."
        "...BW..."
        "........"
        "...BW..."
        "...WB..."
        "........"
        "........"
        "........", turn=BLACK)
    without = Board.from_string(  # 角ではなく X マス（B2）を持っている
        "........"
        ".B.BW..."
        "........"
        "...BW..."
        "...WB..."
        "........"
        "........"
        "........", turn=BLACK)
    a = advanced(with_corner.black, with_corner.white, with_corner.empty_count())
    b = advanced(without.black, without.white, without.empty_count())
    assert a > b


# --- 探索 -------------------------------------------------------------------

def test_beginner_uses_only_disc_count():
    """初心者は1手読み・石数のみなので、最も多く返せる手を選ぶ（揺らぎを除く）。"""
    engine = SearchEngine("beginner", rng=random.Random(7))
    engine.level = get_level("beginner").__class__(
        **{**get_level("beginner").__dict__, "noise": 0.0}
    )
    b = Board()
    b.play("D3")   # 黒
    b.play("C3")   # 白
    move = engine.choose_move(b)
    best = max(b.legal_moves(),
               key=lambda sq: len(Board(b.black, b.white, b.turn).play(sq)))
    got = len(Board(b.black, b.white, b.turn).play(move))
    assert got == len(Board(b.black, b.white, b.turn).play(best))


def test_beginner_noise_produces_variety():
    """揺らぎ 30% があるので、同一局面でも手がばらつく。"""
    b = Board()
    moves = {SearchEngine("beginner", rng=random.Random(s)).choose_move(b)
             for s in range(40)}
    assert len(moves) > 1


def test_endgame_is_solved_exactly():
    """残り空きマスが閾値以下なら終局まで読み切り、勝ちを逃さない。"""
    # 黒番。H8 に打てば全滅させられる局面（残り3マス）。
    b = Board.from_string(
        "WWWWWBWW"
        "WWWWBBWW"
        "WBWWBBWW"
        "WBBWWBWW"
        "WBWWBWWW"
        "WWWWWBWW"
        "WWBBBBB."
        "WBBBBBB.", turn=WHITE)
    engine = SearchEngine("advanced", rng=random.Random(0))
    move = engine.choose_move(b)
    assert engine.last_exact is True
    assert engine.last_depth >= b.empty_count()
    # 読み切った以上、最善（＝最終石数が最大）の手を選んでいるはず
    best = max(b.legal_moves(), key=lambda sq: _final_discs(b, sq, WHITE))
    assert _final_discs(b, move, WHITE) == _final_discs(b, best, WHITE)


def _final_discs(board: Board, first: str, color: str) -> int:
    """``first`` を打った後、双方が最善を尽くさず順に埋めた場合の最終石数の下限。"""
    b = Board(board.black, board.white, board.turn)
    b.play(first)
    rng = random.Random(0)
    while not b.is_game_over():
        b.play(rng.choice(b.legal_moves()))
    return b.counts()[color]


def test_search_finds_forced_win_score():
    """完全読みしたスコアは終局スコアのスケールになる。"""
    b = Board.from_string(
        "BBBBBBBB"
        "BBBBBBBB"
        "BBBBBBBB"
        "BBBBBBBB"
        "BBBBBBBB"
        "BBBBBBBB"
        "WWWWWWWB"
        ".WWWWWWB", turn=BLACK)
    engine = SearchEngine("champion", rng=random.Random(0))
    move = engine.choose_move(b)
    assert move == "A8"
    assert engine.last_exact is True
    assert abs(engine.last_score) >= TERMINAL_SCALE


def test_higher_level_searches_deeper():
    b = Board()
    for _ in range(6):  # 序盤を少し進めてから比較する
        b.play(SearchEngine("intermediate", rng=random.Random(1)).choose_move(b))
    depths = []
    for key in ("beginner", "intermediate", "advanced"):
        e = SearchEngine(key, rng=random.Random(0))
        e.level = get_level(key)
        e.choose_move(b)
        depths.append(e.last_depth)
    assert depths[1] > depths[0]
    assert depths[2] > depths[1]


def test_time_limit_is_respected():
    """時間上限を短くすると、その範囲で打ち切って着手を返す。"""
    import time as _time
    from dataclasses import replace

    level = replace(get_level("strongest"), time_limit=0.5)
    engine = SearchEngine(level, rng=random.Random(0))
    b = Board()
    b.play("D3")
    started = _time.perf_counter()
    move = engine.choose_move(b)
    elapsed = _time.perf_counter() - started
    assert move in b.legal_moves()
    assert elapsed < 3.0  # 上限 0.5 秒 + 反復の切り上げ分
    assert engine.last_depth >= 1


def test_all_levels_play_legal_moves():
    for lv in LEVELS:
        from dataclasses import replace

        engine = SearchEngine(replace(lv, time_limit=0.3), rng=random.Random(3))
        b = Board()
        for _ in range(4):
            move = engine.choose_move(b)
            assert move in b.legal_moves(), lv.key
            b.play(move)


def test_conservation_of_discs_in_search():
    """apply_move が石を増やしすぎない（探索が壊れていないことの粗い確認）。"""
    b = Board()
    engine = SearchEngine("advanced", rng=random.Random(0))
    total = 4
    while not b.is_game_over() and total < 20:
        b.play(engine.choose_move(b))
        total = popcount(b.black | b.white)
    assert total == popcount(b.black) + popcount(b.white)
    assert b.black & b.white == 0
