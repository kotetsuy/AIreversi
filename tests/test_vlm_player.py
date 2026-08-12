"""Phase 4: 合法手検証・リトライ・フォールバックのテスト（確定事項3・4）。

llama-server も Chromium も使わず、応答をスクリプトした偽クライアントで検証する。
"""

import asyncio
import json
import random

import pytest

from server.bitboard import BLACK, Board
from server.capture import CaptureConfig
from server.logbook import LogBook
from server.vlm import VlmError, parse_move
from server.vlm_player import VlmPlayer


class FakeCapture:
    """スクリーンショットの代わりにダミーバイト列を返す。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0
        self.config = CaptureConfig()

    async def screenshot(self, board: str | None = None) -> bytes:
        self.calls += 1
        if self.fail:
            raise TimeoutError("board did not render")
        return b"\x89PNG-fake"


class FakeClient:
    """あらかじめ決めた文字列を順に返す VLM。"""

    def __init__(self, responses, raise_on=None) -> None:
        self.responses = list(responses)
        self.raise_on = raise_on
        self.prompts_notes = []
        self.temperatures = []
        self.candidates = []
        self.degraded = False    # 「空応答固定」状態を模擬する
        self.restart_ok = True
        self.restarts = 0

    async def is_degraded(self) -> bool:
        return self.degraded

    async def restart(self) -> bool:
        self.restarts += 1
        self.degraded = False
        return self.restart_ok

    async def ask_move(self, image, color, retry_note=None, temperature=None):
        self.prompts_notes.append(retry_note)
        self.temperatures.append(temperature)
        if self.raise_on is not None and len(self.prompts_notes) == self.raise_on:
            raise VlmError("connection refused")
        text = self.responses.pop(0) if self.responses else ""
        return parse_move(text)


def run(coro):
    return asyncio.run(coro)


def make_player(responses, **kwargs):
    capture = kwargs.pop("capture", FakeCapture())
    client = FakeClient(responses, raise_on=kwargs.pop("raise_on", None))
    player = VlmPlayer(capture, client, rng=random.Random(0), **kwargs)
    return player, capture, client


def test_legal_move_is_accepted_on_first_try():
    player, capture, client = make_player(['{"move": "D3"}'])
    turn = run(player.choose_move(Board()))
    assert turn.move == "D3"
    assert turn.fallback is False
    assert len(turn.attempts) == 1
    assert turn.attempts[0].rejected is None
    assert capture.calls == 1
    assert client.prompts_notes == [None]  # 初回は指摘なし


def test_illegal_move_triggers_retry_with_reason():
    """非合法手はリトライ。指摘は「そこには置けない」だけで、合法手は教えない。"""
    player, _, client = make_player(['{"move": "A1"}', '{"move": "C4"}'])
    turn = run(player.choose_move(Board()))
    assert turn.move == "C4"
    assert turn.fallback is False
    assert [a.rejected for a in turn.attempts] == ["A1 is not a legal move", None]
    note = client.prompts_notes[1]
    assert "A1" in note
    # 合法手（C4/D3/E6/F5）を答えに含めていないこと
    assert not any(sq in note for sq in ("C4", "D3", "E6", "F5"))


def test_parse_failure_triggers_retry():
    player, _, client = make_player(['ここは D3 が良いです', '{"move": "E6"}'])
    turn = run(player.choose_move(Board()))
    assert turn.move == "E6"
    assert "形式" in client.prompts_notes[1]


def test_falls_back_to_random_legal_move_after_retries():
    """確定事項4: リトライ上限に達したらランダム合法手（パスや停止はしない）。"""
    board = Board()
    player, _, _ = make_player(['{"move": "A1"}'] * 5, max_retries=3)
    turn = run(player.choose_move(board))
    assert turn.fallback is True
    assert turn.move in board.legal_moves()
    assert len(turn.attempts) == 3
    assert all(a.rejected for a in turn.attempts)


def test_retries_raise_the_temperature():
    """同じ温度で聞き直すと同じ答えが返ってくるので、回ごとに揺らす。

    上げすぎると出力形式が崩れるので、最後の値で頭打ちにする。
    """
    player, _, client = make_player(['{"move": "A1"}'] * 6, max_retries=6)
    run(player.choose_move(Board()))
    assert client.temperatures == [0.1, 0.4, 0.6, 0.7, 0.7, 0.7]
    assert max(client.temperatures) <= 0.7


def test_legal_moves_are_not_disclosed_by_default():
    """既定では合法手を渡さない（仕様 4.3 の前提）＝印を消して撮る。"""
    player, capture, _ = make_player(['{"move": "D3"}'])
    turn = run(player.choose_move(Board()))
    assert capture.config.show_hints is False
    assert turn.disclosed is False


def test_legal_moves_are_disclosed_when_enabled():
    """トグル ON のときは画像に合法手の印を描いて撮り、ログにも残す。"""
    player, capture, _ = make_player(['{"move": "D3"}'], disclose_legal_moves=True)
    turn = run(player.choose_move(Board()))
    assert capture.config.show_hints is True
    assert turn.disclosed is True
    assert turn.summary()["disclosed"] is True


def test_empty_response_is_rejected_not_played():
    """空応答は「サーバが壊れていない」なら通常の却下として扱う。"""
    player, _, _ = make_player(["", "", ""], max_retries=3)
    board = Board()
    turn = run(player.choose_move(board))
    assert turn.fallback is True
    assert turn.move in board.legal_moves()
    assert turn.restarted is False


def test_degraded_server_is_restarted_then_retried():
    """空応答固定を検知したら llama-server を再起動して聞き直す。"""
    player, _, client = make_player(["", '{"move": "D3"}'], max_retries=3)
    client.degraded = True
    turn = run(player.choose_move(Board()))
    assert turn.restarted is True
    assert client.restarts == 1
    assert turn.move == "D3"
    assert turn.fallback is False
    # 再起動後は指摘をリセットして最初から聞く
    assert client.prompts_notes == [None, None]


def test_failed_restart_falls_back_with_clear_error():
    player, _, client = make_player(["", "", ""], max_retries=3)
    client.degraded = True
    client.restart_ok = False
    board = Board()
    turn = run(player.choose_move(board))
    assert turn.fallback is True
    assert turn.move in board.legal_moves()
    assert "空応答固定" in turn.error


def test_vlm_error_falls_back_without_crashing():
    player, _, _ = make_player(['{"move": "D3"}'], raise_on=1)
    board = Board()
    turn = run(player.choose_move(board))
    assert turn.fallback is True
    assert turn.move in board.legal_moves()
    assert "connection refused" in turn.error


def test_screenshot_failure_falls_back():
    player, _, client = make_player(['{"move": "D3"}'], capture=FakeCapture(fail=True))
    board = Board()
    turn = run(player.choose_move(board))
    assert turn.fallback is True
    assert turn.move in board.legal_moves()
    assert "screenshot failed" in turn.error
    assert client.prompts_notes == []  # 画像が無いので VLM には聞かない


def test_no_legal_move_raises():
    board = Board.from_string("B" * 64, turn=BLACK)
    player, _, _ = make_player([])
    with pytest.raises(ValueError):
        run(player.choose_move(board))


def test_summary_is_json_serialisable():
    player, _, _ = make_player(['{"move": "A1"}', '{"move": "D3"}'])
    turn = run(player.choose_move(Board()))
    payload = turn.summary()
    assert json.loads(json.dumps(payload))["move"] == "D3"
    assert "screenshot" not in payload  # 画像は要約に含めない


# --- 確定事項6: 対局ログのローテーション -------------------------------------

def test_logbook_keeps_only_last_ten_games(tmp_path):
    book = LogBook(root=tmp_path, keep=10)
    dirs = []
    for i in range(13):
        game = book.start_game({"mode": "ai_vs_vlm", "index": i})
        game.record_move(1, "black", "D3", vlm={"move": "D3", "fallback": False},
                         screenshot=b"png-bytes")
        dirs.append(game.dir)
    assert len(book.games()) == 10
    assert not dirs[0].exists()   # 古い3対局は消えている
    assert not dirs[2].exists()
    assert dirs[-1].exists()


def test_logbook_records_turns_and_result(tmp_path):
    book = LogBook(root=tmp_path)
    game = book.start_game({"mode": "ai_vs_vlm"})
    game.record_move(1, "black", "D3", engine={"depth": 7})
    game.record_move(2, "white", "C5", vlm={"tries": 2, "fallback": True},
                     screenshot=b"fake-png")
    game.record_result("black", {"black": 40, "white": 24})

    data = json.loads((game.dir / "game.json").read_text(encoding="utf-8"))
    assert [t["square"] for t in data["turns"]] == ["D3", "C5"]
    assert data["turns"][0]["engine"]["depth"] == 7
    assert data["turns"][1]["vlm"]["fallback"] is True
    assert data["turns"][1]["screenshot"] == "turn-002.png"
    assert (game.dir / "turn-002.png").read_bytes() == b"fake-png"
    assert data["result"]["winner"] == "black"
