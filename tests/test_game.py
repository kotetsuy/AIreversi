"""対局進行とエンジンのテスト。"""

import random

import pytest

from server.bitboard import BLACK, WHITE, Board
from server.engine import SearchEngine
from server.game import AI, HUMAN, Game


def test_initial_state_payload():
    g = Game(mode="human_vs_ai")
    s = g.state()
    assert s["type"] == "state"
    assert s["level"] == "intermediate"
    assert s["level_name"] == "中級者"
    assert s["players"] == {BLACK: HUMAN, WHITE: AI}
    assert s["counts"] == {BLACK: 2, WHITE: 2}
    assert s["turn"] == BLACK
    assert sorted(s["legal_moves"]) == ["C4", "D3", "E6", "F5"]
    assert s["status"] == "playing"
    assert s["last_move"] is None
    assert len(s["board"]) == 64


def test_play_updates_state():
    g = Game(mode="human_vs_human")
    g.play("d3")
    s = g.state()
    assert s["last_move"] == {"color": BLACK, "square": "D3", "flips": ["D4"],
                              "search": None, "vlm": None}
    assert s["move_number"] == 1
    assert s["turn"] == WHITE
    assert s["counts"] == {BLACK: 4, WHITE: 1}


def test_pass_is_recorded_in_state():
    g = Game(mode="human_vs_human")
    g.board = Board.from_string(
        "WWWWWBWW"
        "WWWWBBWW"
        "WBWWBBWW"
        "WBBWWBWW"
        "WBWWBWWW"
        "WWWWWBWW"
        "WBBBBBB."
        ".BBBBBB.",
        turn=WHITE,
    )
    g.play("A8")
    s = g.state()
    assert s["passed"] == BLACK
    assert s["turn"] == WHITE


def test_illegal_move_rejected():
    g = Game(mode="human_vs_human")
    with pytest.raises(ValueError):
        g.play("A1")


def test_unknown_mode():
    with pytest.raises(ValueError):
        Game(mode="bogus")


def test_engine_returns_legal_move():
    engine = SearchEngine("advanced", rng=random.Random(0))
    b = Board()
    move = engine.choose_move(b)
    assert move in b.legal_moves()


def test_engine_takes_a_corner():
    """角が取れる局面では、位置評価により角を選ぶ。"""
    board_str = (
        ".WB....."
        ".BB....."
        "..B....."
        "...BW..."
        "...WB..."
        "........"
        "........"
        "........"
    )
    b = Board.from_string(board_str, turn=BLACK)
    assert "A1" in b.legal_moves()
    assert SearchEngine("advanced", rng=random.Random(0)).choose_move(b) == "A1"


def test_engine_returns_none_without_moves():
    b = Board.from_string("B" * 64, turn=WHITE)
    assert SearchEngine("intermediate").choose_move(b) is None


def test_full_ai_vs_ai_game_terminates():
    """Player A 同士の通し対局が終局し、石数が矛盾しないこと（Phase 1 の受け入れ条件）。"""
    g = Game(mode="ai_vs_ai", level="intermediate")
    g.engine.rng = random.Random(42)
    for _ in range(70):  # 最大手数 60 + パス分の余裕
        if g.is_over:
            break
        move, search = g.ai_move()
        assert move is not None, "終局していないのに合法手が無い"
        assert search["depth"] >= 1
        g.play(move, search)
    assert g.is_over
    c = g.board.counts()
    assert c[BLACK] + c[WHITE] == 64 - g.board.empty_count()
    assert g.state()["winner"] in (BLACK, WHITE, "draw")
    assert g.state()["turn"] is None
