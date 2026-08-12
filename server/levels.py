"""Player A の強さ5段階（仕様 3.2）。

探索の深さ・評価関数・揺らぎ・終盤完全読みの閾値・思考時間の上限を
レベルごとに束ねる。すべてのレベルが反復深化で動くので ``depth`` と
``exact_empties`` は「目標」であり、``time_limit`` に達した時点で
最後に読み切った深さの手を採用する。したがって閾値を強気に設定しても
思考時間が発散することはない。

純Pythonの実効速度は約10万局面/秒（`scripts/bench.py` で計測）。
実測した完全読みのコストは以下の通りで、仕様が挙げる「残り20マスの完全読み」は
1手あたり10分規模になるため、時間上限側で頭打ちになる（README 参照）:

    残り12マス:   0.6 秒 /    7.5万局面
    残り14マス:   4.4 秒 /    51万局面
    残り16マス:  33   秒 /   390万局面
    残り18マス: 148   秒 /  1760万局面
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import evaluation


@dataclass(frozen=True)
class Level:
    key: str
    name: str
    depth: int                       # 反復深化の上限深さ
    evaluate: Callable[[int, int, int], int]
    noise: float = 0.0               # この確率でランダムな合法手を選ぶ
    exact_empties: int = 0           # 残り空きマスがこれ以下なら終局まで読み切る
    time_limit: float | None = None  # 1手あたりの思考時間上限（秒）
    ordering: bool = True            # ムーブオーダリングを行うか


LEVELS: tuple[Level, ...] = (
    Level(
        key="beginner",
        name="初心者",
        depth=1,
        evaluate=evaluation.disc_diff,
        noise=0.30,
        ordering=False,
    ),
    Level(
        key="intermediate",
        name="中級者",
        depth=4,
        evaluate=evaluation.disc_mobility,
        exact_empties=8,
        time_limit=3.0,
    ),
    Level(
        key="advanced",
        name="上級者",
        depth=7,
        evaluate=evaluation.positional,
        exact_empties=12,
        time_limit=4.0,
    ),
    Level(
        key="champion",
        name="世界チャンピオン",
        depth=11,
        evaluate=evaluation.advanced,
        exact_empties=16,
        time_limit=6.0,
    ),
    Level(
        key="strongest",
        name="最強",
        depth=18,
        evaluate=evaluation.advanced,
        exact_empties=20,  # 仕様通りに狙うが、実際には time_limit 側で頭打ちになる
        time_limit=20.0,
    ),
)

LEVEL_BY_KEY = {lv.key: lv for lv in LEVELS}
DEFAULT_LEVEL = "intermediate"


def get_level(key: str) -> Level:
    try:
        return LEVEL_BY_KEY[key]
    except KeyError:
        raise ValueError(f"unknown level: {key!r}") from None


def level_from_index(index: int) -> Level:
    """スライダーの 1..5 をレベルに変換する。"""
    if not 1 <= index <= len(LEVELS):
        raise ValueError(f"level index out of range: {index}")
    return LEVELS[index - 1]


def describe() -> list[dict]:
    """UI 向けのレベル一覧。"""
    return [{"key": lv.key, "name": lv.name} for lv in LEVELS]
