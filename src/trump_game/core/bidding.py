"""不可变叫地主状态与房间首叫座位轮换，不涉及网络或玩家账号。"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Protocol

from trump_game.core.errors import RuleError


class SeatRandom(Protocol):
    def randrange(self, stop: int) -> int: ...


def validate_seat(seat: int) -> None:
    if type(seat) is not int or seat not in (0, 1, 2):
        raise RuleError("INVALID_SEAT", "座位必须是0、1或2。")


@dataclass(frozen=True, slots=True)
class BidAction:
    seat: int
    score: int

    def __post_init__(self) -> None:
        validate_seat(self.seat)
        if type(self.score) is not int or self.score not in (0, 1, 2, 3):
            raise RuleError("INVALID_BID", "叫分必须是不叫、1分、2分或3分。")


@dataclass(frozen=True, slots=True)
class BiddingState:
    """每次合法叫分产生新对象，旧状态和拒绝动作完全没有副作用。"""

    first_seat: int
    history: tuple[BidAction, ...] = ()

    def __post_init__(self) -> None:
        validate_seat(self.first_seat)
        if type(self.history) is not tuple:
            raise RuleError("INVALID_BIDDING_STATE", "叫分记录必须是不可变序列。")
        if len(self.history) > 3:
            raise RuleError("INVALID_BIDDING_STATE", "每名玩家只有一次叫分机会。")
        highest = 0
        for index, action in enumerate(self.history):
            if not isinstance(action, BidAction):
                raise RuleError("INVALID_BIDDING_STATE", "叫分记录格式错误。")
            if highest == 3 or action.seat != (self.first_seat + index) % 3:
                raise RuleError("INVALID_BIDDING_STATE", "叫分记录顺序错误。")
            if action.score and action.score <= highest:
                raise RuleError("INVALID_BIDDING_STATE", "后续叫分必须高于当前最高分。")
            highest = max(highest, action.score)

    @property
    def completed(self) -> bool:
        return len(self.history) == 3 or self.highest_score == 3

    @property
    def highest_score(self) -> int:
        return max((action.score for action in self.history), default=0)

    @property
    def highest_bidder(self) -> int | None:
        if not self.highest_score:
            return None
        return next(action.seat for action in self.history if action.score == self.highest_score)

    @property
    def current_seat(self) -> int | None:
        return None if self.completed else (self.first_seat + len(self.history)) % 3

    @property
    def landlord_seat(self) -> int | None:
        if not self.completed:
            return None
        return self.first_seat if self.highest_bidder is None else self.highest_bidder

    @property
    def base_score(self) -> int | None:
        return max(1, self.highest_score) if self.completed else None

    @property
    def available_scores(self) -> tuple[int, ...]:
        if self.completed:
            return ()
        return (0, *range(self.highest_score + 1, 4))

    def bid(self, seat: int, score: int) -> BiddingState:
        """校验完成后追加记录；不叫为0，不接受bool冒充整数。"""
        validate_seat(seat)
        if self.completed:
            raise RuleError("BIDDING_FINISHED", "叫地主已经结束。")
        if seat != self.current_seat:
            raise RuleError("NOT_YOUR_TURN", "尚未轮到该玩家叫地主。")
        action = BidAction(seat, score)
        if score and score <= self.highest_score:
            raise RuleError("BID_NOT_HIGHER", "叫分必须高于当前最高叫分。")
        return BiddingState(self.first_seat, (*self.history, action))


@dataclass(frozen=True, slots=True)
class FirstBidRotation:
    """房间级首叫游标；只有成功发牌提交后保存返回的新游标。"""

    first_seat: int | None = None
    dealt_rounds: int = 0

    def __post_init__(self) -> None:
        if self.first_seat is not None:
            validate_seat(self.first_seat)
        if type(self.dealt_rounds) is not int or self.dealt_rounds < 0:
            raise RuleError("INVALID_ROTATION", "已发牌局数必须是非负整数。")
        if (self.first_seat is None) != (self.dealt_rounds == 0):
            raise RuleError("INVALID_ROTATION", "首叫游标与已发牌局数不一致。")

    @property
    def next_seat(self) -> int | None:
        if self.first_seat is None:
            return None
        return (self.first_seat + self.dealt_rounds) % 3

    def next_round(self, rng: SeatRandom | None = None) -> tuple[int, FirstBidRotation]:
        """获取首叫座位和推进后的游标；中止已发牌局不能撤回该推进。"""
        first = self.first_seat
        if first is None:
            first = (rng if rng is not None else secrets.SystemRandom()).randrange(3)
            validate_seat(first)
        seat = (first + self.dealt_rounds) % 3
        return seat, FirstBidRotation(first, self.dealt_rounds + 1)
