"""斗地主单局倍数与积分结算。

本模块只处理已经由回合状态机确认的结果：它不读写数据库，不识别牌型，
也不决定谁先出完。异常中止的牌局返回 ``None``，调用者不得将其写入积分库。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Sequence


class Winner(StrEnum):
    """本局获胜阵营。"""

    LANDLORD = "landlord"
    FARMERS = "farmers"


@dataclass(frozen=True, slots=True)
class Settlement:
    """一次正常结束的本局结算结果。

    ``deltas`` 使用角色顺序 ``(地主, 农民1, 农民2)``；调用者须按实际地主
    座位映射到服务器固定座位。它是本局增量，不是数据库中的累计分。
    """

    winner: Winner
    base_score: int
    bombs: int
    rockets: int
    landlord_plays: int
    farmer_plays: tuple[int, int]
    spring: bool
    anti_spring: bool
    multiplier: int
    unit_score: int
    deltas: tuple[int, int, int]

    @property
    def landlord_delta(self) -> int:
        """地主本局积分增量。"""
        return self.deltas[0]

    @property
    def farmer_deltas(self) -> tuple[int, int]:
        """两名农民本局积分增量。"""
        return self.deltas[1:]

    @property
    def zero_sum(self) -> bool:
        """验证本局结算是否严格零和。"""
        return sum(self.deltas) == 0


def _non_negative_int(value: object, name: str) -> int:
    """检查计数参数，拒绝 bool 以免 ``True`` 被误当作1。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name}必须是非负整数")
    if value < 0:
        raise ValueError(f"{name}不能为负数")
    return value


def _winner(value: Winner | str) -> Winner:
    """把协议层字符串规范为受限的获胜阵营枚举。"""
    if isinstance(value, Winner):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        # farmers 是协议中的正式值；farmer 是便于内部调用的同义输入。
        if normalized == "landlord":
            return Winner.LANDLORD
        if normalized in {"farmer", "farmers"}:
            return Winner.FARMERS
    raise ValueError("winner必须是'landlord'或'farmers'")


def _farmer_counts(value: Sequence[int]) -> tuple[int, int]:
    """检查两名农民的有效出牌手数。"""
    if isinstance(value, (str, bytes)):
        raise TypeError("farmer_plays必须是包含两名农民手数的序列")
    try:
        counts = tuple(value)
    except TypeError as exc:
        raise TypeError("farmer_plays必须是包含两名农民手数的序列") from exc
    if len(counts) != 2:
        raise ValueError("farmer_plays必须恰好包含两名农民的手数")
    return (
        _non_negative_int(counts[0], "farmer_plays[0]"),
        _non_negative_int(counts[1], "farmer_plays[1]"),
    )


def calculate_multiplier(
    bombs: int,
    rockets: int,
    *,
    spring: bool = False,
    anti_spring: bool = False,
) -> int:
    """按炸弹、王炸和胜负附加事件计算最终倍数。

    每个炸弹或王炸分别使倍数乘2；春天与反春天最多由结算函数中的胜负
    条件之一触发。此低层函数仍拒绝同时传入两个事件，避免形成非法结果。
    """
    bomb_count = _non_negative_int(bombs, "bombs")
    rocket_count = _non_negative_int(rockets, "rockets")
    if not isinstance(spring, bool) or not isinstance(anti_spring, bool):
        raise TypeError("spring和anti_spring必须是布尔值")
    if spring and anti_spring:
        raise ValueError("春天与反春天不能同时成立")
    return 2 ** (bomb_count + rocket_count + int(spring) + int(anti_spring))


def calculate_settlement(
    base_score: int,
    bombs: int,
    rockets: int,
    winner: Winner | str,
    landlord_plays: int,
    farmer_plays: Sequence[int],
    *,
    aborted: bool = False,
) -> Settlement | None:
    """计算正常结束牌局的倍数和三方积分增量。

    参数：
        base_score: 叫地主底分，只允许1、2、3。
        bombs: 已被服务器接受的炸弹出牌次数。
        rockets: 已被服务器接受的王炸出牌次数。
        winner: ``Winner.LANDLORD``/``"landlord"`` 或农民阵营。
        landlord_plays: 地主已接受的非空出牌手数。
        farmer_plays: 两名农民各自已接受的非空出牌手数。
        aborted: 断线或服务错误中止时设为True；函数返回None且不结算。

    春天条件是地主获胜且两名农民都没有有效出牌；反春天条件是农民获胜
    且地主恰好只出过一手。不要、拒绝、重复请求不应由调用者计入这些手数。
    """
    if not isinstance(aborted, bool):
        raise TypeError("aborted必须是布尔值")
    # 异常局没有结算对象；允许调用者在中止路径不再拼装完整牌局统计。
    if aborted:
        return None

    if isinstance(base_score, bool) or not isinstance(base_score, int):
        raise TypeError("base_score必须是整数1、2或3")
    if base_score not in (1, 2, 3):
        raise ValueError("base_score必须是1、2或3")
    bomb_count = _non_negative_int(bombs, "bombs")
    rocket_count = _non_negative_int(rockets, "rockets")
    landlord_count = _non_negative_int(landlord_plays, "landlord_plays")
    farmer_counts = _farmer_counts(farmer_plays)
    winner_value = _winner(winner)

    spring = winner_value is Winner.LANDLORD and farmer_counts == (0, 0)
    anti_spring = winner_value is Winner.FARMERS and landlord_count == 1
    multiplier = calculate_multiplier(
        bomb_count,
        rocket_count,
        spring=spring,
        anti_spring=anti_spring,
    )
    unit_score = base_score * multiplier
    if winner_value is Winner.LANDLORD:
        deltas = (2 * unit_score, -unit_score, -unit_score)
    else:
        deltas = (-2 * unit_score, unit_score, unit_score)

    result = Settlement(
        winner=winner_value,
        base_score=base_score,
        bombs=bomb_count,
        rockets=rocket_count,
        landlord_plays=landlord_count,
        farmer_plays=farmer_counts,
        spring=spring,
        anti_spring=anti_spring,
        multiplier=multiplier,
        unit_score=unit_score,
        deltas=deltas,
    )
    # 这是内部不变量，若未来修改公式可在单元测试之外尽早失败。
    if not result.zero_sum:
        raise AssertionError("积分结算必须严格零和")
    return result


__all__ = [
    "Settlement",
    "Winner",
    "calculate_multiplier",
    "calculate_settlement",
]
