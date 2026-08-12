"""Player A: 探索型オセロエンジン.

negamax + αβ に、以下を載せている:

- 反復深化（時間切れで打ち切り、直前の反復の結果を採用）
- 置換表（トランスポジションテーブル）と、そこから得た最善手優先のムーブオーダリング
- 終盤の完全読み（残り空きマス <= ``Level.exact_empties`` なら終局まで探索）

強さの差は :mod:`server.levels` のパラメータ（深さ・評価関数・揺らぎ・
完全読み閾値・時間上限）だけで付ける。
"""

from __future__ import annotations

import random
import time

from .bitboard import BLACK, Board, apply_move, legal_moves_bb, popcount, square_of
from .evaluation import WEIGHTS
from .levels import DEFAULT_LEVEL, Level, get_level

INF = 1 << 30
#: 終局スコアの倍率。評価関数の値域（±2000程度）と桁が重ならないようにする。
TERMINAL_SCALE = 10_000

# 置換表のエントリ種別
_EXACT, _LOWER, _UPPER = 0, 1, 2

_TT_MAX = 400_000
_TIME_CHECK_MASK = 0x3FF  # 1024 ノードごとに時計を見る
_DEEP_ORDER = 5           # この深さ以上なら子局面を展開して並べ替える


def _order_key(item):
    return item[0]


class _TimeUp(Exception):
    """思考時間の上限に達した（反復深化の打ち切り用）。"""


def _iter_bits(bb: int):
    while bb:
        lsb = bb & -bb
        yield lsb
        bb ^= lsb


