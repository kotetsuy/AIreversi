"""盤面のスクリーンショット取得（Playwright）。

仕様 4.2 の結論どおり、OS レベルのスクショツールではなく Playwright の
element-scoped screenshot を使う。撮影対象は ``#board-capture``
（盤面 + A-H / 1-8 の座標ラベル + 余白）。

Player B に渡す画像なので、**合法手ハイライトは必ず消す**（``?hints=0``）。
これを忘れると合法手一覧を画像経由で渡すことになり、仕様 4.3 の前提が崩れる。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from playwright.async_api import Browser, Page, async_playwright

BOARD_SELECTOR = "#board-capture"
DEFAULT_GAME_URL = "http://127.0.0.1:8000/"


@dataclass
class CaptureConfig:
    url: str = DEFAULT_GAME_URL
    #: 撮影用ページの表示倍率。盤面 568px を拡大して VLM に読みやすくする
    #: （仕様 8: 解像度不足による誤読対策）。
    device_scale_factor: float = 2.0
    ready_timeout: float = 10.0
    poll_interval: float = 0.05
    #: 各マス内に座標ラベル（A1〜H8）を描く。VLM が行と列を数えなくて済むようにする
    #: （全マス一様に描くので、どこが空きかという情報は漏れない）。
    cell_labels: bool = True
    #: 合法手マーカーを消さずに撮る＝Player B に合法手を**画像で**開示する。
    #: 仕様 4.3 の前提を外すモード。既定は False（＝ハイライトを消して撮る）。
    show_hints: bool = False


class BoardCapture:
    """撮影専用の Chromium ページを1枚だけ立ち上げ、使い回す。

    起動コストが大きいので、1手ごとに開き直さず、対局中は開いたままにする。
    """

    def __init__(self, config: CaptureConfig | None = None) -> None:
        self.config = config or CaptureConfig()
        self._pw = None
        self._browser: Browser | None = None
        self._page: Page | None = None

    async def start(self) -> None:
        if self._page is not None:
            return
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=True)
        context = await self._browser.new_context(
            viewport={"width": 900, "height": 900},
            device_scale_factor=self.config.device_scale_factor,
        )
        self._page = await context.new_page()
        await self._page.goto(self._capture_url(), wait_until="domcontentloaded")
        await self._page.wait_for_selector(BOARD_SELECTOR, state="visible")

    async def aclose(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
        self._page = None

    def _capture_url(self, extra: str = "") -> str:
        """撮影用の URL。既定では合法手ハイライトを切る（仕様 4.3）。"""
        params = ["hints=1" if self.config.show_hints else "hints=0"]
        if self.config.cell_labels:
            params.append("cells=1")
        if extra:
            params.append(extra)
        sep = "&" if "?" in self.config.url else "?"
        return f"{self.config.url}{sep}{'&'.join(params)}"

    async def wait_for_board(self, board: str) -> bool:
        """ページが目的の局面を描画し終えるまで待つ（古いフレームを撮らないため）。

        ``web/app.js`` が ``document.body.dataset.board`` に描画済みの盤面を
        書き出しているので、それを突き合わせる。
        """
        page = self._require_page()
        deadline = asyncio.get_running_loop().time() + self.config.ready_timeout
        while asyncio.get_running_loop().time() < deadline:
            rendered = await page.evaluate("document.body.dataset.board || ''")
            if rendered == board:
                return True
            await asyncio.sleep(self.config.poll_interval)
        return False

    async def screenshot(self, board: str | None = None) -> bytes:
        """``#board-capture`` を PNG で撮る。

        ``board`` を渡すと、その局面が描画されるまで待ってから撮影する。
        """
        page = self._require_page()
        if board is not None and not await self.wait_for_board(board):
            raise TimeoutError(
                f"board did not render within {self.config.ready_timeout}s"
            )
        # 開示モードの ON/OFF は対局中に切り替わりうるので、撮る直前に合わせる
        await page.evaluate(
            """(on) => {
                const cb = document.getElementById('hints');
                if (cb && cb.checked !== on) {
                    cb.checked = on;
                    cb.dispatchEvent(new Event('change'));
                }
            }""",
            self.config.show_hints,
        )
        element = await page.wait_for_selector(BOARD_SELECTOR, state="visible")
        return await element.screenshot(type="png")

    async def screenshot_position(self, board: str, turn: str,
                                  legal_moves: list[str] | None = None) -> bytes:
        """固定局面表示モード（``?board=``）で任意の局面を撮る（Phase 3 検証用）。

        ``show_hints`` が有効なときは、固定局面には合法手が無いので
        ``legal_moves`` で渡す必要がある。
        """
        page = self._require_page()
        extra = f"board={board}&turn={turn}"
        if self.config.show_hints and legal_moves:
            extra += f"&moves={','.join(legal_moves)}"
        url = self._capture_url(extra)
        await page.goto(url, wait_until="domcontentloaded")
        element = await page.wait_for_selector(BOARD_SELECTOR, state="visible")
        return await element.screenshot(type="png")

    def _require_page(self) -> Page:
        if self._page is None:
            raise RuntimeError("BoardCapture.start() has not been called")
        return self._page

    async def __aenter__(self) -> "BoardCapture":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
