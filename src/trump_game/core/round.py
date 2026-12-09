"""权威纯规则回合：叫分、地主底牌、行动、胜负和本局结算。

动作返回新的不可变状态；网络身份、房间准备和重复request_id由后续服务层处理。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Sequence

from trump_game.core.bidding import BiddingState, validate_seat
from trump_game.core.cards import Card, Deal, ShuffleRng, create_deck, deal_cards, sort_cards
from trump_game.core.comparison import can_beat
from trump_game.core.errors import RuleError
from trump_game.core.patterns import Pattern, PatternType, recognize
from trump_game.core.rule_config import DEFAULT_RULE_CONFIG, RuleConfig
from trump_game.core.scoring import Settlement, Winner, calculate_settlement


class RoundPhase(StrEnum):
    BIDDING = "bidding"
    PLAYING = "playing"
    FINISHED = "finished"
    ABORTED = "aborted"


Hands = tuple[tuple[Card, ...], tuple[Card, ...], tuple[Card, ...]]


@dataclass(frozen=True, slots=True)
class RoundSnapshot:
    """某座位可见的不可变投影，不包含对手的非公开手牌。"""

    seat: int
    phase: RoundPhase
    first_bid_seat: int
    bidding_history: tuple[tuple[int, int], ...]
    current_seat: int | None
    landlord_seat: int | None
    base_score: int | None
    hand: tuple[Card, ...]
    hand_counts: tuple[int, int, int]
    bottom: tuple[Card, ...]
    table_pattern: Pattern | None
    last_player: int | None
    pass_count: int
    play_counts: tuple[int, int, int]
    multiplier: int
    winner_seat: int | None
    score_deltas: tuple[int, int, int] | None
    abort_reason: str | None
    rule_config_id: str


@dataclass(frozen=True, slots=True)
class GameRound:
    """仅供权威裁判持有的完整牌局，客户端应获取snapshot_for的投影。"""

    hands: Hands
    bottom: tuple[Card, Card, Card]
    bidding: BiddingState
    config: RuleConfig = DEFAULT_RULE_CONFIG
    phase: RoundPhase = RoundPhase.BIDDING
    current_seat: int | None = None
    table_pattern: Pattern | None = None
    last_player: int | None = None
    pass_count: int = 0
    played_cards: tuple[Card, ...] = ()
    played_by: Hands = ((), (), ())
    play_counts: tuple[int, int, int] = (0, 0, 0)
    bomb_count: int = 0
    rocket_count: int = 0
    winner_seat: int | None = None
    abort_reason: str | None = None

    def __post_init__(self) -> None:
        if type(self.hands) is not tuple or len(self.hands) != 3:
            raise RuleError("INVALID_DEAL", "必须恰好有三手牌。")
        if any(type(hand) is not tuple for hand in self.hands):
            raise RuleError("INVALID_DEAL", "手牌必须是不可变序列。")
        if type(self.bottom) is not tuple or len(self.bottom) != 3:
            raise RuleError("INVALID_DEAL", "必须恰好有三张底牌。")
        if type(self.played_cards) is not tuple:
            raise RuleError("INVALID_ROUND", "已出牌必须是不可变序列。")
        if (
            type(self.played_by) is not tuple
            or len(self.played_by) != 3
            or any(type(cards) is not tuple for cards in self.played_by)
        ):
            raise RuleError("INVALID_ROUND", "必须按三名玩家分别保存不可变已出牌。")
        if not isinstance(self.phase, RoundPhase) or not isinstance(self.bidding, BiddingState):
            raise RuleError("INVALID_ROUND", "牌局阶段或叫分状态错误。")
        if not isinstance(self.config, RuleConfig):
            raise RuleError("INVALID_ROUND", "规则配置类型错误。")
        if self.current_seat is not None:
            validate_seat(self.current_seat)
        if self.last_player is not None:
            validate_seat(self.last_player)
        if self.winner_seat is not None:
            validate_seat(self.winner_seat)
        if type(self.play_counts) is not tuple or len(self.play_counts) != 3:
            raise RuleError("INVALID_ROUND", "必须记录三名玩家的有效出牌手数。")
        if any(
            type(n) is not int or n < 0
            for n in (*self.play_counts, self.bomb_count, self.rocket_count)
        ):
            raise RuleError("INVALID_ROUND", "出牌次数和炸弹次数必须是非负整数。")
        if (
            self.bomb_count > 13
            or self.rocket_count > 1
            or (self.bomb_count + self.rocket_count > sum(self.play_counts))
        ):
            raise RuleError("INVALID_ROUND", "炸弹次数超过完整牌堆或有效出牌次数。")
        if type(self.pass_count) is not int or self.pass_count not in (0, 1):
            raise RuleError("INVALID_ROUND", "连续不要计数错误。")

        remaining = self.hands[0] + self.hands[1] + self.hands[2]
        # 底牌公开后仍只拥有一份：检查守恒时不能重复计入地主手里的底牌。
        cards = remaining + self.played_cards
        if not self.bidding.completed:
            cards += self.bottom
        if any(not isinstance(card, Card) for card in cards + self.bottom):
            raise RuleError("INVALID_DEAL", "牌组包含非扑克牌对象。")
        if len(cards) != 54 or set(cards) != set(create_deck()):
            raise RuleError("INVALID_DEAL", "牌组必须完整包含54张不同的标准扑克牌。")
        if len(set(self.bottom)) != 3:
            raise RuleError("INVALID_DEAL", "底牌不能重复。")
        all_played = self.played_by[0] + self.played_by[1] + self.played_by[2]
        if len(all_played) != len(self.played_cards) or set(all_played) != set(self.played_cards):
            raise RuleError("INVALID_ROUND", "已出牌与每名玩家的出牌记录不一致。")
        if any(
            count > len(cards) or (bool(count) != bool(cards))
            for count, cards in zip(self.play_counts, self.played_by, strict=True)
        ):
            raise RuleError("INVALID_ROUND", "有效出牌手数与已出牌不一致。")
        if self.bidding.completed:
            assert self.landlord_seat is not None
            for seat in range(3):
                expected = 20 if seat == self.landlord_seat else 17
                if len(self.hands[seat]) + len(self.played_by[seat]) != expected:
                    raise RuleError("INVALID_ROUND", "地主或农民的初始牌张数不正确。")
            if not set(self.bottom).issubset(
                self.hands[self.landlord_seat] + self.played_by[self.landlord_seat]
            ):
                raise RuleError("INVALID_ROUND", "底牌必须分配给地主。")
        elif (
            tuple(map(len, self.hands)) != (17, 17, 17)
            or self.played_cards
            or any(self.play_counts)
            or self.table_pattern is not None
            or self.last_player is not None
            or self.pass_count
            or self.bomb_count
            or self.rocket_count
        ):
            raise RuleError("INVALID_ROUND", "叫分未完成时不能有出牌记录。")

        if self.table_pattern is not None:
            if not isinstance(self.table_pattern, Pattern) or self.last_player is None:
                raise RuleError("INVALID_ROUND", "桌面牌必须有最后出牌者。")
            if not set(self.table_pattern.cards).issubset(self.played_by[self.last_player]):
                raise RuleError("INVALID_ROUND", "桌面牌必须由最后出牌者实际打出。")
            if self.table_pattern not in recognize(self.table_pattern.cards, self.config):
                raise RuleError("INVALID_ROUND", "桌面牌型必须与实际出牌组成相符。")
        elif self.pass_count:
            raise RuleError("INVALID_ROUND", "自由领出时不能保留不要计数。")
        if self.last_player is not None and self.play_counts[self.last_player] == 0:
            raise RuleError("INVALID_ROUND", "最后出牌者必须至少成功出过一手牌。")
        if self.last_player is None and any(self.play_counts):
            raise RuleError("INVALID_ROUND", "已有出牌记录时必须存在最后出牌者。")

        if self.phase is RoundPhase.BIDDING:
            if self.bidding.completed or tuple(map(len, self.hands)) != (17, 17, 17):
                raise RuleError("INVALID_ROUND", "叫分阶段必须是三手17张牌。")
            if self.current_seat != self.bidding.current_seat:
                raise RuleError("INVALID_ROUND", "叫分行动座位与叫分记录不一致。")
            if self.winner_seat is not None:
                raise RuleError("INVALID_ROUND", "叫地主阶段不能有获胜者。")
        elif self.phase in (RoundPhase.PLAYING, RoundPhase.FINISHED):
            if not self.bidding.completed:
                raise RuleError("INVALID_ROUND", "地主确定后才能进入出牌阶段。")
            if self.phase is RoundPhase.PLAYING and (
                self.current_seat is None
                or any(not hand for hand in self.hands)
                or self.winner_seat is not None
            ):
                raise RuleError("INVALID_ROUND", "活动局必须有行动者且不能有空手牌。")
            if self.phase is RoundPhase.PLAYING:
                if self.table_pattern is None:
                    expected_turn = (
                        self.landlord_seat if self.last_player is None else self.last_player
                    )
                else:
                    assert self.last_player is not None
                    expected_turn = (self.last_player + 1 + self.pass_count) % 3
                if self.current_seat != expected_turn:
                    raise RuleError("INVALID_ROUND", "出牌回合与最后出牌/不要记录不一致。")
            if self.phase is RoundPhase.FINISHED and (
                self.winner_seat is None
                or self.hands[self.winner_seat]
                or self.current_seat is not None
                or self.last_player != self.winner_seat
                or self.table_pattern is None
                or self.pass_count
            ):
                raise RuleError("INVALID_ROUND", "已结束牌局必须有出完牌的获胜者。")
        if self.phase is RoundPhase.ABORTED and (
            self.current_seat is not None
            or self.winner_seat is not None
            or not isinstance(self.abort_reason, str)
            or not self.abort_reason.strip()
        ):
            raise RuleError("INVALID_ROUND", "异常中止必须记录原因且不能有胜方。")
        if self.phase is not RoundPhase.ABORTED and self.abort_reason is not None:
            raise RuleError("INVALID_ROUND", "正常牌局不能包含中止原因。")

    @classmethod
    def start(
        cls,
        deal: Deal,
        first_bid_seat: int,
        config: RuleConfig = DEFAULT_RULE_CONFIG,
    ) -> GameRound:
        """从真实54张发牌结果创建叫分局，不接收昵称或任何客户端结果。"""
        validate_seat(first_bid_seat)
        if not isinstance(deal, Deal):
            raise RuleError("INVALID_DEAL", "必须提供标准发牌结果。")
        return cls(
            hands=deal.hands,
            bottom=deal.bottom,
            bidding=BiddingState(first_bid_seat),
            config=config,
            current_seat=first_bid_seat,
        )

    @classmethod
    def new(
        cls,
        first_bid_seat: int,
        rng: ShuffleRng | None = None,
        config: RuleConfig = DEFAULT_RULE_CONFIG,
    ) -> GameRound:
        """每局重新洗完整54张牌；确定性随机源只用于独立测试。"""
        validate_seat(first_bid_seat)
        return cls.start(deal_cards(rng, first_seat=first_bid_seat), first_bid_seat, config)

    @property
    def landlord_seat(self) -> int | None:
        return self.bidding.landlord_seat

    @property
    def base_score(self) -> int | None:
        return self.bidding.base_score

    @property
    def winner(self) -> Winner | None:
        if self.phase is not RoundPhase.FINISHED:
            return None
        return Winner.LANDLORD if self.winner_seat == self.landlord_seat else Winner.FARMERS

    @property
    def settlement(self) -> Settlement | None:
        if self.phase is not RoundPhase.FINISHED:
            return None
        assert self.landlord_seat is not None and self.base_score is not None
        assert self.winner is not None
        farmers = tuple(seat for seat in range(3) if seat != self.landlord_seat)
        return calculate_settlement(
            self.base_score,
            self.bomb_count,
            self.rocket_count,
            self.winner,
            self.play_counts[self.landlord_seat],
            (self.play_counts[farmers[0]], self.play_counts[farmers[1]]),
        )

    @property
    def score_deltas(self) -> tuple[int, int, int] | None:
        """将结算模块的地主/农民顺序明确映射为固定座位0、1、2。"""
        settlement = self.settlement
        if settlement is None:
            return None
        assert self.landlord_seat is not None
        result = [0, 0, 0]
        result[self.landlord_seat] = settlement.landlord_delta
        farmers = [seat for seat in range(3) if seat != self.landlord_seat]
        result[farmers[0]], result[farmers[1]] = settlement.farmer_deltas
        return result[0], result[1], result[2]

    @property
    def multiplier(self) -> int:
        result = self.settlement
        return (
            result.multiplier if result is not None else 2 ** (self.bomb_count + self.rocket_count)
        )

    @property
    def public_bottom(self) -> tuple[Card, ...]:
        return self.bottom if self.bidding.completed else ()

    def snapshot_for(self, seat: int) -> RoundSnapshot:
        validate_seat(seat)
        return RoundSnapshot(
            seat=seat,
            phase=self.phase,
            first_bid_seat=self.bidding.first_seat,
            bidding_history=tuple((bid.seat, bid.score) for bid in self.bidding.history),
            current_seat=self.current_seat,
            landlord_seat=self.landlord_seat,
            base_score=self.base_score,
            hand=sort_cards(self.hands[seat]),
            hand_counts=tuple(map(len, self.hands)),
            bottom=self.public_bottom,
            table_pattern=self.table_pattern,
            last_player=self.last_player,
            pass_count=self.pass_count,
            play_counts=self.play_counts,
            multiplier=self.multiplier,
            winner_seat=self.winner_seat,
            score_deltas=self.score_deltas,
            abort_reason=self.abort_reason,
            rule_config_id=self.config.rule_config_id,
        )

    def bid(self, seat: int, score: int) -> GameRound:
        if self.phase is not RoundPhase.BIDDING:
            raise RuleError("WRONG_PHASE", "当前不在叫地主阶段。")
        bidding = self.bidding.bid(seat, score)
        if not bidding.completed:
            return replace(self, bidding=bidding, current_seat=bidding.current_seat)
        assert bidding.landlord_seat is not None
        hands = list(self.hands)
        hands[bidding.landlord_seat] = sort_cards(hands[bidding.landlord_seat] + self.bottom)
        return replace(
            self,
            bidding=bidding,
            hands=(hands[0], hands[1], hands[2]),
            phase=RoundPhase.PLAYING,
            current_seat=bidding.landlord_seat,
        )

    def _validate_turn(self, seat: int) -> None:
        validate_seat(seat)
        if self.phase is not RoundPhase.PLAYING:
            raise RuleError("WRONG_PHASE", "当前不在出牌阶段。")
        if seat != self.current_seat:
            raise RuleError("NOT_YOUR_TURN", "尚未轮到该玩家操作。")

    def play(self, seat: int, cards: Sequence[Card]) -> GameRound:
        """只接受自己拥有的实体牌；验证所有候选后一次性更新状态。"""
        self._validate_turn(seat)
        try:
            selected = tuple(cards)
        except TypeError as exc:
            raise RuleError("INVALID_CARDS", "请选择有效的扑克牌。") from exc
        if not selected:
            raise RuleError("EMPTY_PLAY", "出牌不能为空，请选择牌或点击不要。")
        if any(not isinstance(card, Card) for card in selected):
            raise RuleError("INVALID_CARDS", "出牌必须使用有效扑克牌。")
        if len({card.card_id for card in selected}) != len(selected):
            raise RuleError("DUPLICATE_CARD", "同一张牌不能重复提交。")
        if not set(selected).issubset(self.hands[seat]):
            raise RuleError("CARD_NOT_OWNED", "不能打出不属于自己的牌。")
        candidates = recognize(selected, self.config)
        if not candidates:
            raise RuleError("INVALID_PATTERN", "所选牌不构成合法的斗地主牌型。")
        # 候选已经稳定排序；跟牌逐一匹配，不贪心只取自由首出的类型。
        pattern = next((item for item in candidates if can_beat(item, self.table_pattern)), None)
        if pattern is None:
            raise RuleError("CANNOT_BEAT", "所选牌不能压过当前桌面牌。")

        selected_set = set(selected)
        hands = list(self.hands)
        hands[seat] = tuple(card for card in hands[seat] if card not in selected_set)
        counts = list(self.play_counts)
        counts[seat] += 1
        played_by = list(self.played_by)
        played_by[seat] += selected
        finished = not hands[seat]
        return replace(
            self,
            hands=(hands[0], hands[1], hands[2]),
            phase=RoundPhase.FINISHED if finished else RoundPhase.PLAYING,
            current_seat=None if finished else (seat + 1) % 3,
            table_pattern=pattern,
            last_player=seat,
            pass_count=0,
            played_cards=(*self.played_cards, *selected),
            played_by=(played_by[0], played_by[1], played_by[2]),
            play_counts=(counts[0], counts[1], counts[2]),
            bomb_count=self.bomb_count + int(pattern.type is PatternType.BOMB),
            rocket_count=self.rocket_count + int(pattern.type is PatternType.ROCKET),
            winner_seat=seat if finished else None,
        )

    def play_ids(self, seat: int, card_ids: Sequence[str]) -> GameRound:
        """供未来协议层调用：ID只从当前手牌解析，不能伪造牌面内容。"""
        self._validate_turn(seat)
        if isinstance(card_ids, (str, bytes)):
            raise RuleError("INVALID_CARDS", "牌ID必须是序列，不能是单个字符串。")
        try:
            ids = tuple(card_ids)
        except TypeError as exc:
            raise RuleError("INVALID_CARDS", "牌ID必须是有效序列。") from exc
        if any(type(card_id) is not str for card_id in ids):
            raise RuleError("INVALID_CARDS", "每张牌必须使用字符串ID。")
        if len(set(ids)) != len(ids):
            raise RuleError("DUPLICATE_CARD", "同一张牌不能重复提交。")
        owned = {card.card_id: card for card in self.hands[seat]}
        if any(card_id not in owned for card_id in ids):
            raise RuleError("CARD_NOT_OWNED", "不能打出不属于自己的牌。")
        return self.play(seat, tuple(owned[card_id] for card_id in ids))

    def pass_turn(self, seat: int) -> GameRound:
        self._validate_turn(seat)
        if self.table_pattern is None or self.last_player is None:
            raise RuleError("CANNOT_PASS", "自由出牌时必须出牌，不能不要。")
        if self.pass_count == 1:
            return replace(
                self,
                current_seat=self.last_player,
                table_pattern=None,
                pass_count=0,
            )
        return replace(self, current_seat=(seat + 1) % 3, pass_count=1)

    def abort(self, reason: str) -> GameRound:
        """中止没有结算对象，不当作不要或投降；正常结束不能回滚。"""
        if self.phase not in (RoundPhase.BIDDING, RoundPhase.PLAYING):
            raise RuleError("ROUND_NOT_ACTIVE", "该局已经结束或中止。")
        if not isinstance(reason, str) or not reason.strip():
            raise RuleError("INVALID_ABORT_REASON", "必须提供中止原因。")
        return replace(
            self,
            phase=RoundPhase.ABORTED,
            current_seat=None,
            abort_reason=reason.strip(),
        )
