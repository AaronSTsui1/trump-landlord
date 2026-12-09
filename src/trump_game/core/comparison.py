"""牌型比较和跟牌压制规则。"""

from __future__ import annotations

from .patterns import Pattern, PatternType


def compare_patterns(left: Pattern, right: Pattern) -> int:
    """方向性压制比较：1可压制，0同型同值，-1较小或结构不可比。

    不同普通牌型不能互压，两方向都返回-1，因此本函数不是可用于排序的全序比较器。
    对已识别候选的合法跟牌应调用can_beat。
    """
    if left.type == PatternType.ROCKET:
        return 0 if right.type == PatternType.ROCKET else 1
    if right.type == PatternType.ROCKET:
        return -1
    if left.type == PatternType.BOMB and right.type != PatternType.BOMB:
        return 1
    if right.type == PatternType.BOMB and left.type != PatternType.BOMB:
        return -1
    if (
        left.type != right.type
        or left.length != right.length
        or left.sequence_length != right.sequence_length
    ):
        return -1
    return (left.main_rank > right.main_rank) - (left.main_rank < right.main_rank)


def can_beat(candidate: Pattern, previous: Pattern | None) -> bool:
    """判断 candidate 是否能跟在 previous 后出；自由领出时只需是合法牌型。"""
    return previous is None or compare_patterns(candidate, previous) > 0


def beats_any(candidates: tuple[Pattern, ...], previous: Pattern | None) -> Pattern | None:
    """从候选中选择稳定的可压制结构，避免歧义飞机受字典顺序影响。"""
    legal = [candidate for candidate in candidates if can_beat(candidate, previous)]
    if not legal:
        return None
    return legal[0]
