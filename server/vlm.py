"""Player B: Nemotron 3 (VLM) クライアント.

llama.cpp の ``llama-server`` を OpenAI 互換 API (``/v1/chat/completions``) で叩く。
盤面は **画像でのみ** 渡す（仕様 4 の前提）。合法手一覧やテキスト表現は送らない。

llama-server の起動は ``scripts/start_vlm.sh`` を参照。
LLaVA-NPU での実績どおり ``--reasoning off`` が必須（Reasoning モデルは
これを付けないと思考トークンで ``n_predict`` を使い切る）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from dataclasses import dataclass, field

import httpx

log = logging.getLogger("aireversi.vlm")

DEFAULT_BASE_URL = "http://127.0.0.1:8081"

# --- プロンプト --------------------------------------------------------------
#
# **プロンプトは短い日本語で書くこと。** この GGUF + llama.cpp b10364 の組み合わせでは、
# 長い（特に英語の）プロンプトを与えるとモデルが思考モードに入り、<think> の中で
# 生成されるトークンが1つも文字にならない（content が空のまま max_tokens に達する）。
# さらに一度その状態になると llama-server は以後すべてのリクエストで空を返すようになり、
# プロセスを再起動するまで直らない（詳細は README の「VLM に関する既知の問題」）。
#
# LLaVA-NPU が短い日本語プロンプトを使っているのは実質この回避策にあたる（確定事項5）。

#: 出力を厳密な JSON 1行に固定する（仕様 4.3 / 確定事項3）。
MOVE_SYSTEM_PROMPT = "あなたはリバーシのプレイヤーです。JSONだけで答えてください。"

# 例示マスを書くとモデルがそれをそのまま返してくる（D3と書けばD3、F5と書けばF5）ので、
# 出力形式は response_format の JSON モードに任せ、プロンプトには例を書かない。
# 「```は付けない」は必須。これが無いとモデルは ```json フェンスで包んでくるため、
# 確定事項3の厳密JSONパースに毎回失敗する（実測: 却下理由の65%がこれだった）。
MOVE_PROMPT = (
    "この盤面の各マスには座標が書いてあります。"
    "{color}の石を置ける空きマスを1つ選び、そのマスの座標を move キーの JSON で答えてください。"
    "\n```は付けないでください。"
)

# 合法手を開示するモード用（仕様 4.3 の「合法手一覧は渡さない」を外した運用）。
# 候補を示すぶん盤面を読む負荷が下がるので、Player B は「見て指す」より
# 「候補から選ぶ」タスクになる。切り替えはサイドパネルのトグルから。
# 合法手の開示は **画像に印を描くだけ** で行い、プロンプトは上の MOVE_PROMPT のまま
# 変えない。実測（4局面）:
#   基本プロンプト + 印なし画像 … 合法手 1/4
#   基本プロンプト + 印つき画像 … 合法手 3/4   ← これを採用
#   印を説明する文を足す        … パース 0/4（```json フェンスが復活する）
#   候補の座標をテキストで列挙  … 応答が空になり llama-server が壊れる
# つまりこのモデルは「印」を説明されなくても使えるが、プロンプトをいじると壊れる。

BOARD_SYSTEM_PROMPT = "あなたは画像を読み取ってJSONだけで答えるアシスタントです。"

# 8x8のグリッドを書き写させると行がずれて破綻するが、「石があるマスの座標を挙げる」
# 形式ならマス内の座標ラベルを直接読めるので精度が大きく上がる（Phase 3 の計測より）。
BOARD_PROMPT = (
    "この盤面で石が置いてあるマスを、マス内に書かれた座標で列挙してください。"
    '{"black": ["D4"], "white": ["D5"]} の形式で答えてください。'
)

#: 手番の色を日本語表記にする（プロンプト埋め込み用）。
COLOR_LABEL = {"black": "黒", "white": "白"}

_SQUARE_RE = re.compile(r"^[A-H][1-8]$")

#: 盤面転写で受け入れる文字（モデルの表記ゆれを最小限だけ吸収する）。
_CELL_CHARS = {"B": "B", "X": "B", "*": "B",
               "W": "W", "O": "W",
               ".": ".", "E": ".", "_": ".", " ": ".", "-": "."}


class VlmError(RuntimeError):
    """llama-server との通信に失敗した。"""


@dataclass
class VlmReply:
    """1回の問い合わせの結果。ログ（確定事項6）にそのまま残せる形にしてある。"""

    raw: str                       # モデルの生出力
    move: str | None = None        # パースできた着手（A1〜H8）
    error: str | None = None       # パース失敗の理由
    usage: dict = field(default_factory=dict)


def parse_move(text: str) -> VlmReply:
    """厳密な JSON ``{"move": "D3"}`` だけを受け付ける（確定事項3）。

    前後に説明文が付いていればパースエラーとして扱い、リトライフローに乗せる。
    """
    raw = text.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return VlmReply(raw=raw, error=f"not valid JSON ({e.msg})")
    if not isinstance(data, dict):
        return VlmReply(raw=raw, error="JSON is not an object")
    if "move" not in data:
        return VlmReply(raw=raw, error='JSON has no "move" key')
    move = data["move"]
    if not isinstance(move, str):
        return VlmReply(raw=raw, error='"move" is not a string')
    move = move.strip().upper()
    if not _SQUARE_RE.match(move):
        return VlmReply(raw=raw, error=f'"{move}" is not a square between A1 and H8')
    return VlmReply(raw=raw, move=move)


def parse_board(text: str) -> tuple[str | None, str | None]:
    """VLM の盤面読み取りを 64 文字の盤面表現に変換する。``(board, error)``。

    ``{"black": [...], "white": [...]}``（マスの列挙、現行のプロンプト）と
    ``{"rows": [...]}``（8x8のグリッド）の両方を受け付ける。
    """
    raw = text.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return None, f"not valid JSON ({e.msg})"
    if not isinstance(data, dict):
        return None, "JSON is not an object"
    if "black" in data or "white" in data:
        return _board_from_squares(data)
    if "rows" not in data:
        return None, 'JSON has no "black"/"white" or "rows" key'
    rows = data["rows"]
    if not isinstance(rows, list) or len(rows) != 8:
        return None, "rows must be a list of 8 strings"
    cells = []
    for row in rows:
        # マスを空白区切りで返してくることがあるので、空白は取り除いて数える
        if isinstance(row, str):
            row = row.replace(" ", "").replace("　", "")
        if not isinstance(row, str) or len(row) != 8:
            return None, f"row {row!r} is not 8 characters"
        for ch in row.upper():
            mapped = _CELL_CHARS.get(ch)
            if mapped is None:
                return None, f"unexpected character {ch!r}"
            cells.append(mapped)
    return "".join(cells), None


def _board_from_squares(data: dict) -> tuple[str | None, str | None]:
    """``{"black": ["D4"], "white": ["D5"]}`` を 64 文字の盤面表現にする。"""
    cells = ["."] * 64
    for key, mark in (("black", "B"), ("white", "W")):
        squares = data.get(key, [])
        if not isinstance(squares, list):
            return None, f'"{key}" is not a list'
        for square in squares:
            if not isinstance(square, str):
                return None, f'"{key}" contains a non-string entry'
            name = square.strip().upper()
            if not _SQUARE_RE.match(name):
                return None, f'"{name}" is not a square between A1 and H8'
            index = (ord(name[0]) - ord("A")) + (int(name[1]) - 1) * 8
            if cells[index] != ".":
                return None, f"{name} is listed twice"
            cells[index] = mark
    return "".join(cells), None


@dataclass
class VlmConfig:
    base_url: str = DEFAULT_BASE_URL
    model: str = "nemotron-3"   # llama-server は単一モデルなので表示用
    temperature: float = 0.1
    max_tokens: int = 96
    timeout: float = 180.0
    #: 「空応答固定」状態を検知したときに llama-server を再起動するコマンド。
    #: None にすると自動復旧しない（検知だけ行う）。
    restart_command: list[str] | None = None
    #: 再起動後に /health が返るまで待つ秒数
    restart_timeout: float = 180.0


class VlmClient:
    """llama-server への薄い HTTP クライアント。"""

    def __init__(self, config: VlmConfig | None = None,
                 client: httpx.AsyncClient | None = None) -> None:
        self.config = config or VlmConfig()
        self._client = client
        self._owns_client = client is None

    async def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.timeout)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def health(self) -> bool:
        try:
            http = await self._http()
            res = await http.get(f"{self.config.base_url}/health", timeout=5.0)
            return res.status_code == 200
        except httpx.HTTPError:
            return False

    async def complete(self, image_png: bytes, prompt: str, system: str,
                       max_tokens: int | None = None,
                       temperature: float | None = None) -> str:
        """画像＋プロンプトを送り、モデルの生出力を返す。

        ``max_tokens`` は余裕を持たせること。生成が打ち切られる
        （finish_reason=length）と llama-server が空応答固定の状態に落ちる。
        """
        b64 = base64.b64encode(image_png).decode("ascii")
        payload = {
            "model": self.config.model,
            "temperature": (self.config.temperature if temperature is None
                            else temperature),
            "max_tokens": max_tokens or self.config.max_tokens,
            # llama.cpp の JSON モード。これが無いとモデルが ```json フェンスを
            # 付けてきて、厳密JSONのパース（確定事項3）に毎回失敗する。
            # スキーマ付き（文法制約）はこのビルドでは初期化に失敗するため使わない。
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                },
            ],
        }
        http = await self._http()
        url = f"{self.config.base_url.rstrip('/')}/v1/chat/completions"
        try:
            res = await http.post(url, json=payload)
            res.raise_for_status()
            data = res.json()
        except httpx.HTTPError as e:
            raise VlmError(f"llama-server request failed: {e}") from e
        except json.JSONDecodeError as e:
            raise VlmError(f"llama-server returned non-JSON: {e}") from e
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise VlmError(f"unexpected response shape: {data!r}") from e

    async def is_degraded(self) -> bool:
        """「空応答固定」状態に落ちていないかを短いテキスト質問で確かめる。

        この状態になると画像・プロンプトによらず全リクエストが空を返すので、
        画像なしの軽い質問1回（0.3秒程度）で判定できる。
        """
        payload = {
            "model": self.config.model, "temperature": 0.1, "max_tokens": 16,
            "messages": [{"role": "user", "content": "1たす1は？"}],
        }
        http = await self._http()
        url = f"{self.config.base_url.rstrip('/')}/v1/chat/completions"
        try:
            res = await http.post(url, json=payload, timeout=30.0)
            res.raise_for_status()
            content = res.json()["choices"][0]["message"]["content"] or ""
        except (httpx.HTTPError, KeyError, IndexError, TypeError,
                json.JSONDecodeError):
            return False  # 通信不能は別の問題なので、ここでは「壊れていない」扱い
        return not content.strip()

    async def restart(self) -> bool:
        """llama-server を再起動して復旧させる。成功したら True。

        「空応答固定」状態はプロセス再起動でしか直らない（README 参照）。
        """
        if not self.config.restart_command:
            return False
        log.warning("llama-server が空応答固定になったため再起動します: %s",
                    " ".join(self.config.restart_command))
        proc = await asyncio.create_subprocess_exec(
            *self.config.restart_command,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=self.config.restart_timeout)
        except TimeoutError:
            proc.kill()
            log.error("llama-server の再起動がタイムアウトしました")
            return False
        deadline = asyncio.get_running_loop().time() + 30
        while asyncio.get_running_loop().time() < deadline:
            if await self.health():
                log.info("llama-server の再起動が完了しました")
                return True
            await asyncio.sleep(1.0)
        log.error("再起動後も llama-server が応答しません")
        return False

    async def ask_move(self, image_png: bytes, color: str,
                       retry_note: str | None = None,
                       temperature: float | None = None) -> VlmReply:
        """盤面画像から着手を1つ選ばせる。``retry_note`` は前回の失敗理由。

        合法手を開示するかどうかは**画像側**（印を描くか）で決まるので、
        ここでのプロンプトは常に同じ。
        """
        prompt = MOVE_PROMPT.format(color=COLOR_LABEL.get(color, color))
        if retry_note:
            # 再プロンプトも短く保つ（長くすると思考モードに入って空応答になる）。
            # 合法手のヒントは決して与えない（仕様 4.3）。
            prompt += f"\n{retry_note}。別のマスを答えてください。"
        text = await self.complete(image_png, prompt, MOVE_SYSTEM_PROMPT,
                                   temperature=temperature)
        reply = parse_move(text)
        if not text.strip():
            reply.error = (
                "VLM returned no text (llama-server is in the degraded state; "
                "restart it — see README)"
            )
        return reply

    async def ask_board(self, image_png: bytes) -> tuple[str | None, str, str | None]:
        """盤面を読み取らせる（Phase 3 の精度検証用）。``(board, raw, error)``。"""
        # 8行×8文字＋JSON で 100 トークン前後になるので、打ち切られないよう多めに取る
        text = await self.complete(image_png, BOARD_PROMPT, BOARD_SYSTEM_PROMPT,
                                   max_tokens=256)
        board, error = parse_board(text)
        return board, text, error
