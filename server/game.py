"""対局進行管理.

Phase 1 の対局モードは以下の3種類（Player B の VLM は Phase 3 以降）:

- ``human_vs_ai`` : 人間（黒）vs Player A
- ``ai_vs_human`` : Player A（黒）vs 人間
- ``ai_vs_ai``    : Player A 同士（ルールエンジンの通し確認用）
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .bitboard import BLACK, WHITE, Board
from .engine import SearchEngine
from .levels import DEFAULT_LEVEL, get_level

HUMAN = "human"
AI = "ai"      # Player A（探索エンジン）
VLM = "vlm"    # Player B（Nemotron 3）

MODES = {
    "ai_vs_vlm": {BLACK: AI, WHITE: VLM},      # 仕様の本命: Player A vs Player B
    "vlm_vs_ai": {BLACK: VLM, WHITE: AI},
    "human_vs_vlm": {BLACK: HUMAN, WHITE: VLM},
    "human_vs_ai": {BLACK: HUMAN, WHITE: AI},
    "ai_vs_human": {BLACK: AI, WHITE: HUMAN},
    "ai_vs_ai": {BLACK: AI, WHITE: AI},
    "human_vs_human": {BLACK: HUMAN, WHITE: HUMAN},
}

DEFAULT_MODE = "ai_vs_vlm"


@dataclass
class MoveRecord:
    number: int
    color: str
    square: str
    flips: list[str]
    passed: str | None = None   # この着手の結果パスになった側
    search: dict | None = None  # Player A の思考内容（深さ・ノード数・所要時間）
    vlm: dict | None = None     # Player B の応答（リトライ・フォールバックを含む）


@dataclass
class Game:
    mode: str = DEFAULT_MODE
    level: str = DEFAULT_LEVEL
    board: Board = field(default_factory=Board)
    history: list[MoveRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"unknown mode: {self.mode}")
        self.players = dict(MODES[self.mode])
        self.level_def = get_level(self.level)
        self.engine = SearchEngine(self.level_def)

    # --- 進行 ---------------------------------------------------------------

    @property
    def is_over(self) -> bool:
        return self.board.is_game_over()

    def current_player_kind(self) -> str:
        return self.players[self.board.turn]

    def play(self, square: str, search: dict | None = None,
             vlm: dict | None = None) -> MoveRecord:
        """着手を適用して履歴に記録する。非合法なら ``ValueError``。"""
        if self.is_over:
            raise ValueError("game is already over")
        color = self.board.turn
        flips = self.board.play(square)
        passed = None
        if not self.is_over and self.board.turn == color:
            passed = WHITE if color == BLACK else BLACK
        record = MoveRecord(len(self.history) + 1, color, square.upper(), flips,
                            passed, search, vlm)
        self.history.append(record)
        return record

    def ai_move(self) -> tuple[str | None, dict | None]:
        """Player A に着手を選ばせる（適用はしない）。``(着手, 思考内容)``。"""
        started = time.perf_counter()
        move = self.engine.choose_move(self.board)
        if move is None:
            return None, None
        return move, {
            "level": self.level,
            "depth": self.engine.last_depth,
            "exact": self.engine.last_exact,
            "nodes": self.engine.nodes,
            "seconds": round(time.perf_counter() - started, 3),
        }

    # --- 配信用の状態 --------------------------------------------------------

    def state(self, thinking: str | None = None) -> dict:
        over = self.is_over
        last = self.history[-1] if self.history else None
        return {
            "type": "state",
            "mode": self.mode,
            "level": self.level,
            "level_name": self.level_def.name,
            "players": self.players,
            "board": self.board.to_string(),
            "turn": None if over else self.board.turn,
            "legal_moves": [] if over else self.board.legal_moves(),
            "counts": self.board.counts(),
            "empties": self.board.empty_count(),
            "move_number": len(self.history),
            "last_move": None if last is None else {
                "color": last.color,
                "square": last.square,
                "flips": last.flips,
                "search": last.search,
                "vlm": last.vlm,
            },
            "passed": None if last is None else last.passed,
            "status": "finished" if over else "playing",
            "winner": self.board.winner(),
            "thinking": None if over else thinking,
        }
