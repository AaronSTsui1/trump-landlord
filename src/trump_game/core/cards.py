"""54张实体扑克牌、洗牌与斗地主发牌。"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Protocol, Sequence

RANK_NAMES: dict[int, str] = {
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "10",
    11: "J",
    12: "Q",
    13: "K",
    14: "A",
    15: "2",
    16: "小王",
    17: "大王",
}
RANKS = tuple(range(3, 18))
SEQUENCE_RANKS = tuple(range(3, 15))
SUITS = ("S", "H", "C", "D")
SUIT_NAMES = {"S": "黑桃", "H": "红桃", "C": "梅花", "D": "方块"}


class ShuffleRng(Protocol):
    """兼容 random.Random 和测试用的伪随机对象。"""

    def shuffle(self, x: list[object]) -> None: ...


@dataclass(frozen=True, slots=True, order=True)
class Card:
    """一张不可变实体牌；card_id 在整副牌中唯一。"""

    rank: int
    suit: str
    card_id: str = ""

    def __post_init__(self) -> None:
        if type(self.rank) is not int or self.rank not in RANKS:
            raise ValueError(f"非法牌点: {self.rank}")
        if not isinstance(self.suit, str) or not isinstance(self.card_id, str):
            raise ValueError("花色与牌ID必须是字符串")
        if self.rank <= 15 and self.suit not in SUITS:
            raise ValueError(f"普通牌花色非法: {self.suit}")
        if self.rank >= 16 and self.suit != "J":
            raise ValueError("王牌花色必须为J")
        canonical_id = (
            f"{self.suit}{self.rank}" if self.rank <= 15 else {16: "SJ", 17: "BJ"}[self.rank]
        )
        if self.card_id and self.card_id != canonical_id:
            raise ValueError("牌ID与点数/花色不匹配")
        object.__setattr__(self, "card_id", canonical_id)

    @property
    def name(self) -> str:
        """显示用牌名，不作为裁判身份。"""
        if self.rank >= 16:
            return RANK_NAMES[self.rank]
        return f"{SUIT_NAMES[self.suit]}{RANK_NAMES[self.rank]}"

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class Deal:
    """一次发牌结果：三手牌和三张底牌。"""

    hands: tuple[tuple[Card, ...], tuple[Card, ...], tuple[Card, ...]]
    bottom: tuple[Card, Card, Card]

    def __post_init__(self) -> None:
        if not isinstance(self.hands, tuple) or len(self.hands) != 3:
            raise ValueError("发牌结果必须有三个座位")
        if any(not isinstance(hand, tuple) or len(hand) != 17 for hand in self.hands):
            raise ValueError("每个座位必须收到17张牌")
        if not isinstance(self.bottom, tuple) or len(self.bottom) != 3:
            raise ValueError("底牌必须恰好三张")
        cards = self.all_cards()
        if any(not isinstance(card, Card) for card in cards) or set(cards) != set(create_deck()):
            raise ValueError("发牌必须完整包含54张不重复的实体牌")

    def all_cards(self) -> tuple[Card, ...]:
        return self.hands[0] + self.hands[1] + self.hands[2] + self.bottom


def create_deck() -> tuple[Card, ...]:
    """创建标准54张牌，顺序稳定，生产洗牌由调用方显式完成。"""
    cards = [
        Card(rank=rank, suit=suit, card_id=f"{suit}{rank}")
        for suit in SUITS
        for rank in range(3, 16)
    ]
    cards.extend((Card(16, "J", "SJ"), Card(17, "J", "BJ")))
    return tuple(cards)


def shuffle_deck(rng: ShuffleRng | None = None) -> tuple[Card, ...]:
    """使用注入随机源洗牌；未传入时使用系统安全随机源。"""
    cards = list(create_deck())
    (random.SystemRandom() if rng is None else rng).shuffle(cards)
    return tuple(cards)


def deal_cards(
    rng: ShuffleRng | None = None,
    *,
    first_seat: int = 0,
) -> Deal:
    """按顺时针轮流发牌，每人17张，剩余3张为底牌。"""
    if type(first_seat) is not int or first_seat not in (0, 1, 2):
        raise ValueError("首发座位必须是0、1或2")
    deck = shuffle_deck(rng)
    hands: list[list[Card]] = [[], [], []]
    # 斗地主发牌的起点不影响牌型；使用首叫座位作为顺时针发牌起点，便于复盘。
    for index, card in enumerate(deck[:51]):
        hands[(first_seat + index) % 3].append(card)
    return Deal(
        hands=(tuple(hands[0]), tuple(hands[1]), tuple(hands[2])),
        bottom=(deck[51], deck[52], deck[53]),
    )


def sort_cards(cards: Sequence[Card]) -> tuple[Card, ...]:
    """按点数、花色、实体ID稳定排序，便于快照和测试。"""
    return tuple(sorted(cards, key=lambda card: (card.rank, card.suit, card.card_id)))
