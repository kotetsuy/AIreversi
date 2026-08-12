"""Reversi ルールエンジン（bitboard 表現）.

盤面は 2 つの 64bit 整数 (black, white) で表現する。
ビット位置は ``index = row * 8 + col``:

- ``col`` 0..7 が A..H（左→右）
- ``row`` 0..7 が 1..8（上→下）

したがって bit0 = A1（左上）、bit63 = H8（右下）。
"""

from __future__ import annotations

BLACK = "black"
WHITE = "white"

FULL = 0xFFFFFFFFFFFFFFFF
NOT_A_FILE = 0xFEFEFEFEFEFEFEFE  # A列(col0)を除いたマスク
NOT_H_FILE = 0x7F7F7F7F7F7F7F7F  # H列(col7)を除いたマスク

# (左シフト量, 右シフト量, シフト後に適用するマスク) の 8 方向。
# 左シフト = 盤面上で「後ろ方向」(index 増加)、右シフト = index 減少。
_DIRS = (
    (1, 0, NOT_A_FILE),   # E  : col+1
    (0, 1, NOT_H_FILE),   # W  : col-1
    (0, 8, FULL),         # N  : row-1
    (8, 0, FULL),         # S  : row+1
    (0, 7, NOT_A_FILE),   # NE : row-1, col+1
    (0, 9, NOT_H_FILE),   # NW : row-1, col-1
    (9, 0, NOT_A_FILE),   # SE : row+1, col+1
    (7, 0, NOT_H_FILE),   # SW : row+1, col-1
)


def _shift(bb: int, left: int, right: int, mask: int) -> int:
    if left:
        return (bb << left) & mask & FULL
    return (bb >> right) & mask


def neighbors(bb: int) -> int:
    """立っているビットの8近傍を、**自身を含めて** 集めたマスク（3x3 に膨張）。

    用途は潜在モビリティ（``neighbors(石) & 空きマス``）なので、
    自身のビットは空きマスとの AND で必ず落ちる。
    """
    h = bb & NOT_A_FILE
    j = bb & NOT_H_FILE
    spread = (h >> 1) | (j << 1) | bb
    return (spread | (spread << 8) | (spread >> 8)) & FULL


def initial_position() -> tuple[int, int]:
    """初期配置 (black, white) を返す。D5/E4 が黒、D4/E5 が白。"""
    black = bit("D5") | bit("E4")
    white = bit("D4") | bit("E5")
    return black, white


# --- マス表記の変換 ---------------------------------------------------------

def index_of(square: str) -> int:
    """"D3" のようなマス表記を bit index に変換する。"""
    s = square.strip().upper()
    if len(s) != 2 or not ("A" <= s[0] <= "H") or not ("1" <= s[1] <= "8"):
        raise ValueError(f"invalid square: {square!r}")
    col = ord(s[0]) - ord("A")
    row = int(s[1]) - 1
    return row * 8 + col


def square_of(index: int) -> str:
    """bit index をマス表記に変換する。"""
    if not 0 <= index < 64:
        raise ValueError(f"invalid index: {index}")
    return f"{chr(ord('A') + index % 8)}{index // 8 + 1}"


def bit(square: str) -> int:
    return 1 << index_of(square)


def bits_to_squares(bb: int) -> list[str]:
    """ビットボードに立っているマスを A1→H8 の順で列挙する。"""
    out = []
    while bb:
        lsb = bb & -bb
        out.append(square_of(lsb.bit_length() - 1))
        bb ^= lsb
    return out


def popcount(bb: int) -> int:
    return bb.bit_count()


# --- 合法手生成 / 着手 -------------------------------------------------------

def legal_moves_bb_ref(player: int, opponent: int) -> int:
    """合法手生成の参照実装（読みやすさ優先）。

    実際の探索では下の展開版を使う。両者が一致することはテストで担保する。
    """
    empty = ~(player | opponent) & FULL
    moves = 0
    for left, right, mask in _DIRS:
        # player の石に隣接する opponent の石の連なりを伸ばし、その先の空きが合法手。
        run = opponent & _shift(player, left, right, mask)
        for _ in range(5):
            run |= opponent & _shift(run, left, right, mask)
        moves |= empty & _shift(run, left, right, mask)
    return moves


def flips_bb_ref(player: int, opponent: int, move_bb: int) -> int:
    """反転計算の参照実装（読みやすさ優先）。"""
    flips = 0
    for left, right, mask in _DIRS:
        line = 0
        cur = _shift(move_bb, left, right, mask)
        while cur & opponent:
            line |= cur
            cur = _shift(cur, left, right, mask)
        if cur & player:  # 自石で挟めた場合のみ確定
            flips |= line
    return flips


