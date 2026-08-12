"""対局ログの保存（確定事項6）.

各ターンの
  * 盤面スクリーンショット（Player B の手番のみ。VLM が実際に見た画像）
  * VLM の応答 JSON（リトライ分も全部）
  * 実際に打たれた手
を1対局1ディレクトリに保存し、**直近10対局分だけ**を残す（古いものから削除）。

    logs/games/
      20260812-141530-a1b2/
        game.json      … 対局の全記録（棋譜・VLM応答・フォールバック発動）
        turn-003.png   … その手で VLM が見た画像
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from uuid import uuid4

log = logging.getLogger("aireversi.logbook")

DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "logs" / "games"
KEEP_GAMES = 10  # 確定事項6


class GameLog:
    """1対局ぶんのログ。``record_*`` を呼ぶたびに ``game.json`` を書き直す。"""

    def __init__(self, root: Path, meta: dict) -> None:
        # ローテーションは名前順に古い方から消すので、名前が作成順に並ぶ必要がある。
        # マイクロ秒まで入れておけば、連続して開始しても順序が壊れない。
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.dir = root / f"{stamp}-{uuid4().hex[:4]}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.data: dict = {
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "meta": meta,
            "turns": [],
            "result": None,
        }
        self._flush()

    def record_move(self, number: int, color: str, square: str,
                    engine: dict | None = None, vlm: dict | None = None,
                    screenshot: bytes | None = None) -> None:
        turn: dict = {"number": number, "color": color, "square": square}
        if engine:
            turn["engine"] = engine
        if vlm:
            turn["vlm"] = vlm
        if screenshot:
            name = f"turn-{number:03d}.png"
            (self.dir / name).write_bytes(screenshot)
            turn["screenshot"] = name
        self.data["turns"].append(turn)
        self._flush()

    def record_result(self, winner: str | None, counts: dict) -> None:
        self.data["result"] = {
            "winner": winner,
            "counts": counts,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }
        self._flush()

    def _flush(self) -> None:
        (self.dir / "game.json").write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


class LogBook:
    """対局ログ置き場。新しい対局を作るたびに古い対局を捨てる。"""

    def __init__(self, root: Path | None = None, keep: int = KEEP_GAMES) -> None:
        self.root = Path(root) if root else DEFAULT_ROOT
        self.keep = keep

    def start_game(self, meta: dict) -> GameLog:
        self.root.mkdir(parents=True, exist_ok=True)
        game = GameLog(self.root, meta)
        self.rotate()
        return game

    def games(self) -> list[Path]:
        """新しい順の対局ディレクトリ一覧。"""
        if not self.root.exists():
            return []
        return sorted((p for p in self.root.iterdir() if p.is_dir()),
                      key=lambda p: p.name, reverse=True)

    def rotate(self) -> list[Path]:
        """``keep`` 件を超えた古い対局を削除し、消したものを返す。"""
        removed = []
        for stale in self.games()[self.keep:]:
            shutil.rmtree(stale, ignore_errors=True)
            removed.append(stale)
            log.info("rotated out old game log: %s", stale.name)
        return removed
