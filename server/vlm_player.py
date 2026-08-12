"""Player B: VLM エージェント（仕様 4.1 / 確定事項3・4・6）.

1手の流れ:

1. Playwright で盤面 (``#board-capture``) のみをスクリーンショット
2. 画像を Nemotron 3 に送り、``{"move": "D3"}`` を要求
3. 厳密 JSON としてパース
4. Game Server 側で合法手かどうかを検証
   - 合法 → その手を採用
   - 非合法・パース失敗 → 理由を添えて再プロンプト（上限 ``max_retries`` 回）
   - 上限到達 → **ランダム合法手フォールバック**（確定事項4）。発動はログに残す

VLM には合法手一覧を渡さない。再プロンプトで伝えるのは「前回の答えが
なぜ却下されたか」だけで、正解の候補は決して教えない（仕様 4.3）。
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field

from .bitboard import Board
from .capture import BoardCapture
from .vlm import VlmClient, VlmError, VlmReply

log = logging.getLogger("aireversi.vlm_player")

#: リトライ上限。仕様 4.1 は「例：3回」なので調整可。実測（scripts/vlm_bench.py）では
#: 3回=17%、6回=62% が VLM 自身の手で決まった割合で、6回が費用対効果の頂点だった
#: （1手あたり平均4回・約4.6秒）。
DEFAULT_MAX_RETRIES = 6

#: リトライごとの temperature。同じ温度で聞き直すとモデルは一字一句同じ答えを
#: 返してくる（＝リトライが無意味になる）ので、回を追うごとに上げて揺らす。
#: ただし 0.9 まで上げると出力形式が崩れて ```json フェンスが復活するため、
#: 0.7 で頭打ちにする（実測: 0.9 だと却下の半分が形式エラーになった）。
RETRY_TEMPERATURES = (0.1, 0.4, 0.6, 0.7)

#: 再プロンプトで挙げる「却下済みのマス」の最大数。全部並べるとプロンプトが伸び、
#: このモデルの「長いプロンプトで出力形式が崩れる」性質を踏み込んでしまう。
MAX_REFUSED_IN_NOTE = 4


@dataclass
class Attempt:
    """1回の問い合わせの記録（ログ用）。"""

    index: int
    raw: str
    move: str | None
    rejected: str | None      # 却下理由（None なら採用）
    seconds: float


@dataclass
class VlmTurn:
    """1手ぶんの結果。``server/logbook.py`` がそのまま保存する。"""

    move: str
    fallback: bool                       # ランダム合法手に落ちたか
    attempts: list[Attempt] = field(default_factory=list)
    screenshot: bytes | None = None
    board: str = ""
    color: str = ""
    seconds: float = 0.0
    error: str | None = None             # 通信失敗など
    disclosed: bool = False              # 合法手一覧を開示して聞いたか
    restarted: bool = False              # 空応答固定を検知して llama-server を再起動した

    @property
    def accepted_attempt(self) -> Attempt | None:
        for a in self.attempts:
            if a.rejected is None:
                return a
        return None

    def summary(self) -> dict:
        """UI / ログ用の要約（画像は含まない）。"""
        return {
            "move": self.move,
            "fallback": self.fallback,
            "tries": len(self.attempts),
            "color": self.color,
            "seconds": round(self.seconds, 2),
            "error": self.error,
            "disclosed": self.disclosed,
            "restarted": self.restarted,
            "attempts": [
                {"index": a.index, "raw": a.raw, "move": a.move,
                 "rejected": a.rejected, "seconds": round(a.seconds, 2)}
                for a in self.attempts
            ],
        }


class VlmPlayer:
    """スクリーンショットを撮って VLM に着手を決めさせるプレイヤー。"""

    def __init__(self, capture: BoardCapture, client: VlmClient,
                 max_retries: int = DEFAULT_MAX_RETRIES,
                 rng: random.Random | None = None,
                 disclose_legal_moves: bool = False) -> None:
        self.capture = capture
        self.client = client
        self.max_retries = max_retries
        self.rng = rng or random.Random()
        #: True にすると、撮影する画像に合法手の印を描いて Player B に開示する。
        #: 仕様 4.3 は「画像から自力で読む」ことを Player B の制約の本質と
        #: しているので既定は False。サイドパネルのトグルから切り替える。
        self.disclose_legal_moves = disclose_legal_moves

    async def choose_move(self, board: Board) -> VlmTurn:
        """手番側の着手を1つ決める。合法手が無い場合は ``ValueError``。"""
        legal = board.legal_moves()
        if not legal:
            raise ValueError("no legal move for the current player")

        started = time.perf_counter()
        turn = VlmTurn(move="", fallback=False, board=board.to_string(),
                       color=board.turn, disclosed=self.disclose_legal_moves)
        # 開示モードでは合法手マーカーを残したまま撮る（画像で候補を見せる）
        self.capture.config.show_hints = self.disclose_legal_moves
        try:
            turn.screenshot = await self.capture.screenshot(board.to_string())
        except (TimeoutError, RuntimeError) as e:
            # 撮影に失敗したら VLM には聞けない。ランダム合法手で続行する。
            turn.error = f"screenshot failed: {e}"
            turn.move = self.rng.choice(legal)
            turn.fallback = True
            turn.seconds = time.perf_counter() - started
            log.warning("screenshot failed, falling back to a random move: %s", e)
            return turn

        note: str | None = None
        refused: list[str] = []  # これまでに却下したマス（同じ手を繰り返させないため）
        recovered = False        # llama-server の再起動は1手につき1回まで
        for index in range(1, self.max_retries + 1):
            attempt_started = time.perf_counter()
            temperature = RETRY_TEMPERATURES[min(index - 1,
                                                 len(RETRY_TEMPERATURES) - 1)]
            try:
                reply = await self.client.ask_move(
                    turn.screenshot, board.turn, note, temperature=temperature)
            except VlmError as e:
                turn.error = str(e)
                log.warning("VLM request failed: %s", e)
                break
            if not reply.raw.strip() and not recovered:
                # 空応答が返ったら、llama-server が「空応答固定」状態に落ちた疑い。
                # 短いテキスト質問で確かめ、そうならプロセスを再起動して仕切り直す。
                recovered = True
                if await self.client.is_degraded():
                    turn.restarted = True
                    if await self.client.restart():
                        log.warning("llama-server を再起動しました。この手を最初から聞き直します")
                        note, refused = None, []
                        continue
                    turn.error = ("llama-server が空応答固定の状態です"
                                  "（再起動が必要 — README 参照）")
                    break
            rejected = self._rejection(reply, legal)
            attempt = Attempt(index, reply.raw, reply.move, rejected,
                              time.perf_counter() - attempt_started)
            turn.attempts.append(attempt)
            if rejected is None:
                turn.move = reply.move
                turn.seconds = time.perf_counter() - started
                return turn
            if reply.move and reply.move not in refused:
                refused.append(reply.move)
            note = self._retry_note(reply, refused)
            log.info("VLM answer rejected (try %d/%d): %s",
                     index, self.max_retries, rejected)

        # 確定事項4: リトライ上限に達したらランダム合法手
        turn.move = self.rng.choice(legal)
        turn.fallback = True
        turn.seconds = time.perf_counter() - started
        log.warning("VLM fallback: playing random legal move %s after %d tries",
                    turn.move, len(turn.attempts))
        return turn

    @staticmethod
    def _rejection(reply: VlmReply, legal: list[str]) -> str | None:
        """却下理由を返す。採用できるなら ``None``。"""
        if reply.move is None:
            return reply.error or "could not parse a move"
        if reply.move not in legal:
            return f"{reply.move} is not a legal move"
        return None

    @staticmethod
    def _retry_note(reply: VlmReply, refused: list[str]) -> str:
        """再プロンプトに添える短い指摘。

        **却下したマスだけ**を伝える。正解の候補（合法手一覧）は決して教えない
        （仕様 4.3）。同じマスを何度も答えてくるのを防ぐため、指摘は累積させる。
        """
        if not refused:
            # 形式が違う場合は形式だけを指摘する（プロンプトは短く保つ）
            return "前回の答えは形式が違います。```を付けずJSONだけを書いてください"
        return f"{'、'.join(refused[-MAX_REFUSED_IN_NOTE:])} には置けません"