class SearchEngine:
    """レベル設定に従って着手を選ぶエンジン。"""

    def __init__(self, level: Level | str = DEFAULT_LEVEL,
                 rng: random.Random | None = None) -> None:
        self.level = level
        self.rng = rng or random.Random()
        self.tt: dict[tuple[int, int], tuple[int, int, int, int]] = {}
        self.nodes = 0
        self.last_depth = 0      # 直近の探索で読み切った深さ
        self.last_score = 0
        self.last_exact = False  # 直近の探索が終局まで読み切ったか
        self._deadline: float | None = None

    @property
    def level(self) -> Level:
        return self._level

    @level.setter
    def level(self, value: Level | str) -> None:
        self._level = get_level(value) if isinstance(value, str) else value
        self._evaluate = self._level.evaluate  # ホットパスの属性参照を減らす

    # --- 公開 API -----------------------------------------------------------

    def choose_move(self, board: Board) -> str | None:
        """手番側の着手を返す。合法手が無ければ ``None``。"""
        player, opponent = (
            (board.black, board.white) if board.turn == BLACK
            else (board.white, board.black)
        )
        moves = legal_moves_bb(player, opponent)
        if not moves:
            return None

        level = self.level
        candidates = list(_iter_bits(moves))
        if level.noise and self.rng.random() < level.noise:
            self.last_depth, self.last_score, self.last_exact = 0, 0, False
            return square_of(self.rng.choice(candidates).bit_length() - 1)

        empties = 64 - popcount(player | opponent)
        # 終盤は「深さ = 空きマス数」で終局まで読み切れる。
        max_depth = empties if empties <= level.exact_empties else level.depth
        max_depth = max(1, min(max_depth, empties))

        self.nodes = 0
        self._deadline = (
            time.perf_counter() + level.time_limit if level.time_limit else None
        )
        if len(self.tt) > _TT_MAX:
            self.tt.clear()

        self.rng.shuffle(candidates)  # 同点手の選ばれ方に毎局ばらつきを出す
        best = candidates[0]
        best_score = 0
        completed = 0
        for depth in range(1, max_depth + 1):
            try:
                move, score = self._root(player, opponent, depth, best)
            except _TimeUp:
                break
            best, best_score, completed = move, score, depth
            if abs(score) >= TERMINAL_SCALE and depth >= empties:
                break  # 終局まで読み切った

        self.last_depth = completed
        self.last_score = best_score
        self.last_exact = completed >= empties
        return square_of(best.bit_length() - 1)

    # --- 探索 ---------------------------------------------------------------

    def _root(self, player: int, opponent: int, depth: int,
              prev_best: int) -> tuple[int, int]:
        moves = legal_moves_bb(player, opponent)
        alpha, best_move = -INF, prev_best
        for move, np, no in self._children(player, opponent, moves, depth, prev_best):
            score = -self._search(np, no, depth - 1, -INF, -alpha, False)
            if score > alpha:
                alpha, best_move = score, move
        return best_move, alpha

    def _search(self, player: int, opponent: int, depth: int,
                alpha: int, beta: int, passed: bool) -> int:
        self.nodes += 1
        if self._deadline is not None and not self.nodes & _TIME_CHECK_MASK:
            if time.perf_counter() > self._deadline:
                raise _TimeUp

        moves = legal_moves_bb(player, opponent)
        if not moves:
            if passed:  # 両者パス＝終局
                return (popcount(player) - popcount(opponent)) * TERMINAL_SCALE
            return -self._search(opponent, player, depth, -beta, -alpha, True)
        if depth <= 0:
            return self._evaluate(player, opponent, 64 - popcount(player | opponent))

        key = (player, opponent)
        tt_move = 0
        entry = self.tt.get(key)
        if entry is not None:
            e_depth, e_flag, e_score, tt_move = entry
            if e_depth >= depth:
                if e_flag == _EXACT:
                    return e_score
                if e_flag == _LOWER:
                    if e_score >= beta:
                        return e_score
                    alpha = max(alpha, e_score)
                elif e_score <= alpha:
                    return e_score
                else:
                    beta = min(beta, e_score)
                if alpha >= beta:
                    return e_score

        alpha0 = alpha
        best = -INF
        best_move = 0
        for move, np, no in self._children(player, opponent, moves, depth, tt_move):
            score = -self._search(np, no, depth - 1, -beta, -alpha, False)
            if score > best:
                best, best_move = score, move
                if best > alpha:
                    alpha = best
                    if alpha >= beta:
                        break

        flag = _LOWER if best >= beta else (_EXACT if best > alpha0 else _UPPER)
        self.tt[key] = (depth, flag, best, best_move)
        return best

    def _children(self, player: int, opponent: int, moves: int, depth: int,
                  tt_move: int):
        """``(move, 着手後 player, 着手後 opponent)`` を良いと思われる順に返す。

        深い局面では全子局面を展開してから相手モビリティで並べ替える（並べ替えの
        コストより枝刈りの利益が勝る）。浅い局面では静的な並べ替えだけを行い、
        着手の適用は遅延させる — βカットで打ち切った分の ``apply_move`` を
        丸ごと節約できる。
        """
        if depth >= _DEEP_ORDER and self.level.ordering:
            out = []
            for move in _iter_bits(moves):
                np, no = apply_move(player, opponent, move)
                # 着手後に相手の選択肢が少ないほど良い手（相手のモビリティを削る）
                score = WEIGHTS[move.bit_length() - 1] - 8 * popcount(
                    legal_moves_bb(np, no)
                )
                if move == tt_move:
                    score += 1 << 20
                out.append((score, move, np, no))
            out.sort(key=_order_key, reverse=True)
            return [(move, np, no) for _, move, np, no in out]
        return self._lazy_children(player, opponent, moves, depth, tt_move)

    def _lazy_children(self, player: int, opponent: int, moves: int, depth: int,
                       tt_move: int):
        for move in self._ordered_moves(moves, depth, tt_move):
            np, no = apply_move(player, opponent, move)
            yield move, np, no

    def _ordered_moves(self, moves: int, depth: int, tt_move: int) -> list[int]:
        """着手を適用せずに、位置評価テーブルと置換表の最善手だけで並べ替える。"""
        if depth <= 1 or not self.level.ordering:
            return list(_iter_bits(moves))
        scored = [
            ((1 << 20) + WEIGHTS[m.bit_length() - 1] if m == tt_move
             else WEIGHTS[m.bit_length() - 1], m)
            for m in _iter_bits(moves)
        ]
        scored.sort(key=_order_key, reverse=True)
        return [m for _, m in scored]
