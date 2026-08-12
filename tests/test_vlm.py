"""Player B (VLM) の応答パースのテスト。

確定事項3「厳密な JSON のみ許可」を守れているか、
つまり **説明文つきの回答をきちんと弾く** ことを中心に確認する。
"""

import pytest

from server.bitboard import Board
from server.vlm import parse_board, parse_move


def test_accepts_strict_json():
    r = parse_move('{"move": "D3"}')
    assert r.move == "D3"
    assert r.error is None


def test_accepts_surrounding_whitespace_only():
    assert parse_move('  {"move":"d3"}\n').move == "D3"


@pytest.mark.parametrize("text", [
    'I think the best move is {"move": "D3"}',      # 前に説明文
    '{"move": "D3"} because it flips two discs.',   # 後ろに説明文
    '```json\n{"move": "D3"}\n```',                 # コードフェンス
    "D3",                                            # JSON ですらない
    "",                                              # 空応答
    '{"move": "D3"',                                # 壊れた JSON
])
def test_rejects_anything_but_strict_json(text):
    r = parse_move(text)
    assert r.move is None
    assert r.error
    assert r.raw == text.strip()


@pytest.mark.parametrize("text,reason", [
    ('["D3"]', "JSON is not an object"),
    ('{"square": "D3"}', 'JSON has no "move" key'),
    ('{"move": 33}', '"move" is not a string'),
    ('{"move": "J9"}', "is not a square"),
    ('{"move": "D9"}', "is not a square"),
    ('{"move": "pass"}', "is not a square"),
])
def test_reports_useful_error(text, reason):
    r = parse_move(text)
    assert r.move is None
    assert reason in r.error


def test_parse_board_from_square_lists():
    """現行プロンプトの形式（石があるマスの列挙）。"""
    board, error = parse_board('{"black": ["D5", "e4"], "white": ["D4", "E5"]}')
    assert error is None
    assert board == Board().to_string()


def test_parse_board_square_list_errors():
    _, error = parse_board('{"black": ["D5"], "white": ["D5"]}')
    assert "listed twice" in error
    _, error = parse_board('{"black": ["Z9"]}')
    assert "not a square" in error
    _, error = parse_board('{"black": "D5"}')
    assert "not a list" in error


def test_parse_board_roundtrip():
    board = Board()
    rows = [board.to_string()[i * 8:(i + 1) * 8] for i in range(8)]
    text = '{"rows": ' + str(rows).replace("'", '"') + "}"
    parsed, error = parse_board(text)
    assert error is None
    assert parsed == board.to_string()


def test_parse_board_accepts_common_notations():
    rows = ["XXXXXXXX", "OOOOOOOO", "--------", "________",
            "........", "EEEEEEEE", "bbbbbbbb", "wwwwwwww"]
    text = '{"rows": ' + str(rows).replace("'", '"') + "}"
    parsed, error = parse_board(text)
    assert error is None
    assert parsed[:8] == "B" * 8
    assert parsed[8:16] == "W" * 8
    assert parsed[16:24] == "." * 8
    assert parsed[48:56] == "B" * 8
    assert parsed[56:] == "W" * 8


@pytest.mark.parametrize("text,reason", [
    ('{"board": []}', 'JSON has no "black"/"white" or "rows" key'),
    ('{"rows": ["...."]}', "list of 8 strings"),
    ('{"rows": ["........", "........", "........", "........",'
     ' "........", "........", "........", "......."]}', "not 8 characters"),
    ('{"rows": ["ZZZZZZZZ", "........", "........", "........",'
     ' "........", "........", "........", "........"]}', "unexpected character"),
    ("not json", "not valid JSON"),
])
def test_parse_board_errors(text, reason):
    parsed, error = parse_board(text)
    assert parsed is None
    assert reason in error
