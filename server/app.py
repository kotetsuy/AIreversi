"""Game Server: FastAPI + WebSocket で盤面状態をフロントに配信する。

起動:
    uvicorn server.app:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .capture import BoardCapture, CaptureConfig
from .game import AI, DEFAULT_MODE, HUMAN, MODES, VLM, Game
from .levels import DEFAULT_LEVEL, describe as describe_levels
from .logbook import LogBook
from .vlm import VlmClient, VlmConfig
from .vlm_player import VlmPlayer

log = logging.getLogger("aireversi")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

# ウエイト ON のとき、Player A の着手を画面に反映するまで待つ秒数（仕様 5.3）。
# Player B は元々スクショ＋推論のレイテンシがあるので対象外（確定事項2）。
WAIT_SECONDS = 1.0

#: 撮影用ブラウザが開く URL。Player B はこのページを「見る」。
CAPTURE_URL = "http://127.0.0.1:8000/"

#: llama-server が「空応答固定」状態に落ちたときに実行する復旧コマンド
#: （README「VLM に関する既知の問題」参照）。
VLM_RESTART_COMMAND = [
    str(Path(__file__).resolve().parent.parent / "scripts" / "start_vlm.sh"),
    "--daemon",
]


class Hub:
    """単一対局と接続中クライアントを束ねる。"""

    def __init__(self) -> None:
        self.game = Game()
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()
        self.driver: asyncio.Task | None = None
        self.wait_enabled = True          # サイドパネルのウエイト ON/OFF（仕様 5.2）
        #: Player B に合法手一覧を開示するか。仕様 4.3 の前提を外すモードなので既定は False。
        self.disclose_legal_moves = False
        self.logbook = LogBook()
        self.game_log = None
        self._capture: BoardCapture | None = None
        self._vlm: VlmPlayer | None = None

    # --- Player B（遅延初期化: VLM を使う対局のときだけ起動する） ----------------

    async def vlm_player(self) -> VlmPlayer:
        if self._vlm is None:
            self._capture = BoardCapture(CaptureConfig(url=CAPTURE_URL))
            await self._capture.start()
            config = VlmConfig(restart_command=VLM_RESTART_COMMAND)
            self._vlm = VlmPlayer(self._capture, VlmClient(config))
        self._vlm.disclose_legal_moves = self.disclose_legal_moves
        return self._vlm

    async def shutdown(self) -> None:
        await self.cancel_driver()
        if self._vlm is not None:
            await self._vlm.client.aclose()
            self._vlm = None
        if self._capture is not None:
            await self._capture.aclose()
            self._capture = None

    def state(self, thinking: str | None = None) -> dict:
        payload = self.game.state(thinking=thinking)
        payload["wait_enabled"] = self.wait_enabled
        payload["disclose_legal_moves"] = self.disclose_legal_moves
        return payload

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        await self.send(ws, self.state())

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    @staticmethod
    async def send(ws: WebSocket, payload: dict) -> None:
        try:
            await ws.send_json(payload)
        except (WebSocketDisconnect, RuntimeError):
            pass

    async def broadcast(self, payload: dict) -> None:
        for ws in list(self.clients):
            await self.send(ws, payload)

    async def broadcast_state(self, thinking: str | None = None) -> None:
        await self.broadcast(self.state(thinking=thinking))

    # --- コマンド ------------------------------------------------------------

    async def new_game(self, mode: str, level: str) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown mode: {mode}")
        await self.cancel_driver()
        self.game = Game(mode=mode, level=level)
        # 確定事項6: 対局ログを開始（直近10対局分だけ残る）
        self.game_log = self.logbook.start_game({
            "mode": mode, "level": level,
            "players": self.game.players,
            "wait_enabled": self.wait_enabled,
            "disclose_legal_moves": self.disclose_legal_moves,
        })
        await self.broadcast_state()
        self.start_driver()

    async def human_move(self, square: str) -> None:
        async with self.lock:
            if self.game.current_player_kind() != HUMAN:
                raise ValueError("not your turn")
            record = self.game.play(square)
        self._log_move(record)
        await self.broadcast_state()
        self.start_driver()

    def set_wait(self, enabled: bool) -> None:
        self.wait_enabled = enabled

    def set_disclose(self, enabled: bool) -> None:
        self.disclose_legal_moves = enabled
        if self._vlm is not None:
            self._vlm.disclose_legal_moves = enabled

    def _log_move(self, record, screenshot: bytes | None = None) -> None:
        if self.game_log is None:
            return
        self.game_log.record_move(record.number, record.color, record.square,
                                  engine=record.search, vlm=record.vlm,
                                  screenshot=screenshot)
        if self.game.is_over:
            self.game_log.record_result(self.game.board.winner(),
                                        self.game.board.counts())

    # --- Player A / Player B の駆動 -------------------------------------------

    def start_driver(self) -> None:
        if self.driver and not self.driver.done():
            return
        self.driver = asyncio.create_task(self._drive())

    async def cancel_driver(self) -> None:
        if self.driver and not self.driver.done():
            self.driver.cancel()
            try:
                await self.driver
            except asyncio.CancelledError:
                pass
        self.driver = None

    async def _drive(self) -> None:
        """手番が人間以外である限り着手を続ける（AI/VLM 同士なら終局まで）。"""
        try:
            while not self.game.is_over:
                kind = self.game.current_player_kind()
                if kind == HUMAN:
                    break
                game = self.game
                await self.broadcast_state(thinking=game.board.turn)
                if kind == VLM:
                    played = await self._play_vlm_turn(game)
                else:
                    played = await self._play_engine_turn(game)
                if not played:
                    break
                await self.broadcast_state()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("driver failed")

    async def _play_engine_turn(self, game: Game) -> bool:
        """Player A の1手。"""
        move, search = await asyncio.to_thread(game.ai_move)
        if move is None:  # 合法手なし: Board 側でパス処理済みのはず
            return False
        if self.wait_enabled:
            # 仕様 5.3: 「考えている感」を出すための演出ディレイ（Player A 専用）
            await asyncio.sleep(WAIT_SECONDS)
        async with self.lock:
            if game is not self.game:  # 対局がリセットされた
                return False
            record = game.play(move, search)
        self._log_move(record)
        return True

    async def _play_vlm_turn(self, game: Game) -> bool:
        """Player B の1手。スクショ→VLM→検証→（必要なら）フォールバック。"""
        player = await self.vlm_player()
        turn = await player.choose_move(game.board)
        async with self.lock:
            if game is not self.game:
                return False
            record = game.play(turn.move, vlm=turn.summary())
        self._log_move(record, screenshot=turn.screenshot)
        return True


hub = Hub()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    # 撮影用ブラウザと VLM クライアントを閉じる
    await hub.shutdown()


app = FastAPI(title="AIreversi", lifespan=lifespan)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/levels")
async def levels() -> dict:
    """強さ5段階の一覧（スライダーの目盛りに使う）。"""
    return {"levels": describe_levels()}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await hub.connect(ws)
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            try:
                if kind == "new_game":
                    await hub.new_game(msg.get("mode", DEFAULT_MODE),
                                       str(msg.get("level", DEFAULT_LEVEL)))
                elif kind == "move":
                    await hub.human_move(str(msg["square"]))
                elif kind == "wait":
                    hub.set_wait(bool(msg.get("enabled", True)))
                    await hub.broadcast_state()
                elif kind == "disclose":
                    hub.set_disclose(bool(msg.get("enabled", False)))
                    await hub.broadcast_state()
                elif kind == "state":
                    await hub.send(ws, hub.state())
                else:
                    raise ValueError(f"unknown command: {kind!r}")
            except (ValueError, KeyError) as e:
                await hub.send(ws, {"type": "error", "message": str(e)})
    except WebSocketDisconnect:
        pass
    finally:
        hub.disconnect(ws)


app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