# --- 展開版（探索のホットパス） ---------------------------------------------
# 相手石マスクから端の列/行をあらかじめ除いておくと、シフトごとの回り込み対策が
# 不要になり、8方向すべてを分岐なしの直線コードで書ける（参照実装比 約4倍）。
# 裏返る石は盤の端には来ない（挟むための自石が盤外になるため）ので、
# この除外で手を取りこぼすことはない。
_M_H = 0x7E7E7E7E7E7E7E7E  # 横方向: A列・H列を除く
_M_V = 0x00FFFFFFFFFFFF00  # 縦方向: 1行目・8行目を除く
_M_D = 0x007E7E7E7E7E7E00  # 斜め方向: 外周を除く


def legal_moves_bb(player: int, opponent: int) -> int:
    """手番側 ``player`` の合法手をビットボードで返す。"""
    moves = 0

    m = opponent & _M_H
    f = m & (player << 1)
    f |= m & (f << 1); f |= m & (f << 1); f |= m & (f << 1)
    f |= m & (f << 1); f |= m & (f << 1)
    moves |= f << 1
    f = m & (player >> 1)
    f |= m & (f >> 1); f |= m & (f >> 1); f |= m & (f >> 1)
    f |= m & (f >> 1); f |= m & (f >> 1)
    moves |= f >> 1

    m = opponent & _M_V
    f = m & (player << 8)
    f |= m & (f << 8); f |= m & (f << 8); f |= m & (f << 8)
    f |= m & (f << 8); f |= m & (f << 8)
    moves |= f << 8
    f = m & (player >> 8)
    f |= m & (f >> 8); f |= m & (f >> 8); f |= m & (f >> 8)
    f |= m & (f >> 8); f |= m & (f >> 8)
    moves |= f >> 8

    m = opponent & _M_D
    f = m & (player << 9)
    f |= m & (f << 9); f |= m & (f << 9); f |= m & (f << 9)
    f |= m & (f << 9); f |= m & (f << 9)
    moves |= f << 9
    f = m & (player >> 9)
    f |= m & (f >> 9); f |= m & (f >> 9); f |= m & (f >> 9)
    f |= m & (f >> 9); f |= m & (f >> 9)
    moves |= f >> 9
    f = m & (player << 7)
    f |= m & (f << 7); f |= m & (f << 7); f |= m & (f << 7)
    f |= m & (f << 7); f |= m & (f << 7)
    moves |= f << 7
    f = m & (player >> 7)
    f |= m & (f >> 7); f |= m & (f >> 7); f |= m & (f >> 7)
    f |= m & (f >> 7); f |= m & (f >> 7)
    moves |= f >> 7

    return moves & ~(player | opponent) & FULL


def flips_bb(player: int, opponent: int, move_bb: int) -> int:
    """``move_bb`` に着手したとき裏返る相手石をビットボードで返す（非合法なら 0）。"""
    flipped = 0

    m = opponent & _M_H
    f = m & (move_bb << 1)
    f |= m & (f << 1); f |= m & (f << 1); f |= m & (f << 1)
    f |= m & (f << 1); f |= m & (f << 1)
    if (f << 1) & player:
        flipped |= f
    f = m & (move_bb >> 1)
    f |= m & (f >> 1); f |= m & (f >> 1); f |= m & (f >> 1)
    f |= m & (f >> 1); f |= m & (f >> 1)
    if (f >> 1) & player:
        flipped |= f

    m = opponent & _M_V
    f = m & (move_bb << 8)
    f |= m & (f << 8); f |= m & (f << 8); f |= m & (f << 8)
    f |= m & (f << 8); f |= m & (f << 8)
    if (f << 8) & player:
        flipped |= f
    f = m & (move_bb >> 8)
    f |= m & (f >> 8); f |= m & (f >> 8); f |= m & (f >> 8)
    f |= m & (f >> 8); f |= m & (f >> 8)
    if (f >> 8) & player:
        flipped |= f

    m = opponent & _M_D
    f = m & (move_bb << 9)
    f |= m & (f << 9); f |= m & (f << 9); f |= m & (f << 9)
    f |= m & (f << 9); f |= m & (f << 9)
    if (f << 9) & player:
        flipped |= f
    f = m & (move_bb >> 9)
    f |= m & (f >> 9); f |= m & (f >> 9); f |= m & (f >> 9)
    f |= m & (f >> 9); f |= m & (f >> 9)
    if (f >> 9) & player:
        flipped |= f
    f = m & (move_bb << 7)
    f |= m & (f << 7); f |= m & (f << 7); f |= m & (f << 7)
    f |= m & (f << 7); f |= m & (f << 7)
    if (f << 7) & player:
        flipped |= f
    f = m & (move_bb >> 7)
    f |= m & (f >> 7); f |= m & (f >> 7); f |= m & (f >> 7)
    f |= m & (f >> 7); f |= m & (f >> 7)
    if (f >> 7) & player:
        flipped |= f

    return flipped


