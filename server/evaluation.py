"""評価関数群（仕様 3.2 の5段階が使い分ける）。

すべての評価関数は ``f(player, opponent, empties) -> int`` で、
**手番側 (player) から見た** 評価値を返す。返り値のスケールは
おおむね ±2000 に収まり、探索側の終局スコア（石数差 × 10000）とは
桁が重ならないようにしてある。
"""

from __future__ import annotations

from .bitboard import FULL, legal_moves_bb, neighbors, popcount

# --- 位置評価テーブル -------------------------------------------------------
# 角が高く、角の隣（C/X マス）が大きく負の定番の重み。
WEIGHTS = (
    120, -20,  20,   5,   5,  20, -20, 120,
    -20, -40,  -5,  -5,  -5,  -5, -40, -20,
     20,  -5,  15,   3,   3,  15,  -5,  20,
      5,  -5,   3,   3,   3,   3,  -5,   5,
      5,  -5,   3,   3,   3,   3,  -5,   5,
     20,  -5,  15,   3,   3,  15,  -5,  20,
    -20, -40,  -5,  -5,  -5,  -5, -40, -20,
    120, -20,  20,   5,   5,  20, -20, 120,
)

# 1バイト（1行分）ごとに重み和を引けるようにした 8 x 256 のテーブル。
# ビットを1つずつ走査するより数倍速い。
_POS = tuple(
    tuple(
        sum(WEIGHTS[row * 8 + col] for col in range(8) if byte >> col & 1)
        for byte in range(256)
    )
    for row in range(8)
)


def positional_score(bb: int) -> int:
    """位置評価テーブルによる素点。"""
    return (
        _POS[0][bb & 0xFF]
        + _POS[1][bb >> 8 & 0xFF]
        + _POS[2][bb >> 16 & 0xFF]
        + _POS[3][bb >> 24 & 0xFF]
        + _POS[4][bb >> 32 & 0xFF]
        + _POS[5][bb >> 40 & 0xFF]
        + _POS[6][bb >> 48 & 0xFF]
        + _POS[7][bb >> 56 & 0xFF]
    )


# --- 確定石（辺・角の安定性） ------------------------------------------------
# 1本の辺（8マス）について:
#   - その辺が全て埋まっていれば、そこにある自石は全て確定石
#   - そうでなければ、端（＝角）から連続している自石が確定石
# という近似で数える。角は2辺に属するので重複して数えられるが、
# 「角を取ると強い」という方向に働くのでそのまま利用する。
def _anchored_bits(byte: int) -> int:
    """辺の自石パターンから、両端から連続している（＝確定している）ビットを返す。"""
    stable = 0
    i = 0
    while i < 8 and byte >> i & 1:
        stable |= 1 << i
        i += 1
    i = 7
    while i >= 0 and byte >> i & 1:
        stable |= 1 << i
        i -= 1
    return stable


_ANCHORED = tuple(_anchored_bits(byte).bit_count() for byte in range(256))

FILE_A = 0x0101010101010101
FILE_H = 0x8080808080808080
_MAGIC = 0x0102040810204080


def file_byte(bb: int, file_mask: int, shift: int) -> int:
    """縦1列のビットを1バイトに畳み込む（乗算による gather）。"""
    return ((((bb & file_mask) >> shift) * _MAGIC) & FULL) >> 56


def stable_count(player: int, filled: int) -> int:
    """辺・角ベースの確定石数（近似）。"""
    top_p, top_f = player & 0xFF, filled & 0xFF
    bot_p, bot_f = player >> 56 & 0xFF, filled >> 56 & 0xFF
    left_p, left_f = file_byte(player, FILE_A, 0), file_byte(filled, FILE_A, 0)
    right_p, right_f = file_byte(player, FILE_H, 7), file_byte(filled, FILE_H, 7)
    total = 0
    for own, both in ((top_p, top_f), (bot_p, bot_f),
                      (left_p, left_f), (right_p, right_f)):
        total += own.bit_count() if both == 0xFF else _ANCHORED[own]
    return total


# --- レベル別の評価関数 -----------------------------------------------------

def disc_diff(player: int, opponent: int, empties: int) -> int:
    """初心者：石数のみ。"""
    return (popcount(player) - popcount(opponent)) * 10


def disc_mobility(player: int, opponent: int, empties: int) -> int:
    """中級者：石数＋着手可能数（モビリティ）。"""
    discs = popcount(player) - popcount(opponent)
    mobility = popcount(legal_moves_bb(player, opponent)) - popcount(
        legal_moves_bb(opponent, player)
    )
    return discs + mobility * 10


def positional(player: int, opponent: int, empties: int) -> int:
    """上級者：位置評価テーブル＋モビリティ＋確定石。"""
    if empties == 0:
        return (popcount(player) - popcount(opponent)) * 100
    filled = player | opponent
    pos = positional_score(player) - positional_score(opponent)
    mobility = popcount(legal_moves_bb(player, opponent)) - popcount(
        legal_moves_bb(opponent, player)
    )
    stable = stable_count(player, filled) - stable_count(opponent, filled)
    score = pos + mobility * 15 + stable * 30
    if empties <= 10:  # 終盤は石数の比重を上げる
        score += (popcount(player) - popcount(opponent)) * 10
    return score


def advanced(player: int, opponent: int, empties: int) -> int:
    """世界チャンピオン／最強：上級評価＋潜在モビリティ・辺の安定性・パリティ。"""
    if empties == 0:
        return (popcount(player) - popcount(opponent)) * 100
    filled = player | opponent
    empty = ~filled & FULL

    pos = positional_score(player) - positional_score(opponent)
    mobility = popcount(legal_moves_bb(player, opponent)) - popcount(
        legal_moves_bb(opponent, player)
    )
    # 潜在モビリティ：相手石に接する空きマス（＝将来自分が打てる候補）が多いほど良い
    potential = popcount(neighbors(opponent) & empty) - popcount(
        neighbors(player) & empty
    )
    stable = stable_count(player, filled) - stable_count(opponent, filled)

    if empties > 16:
        return pos * 2 + mobility * 25 + potential * 5 + stable * 40
    # 終盤：石数とパリティ（空きマスが奇数なら手番側が最終手を取れる）を加味する
    discs = popcount(player) - popcount(opponent)
    parity = 15 if empties & 1 else -15
    return pos + mobility * 15 + stable * 50 + discs * 12 + parity