def apply_move(player: int, opponent: int, move_bb: int) -> tuple[int, int]:
    """着手を適用し、``(次の手番側=元の相手, 元の手番側)`` を返す。

    戻り値は手番交代後の視点 ``(player, opponent)`` になっている。
    非合法手の場合は ``ValueError``。
    """
    flips = flips_bb(player, opponent, move_bb)
    if not flips:
        raise ValueError(f"illegal move: {bits_to_squares(move_bb)}")
    player |= move_bb | flips
    opponent &= ~flips & FULL
    return opponent, player


class Board:
    """黒番/白番を意識した薄いラッパ。ルールエンジンの公開 API。"""

    __slots__ = ("black", "white", "turn")

    def __init__(self, black: int | None = None, white: int | None = None,
                 turn: str = BLACK) -> None:
        if black is None or white is None:
            black, white = initial_position()
        self.black = black
        self.white = white
        self.turn = turn

    def copy(self) -> "Board":
        return Board(self.black, self.white, self.turn)

    @property
    def opponent_color(self) -> str:
        return WHITE if self.turn == BLACK else BLACK

    def _pov(self) -> tuple[int, int]:
        """手番側視点の (player, opponent) を返す。"""
        return (self.black, self.white) if self.turn == BLACK else (self.white, self.black)

    def legal_moves(self) -> list[str]:
        return bits_to_squares(legal_moves_bb(*self._pov()))

    def has_legal_move(self, color: str | None = None) -> bool:
        if color is None or color == self.turn:
            p, o = self._pov()
        else:
            p, o = ((self.black, self.white) if color == BLACK else (self.white, self.black))
        return legal_moves_bb(p, o) != 0

    def is_legal(self, square: str) -> bool:
        p, o = self._pov()
        return bool(legal_moves_bb(p, o) & bit(square))

    def play(self, square: str) -> list[str]:
        """着手して手番を進める。裏返ったマスの一覧を返す。

        相手に合法手が無ければ自動でパスし、手番は自分のまま維持される。
        """
        move_bb = bit(square)
        p, o = self._pov()
        flips = flips_bb(p, o, move_bb)
        if not flips:
            raise ValueError(f"illegal move for {self.turn}: {square}")
        p |= move_bb | flips
        o &= ~flips & FULL
        if self.turn == BLACK:
            self.black, self.white = p, o
        else:
            self.white, self.black = p, o
        self.turn = self.opponent_color
        if not self.has_legal_move() and self.has_legal_move(self.opponent_color):
            self.turn = self.opponent_color  # 相手に手が無いのでパス（手番を戻す）
        return bits_to_squares(flips)

    def is_game_over(self) -> bool:
        """両者とも合法手が無ければ終局。"""
        return not (self.has_legal_move(BLACK) or self.has_legal_move(WHITE))

    def counts(self) -> dict[str, int]:
        return {BLACK: popcount(self.black), WHITE: popcount(self.white)}

    def empty_count(self) -> int:
        return 64 - popcount(self.black | self.white)

    def winner(self) -> str | None:
        """終局時の勝者。引き分けは ``"draw"``、未終局は ``None``。"""
        if not self.is_game_over():
            return None
        c = self.counts()
        if c[BLACK] > c[WHITE]:
            return BLACK
        if c[WHITE] > c[BLACK]:
            return WHITE
        return "draw"

    def to_string(self) -> str:
        """UI 送信用の 64 文字表現（'B' / 'W' / '.'、A1→H8 順）。"""
        cells = []
        for i in range(64):
            m = 1 << i
            cells.append("B" if self.black & m else "W" if self.white & m else ".")
        return "".join(cells)

    @classmethod
    def from_string(cls, s: str, turn: str = BLACK) -> "Board":
        """``to_string`` の逆変換（テスト・局面セットアップ用）。"""
        s = "".join(s.split())
        if len(s) != 64:
            raise ValueError(f"expected 64 cells, got {len(s)}")
        black = white = 0
        for i, ch in enumerate(s):
            if ch in "Bb*X":
                black |= 1 << i
            elif ch in "WwO":
                white |= 1 << i
        return cls(black, white, turn)

    def __repr__(self) -> str:
        c = self.counts()
        return f"<Board turn={self.turn} black={c[BLACK]} white={c[WHITE]}>"
