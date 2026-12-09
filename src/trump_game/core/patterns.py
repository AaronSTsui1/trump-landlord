"""斗地主牌型候选识别；不依赖网络、GUI或数据库。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Iterable, Sequence

from .cards import SEQUENCE_RANKS, Card, sort_cards
from .rule_config import DEFAULT_RULE_CONFIG, RuleConfig


class PatternType(StrEnum):
    SINGLE = "single"
    PAIR = "pair"
    TRIPLE = "triple"
    TRIPLE_SINGLE = "triple_single"
    TRIPLE_PAIR = "triple_pair"
    STRAIGHT = "straight"
    PAIR_STRAIGHT = "pair_straight"
    AIRPLANE = "airplane"
    AIRPLANE_SINGLE = "airplane_single"
    AIRPLANE_PAIR = "airplane_pair"
    FOUR_TWO_SINGLE = "four_two_single"
    FOUR_TWO_PAIR = "four_two_pair"
    BOMB = "bomb"
    ROCKET = "rocket"


@dataclass(frozen=True, slots=True)
class Pattern:
    """一次提交的完整牌型候选。"""

    type: PatternType
    cards: tuple[Card, ...]
    main_rank: int
    length: int
    sequence_length: int = 1
    body_ranks: tuple[int, ...] = ()
    wing_ranks: tuple[int, ...] = ()

    @property
    def kind(self) -> PatternType:
        """兼容业务层常用命名。"""
        return self.type

    @property
    def is_bomb(self) -> bool:
        return self.type in (PatternType.BOMB, PatternType.ROCKET)


def _valid_cards(cards: Sequence[Card]) -> bool:
    return (
        1 <= len(cards) <= 20
        and all(isinstance(card, Card) for card in cards)
        and len({card.card_id for card in cards}) == len(cards)
    )


def _counts(cards: Sequence[Card]) -> Counter[int]:
    return Counter(card.rank for card in cards)


def _windows(ranks: Iterable[int], size: int) -> Iterable[tuple[int, ...]]:
    rank_set = set(ranks)
    for start in range(len(SEQUENCE_RANKS) - size + 1):
        window = SEQUENCE_RANKS[start : start + size]
        if set(window).issubset(rank_set):
            yield window


def _pattern(
    pattern_type: PatternType,
    cards: Sequence[Card],
    main_rank: int,
    *,
    sequence_length: int = 1,
    body_ranks: Iterable[int] = (),
    wing_ranks: Iterable[int] = (),
) -> Pattern:
    return Pattern(
        type=pattern_type,
        cards=sort_cards(cards),
        main_rank=main_rank,
        length=len(cards),
        sequence_length=sequence_length,
        body_ranks=tuple(body_ranks),
        wing_ranks=tuple(wing_ranks),
    )


def _add_simple_patterns(cards: Sequence[Card], counts: Counter[int], out: list[Pattern]) -> None:
    n = len(cards)
    ranks = tuple(counts)
    if n == 1:
        out.append(_pattern(PatternType.SINGLE, cards, cards[0].rank, body_ranks=ranks))
    if n == 2 and len(ranks) == 1:
        out.append(_pattern(PatternType.PAIR, cards, ranks[0], body_ranks=ranks))
    if n == 2 and set(ranks) == {16, 17}:
        out.append(_pattern(PatternType.ROCKET, cards, 17, body_ranks=(16, 17)))
    if n == 3 and len(ranks) == 1:
        out.append(_pattern(PatternType.TRIPLE, cards, ranks[0], body_ranks=ranks))
    if n == 4:
        triples = [rank for rank, count in counts.items() if count == 3]
        if len(triples) == 1 and len(counts) == 2:
            out.append(
                _pattern(
                    PatternType.TRIPLE_SINGLE,
                    cards,
                    triples[0],
                    body_ranks=triples,
                    wing_ranks=tuple(rank for rank in ranks if rank != triples[0]),
                )
            )
        if len(ranks) == 1 and counts[ranks[0]] == 4:
            out.append(_pattern(PatternType.BOMB, cards, ranks[0], body_ranks=ranks))
    if n == 5:
        triples = [rank for rank, count in counts.items() if count == 3]
        pairs = [rank for rank, count in counts.items() if count == 2]
        if len(triples) == len(pairs) == 1:
            out.append(
                _pattern(
                    PatternType.TRIPLE_PAIR,
                    cards,
                    triples[0],
                    body_ranks=triples,
                    wing_ranks=pairs,
                )
            )


def _add_sequences(cards: Sequence[Card], counts: Counter[int], out: list[Pattern]) -> None:
    n = len(cards)
    ranks = set(counts)
    if n >= 5 and len(ranks) == n and ranks.issubset(SEQUENCE_RANKS):
        sorted_ranks = sorted(ranks)
        if sorted_ranks == list(range(sorted_ranks[0], sorted_ranks[-1] + 1)):
            out.append(
                _pattern(
                    PatternType.STRAIGHT,
                    cards,
                    sorted_ranks[-1],
                    sequence_length=n,
                    body_ranks=sorted_ranks,
                )
            )
    if n >= 6 and n % 2 == 0 and len(ranks) == n // 2 and ranks.issubset(SEQUENCE_RANKS):
        sorted_ranks = sorted(ranks)
        if sorted_ranks == list(range(sorted_ranks[0], sorted_ranks[-1] + 1)) and all(
            counts[rank] == 2 for rank in sorted_ranks
        ):
            out.append(
                _pattern(
                    PatternType.PAIR_STRAIGHT,
                    cards,
                    sorted_ranks[-1],
                    sequence_length=len(sorted_ranks),
                    body_ranks=sorted_ranks,
                )
            )


def _add_airplanes(
    cards: Sequence[Card], counts: Counter[int], config: RuleConfig, out: list[Pattern]
) -> None:
    n = len(cards)
    for k in range(2, len(SEQUENCE_RANKS) + 1):
        if n not in (3 * k, 4 * k, 5 * k):
            continue
        for body in _windows(counts, k):
            if any(counts[rank] != 3 for rank in body):
                continue
            body_set = set(body)
            remaining = [card for card in cards if card.rank not in body_set]
            if n == 3 * k and not remaining:
                out.append(
                    _pattern(
                        PatternType.AIRPLANE, cards, body[-1], sequence_length=k, body_ranks=body
                    )
                )
            elif n == 4 * k and len(remaining) == k:
                if (
                    not config.airplane_single_wings_allow_repeated_ranks
                    and len({c.rank for c in remaining}) != k
                ):
                    continue
                if not config.airplane_single_wings_allow_both_jokers and {16, 17}.issubset(
                    {c.rank for c in remaining}
                ):
                    continue
                out.append(
                    _pattern(
                        PatternType.AIRPLANE_SINGLE,
                        cards,
                        body[-1],
                        sequence_length=k,
                        body_ranks=body,
                        wing_ranks=sorted(c.rank for c in remaining),
                    )
                )
            elif n == 5 * k and len(remaining) == 2 * k:
                remain_counts = Counter(c.rank for c in remaining)
                if any(count % 2 for count in remain_counts.values()):
                    continue
                if config.airplane_pair_wings_require_distinct_ranks and (
                    len(remain_counts) != k or any(count != 2 for count in remain_counts.values())
                ):
                    continue
                out.append(
                    _pattern(
                        PatternType.AIRPLANE_PAIR,
                        cards,
                        body[-1],
                        sequence_length=k,
                        body_ranks=body,
                        wing_ranks=sorted(
                            rank for rank, count in remain_counts.items() for _ in range(count // 2)
                        ),
                    )
                )


def _add_four_with_two(
    cards: Sequence[Card], counts: Counter[int], config: RuleConfig, out: list[Pattern]
) -> None:
    if len(cards) not in (6, 8):
        return
    bodies = [rank for rank, count in counts.items() if count == 4]
    for body in bodies:
        remaining = [card for card in cards if card.rank != body]
        if len(cards) == 6 and len(remaining) == 2:
            if not config.four_two_single_allow_both_jokers and {c.rank for c in remaining} == {
                16,
                17,
            }:
                continue
            if not config.four_two_single_allow_pair and remaining[0].rank == remaining[1].rank:
                continue
            out.append(
                _pattern(
                    PatternType.FOUR_TWO_SINGLE,
                    cards,
                    body,
                    body_ranks=(body,),
                    wing_ranks=sorted(c.rank for c in remaining),
                )
            )
        elif len(cards) == 8 and len(remaining) == 4:
            remain_counts = Counter(c.rank for c in remaining)
            if any(count % 2 for count in remain_counts.values()):
                continue
            if config.four_two_pair_require_distinct_ranks and sorted(remain_counts.values()) != [
                2,
                2,
            ]:
                continue
            out.append(
                _pattern(
                    PatternType.FOUR_TWO_PAIR,
                    cards,
                    body,
                    body_ranks=(body,),
                    wing_ranks=sorted(
                        rank for rank, count in remain_counts.items() for _ in range(count // 2)
                    ),
                )
            )


_TYPE_PRIORITY = {
    PatternType.ROCKET: 0,
    PatternType.BOMB: 1,
    PatternType.AIRPLANE: 2,
    PatternType.AIRPLANE_PAIR: 3,
    PatternType.AIRPLANE_SINGLE: 4,
    PatternType.FOUR_TWO_PAIR: 5,
    PatternType.FOUR_TWO_SINGLE: 6,
    PatternType.STRAIGHT: 7,
    PatternType.PAIR_STRAIGHT: 8,
    PatternType.TRIPLE_PAIR: 9,
    PatternType.TRIPLE_SINGLE: 10,
    PatternType.TRIPLE: 11,
    PatternType.PAIR: 12,
    PatternType.SINGLE: 13,
}


def recognize(
    cards: Sequence[Card], config: RuleConfig = DEFAULT_RULE_CONFIG
) -> tuple[Pattern, ...]:
    """返回覆盖全部提交牌的所有合法候选，非法输入返回空元组。"""
    cards = tuple(cards)
    if not _valid_cards(cards):
        return ()
    counts = _counts(cards)
    candidates: list[Pattern] = []
    _add_simple_patterns(cards, counts, candidates)
    _add_sequences(cards, counts, candidates)
    _add_airplanes(cards, counts, config, candidates)
    _add_four_with_two(cards, counts, config, candidates)
    unique: dict[tuple[object, ...], Pattern] = {}
    for candidate in candidates:
        key = (candidate.type, candidate.body_ranks, candidate.wing_ranks, candidate.main_rank)
        unique[key] = candidate
    return tuple(
        sorted(
            unique.values(),
            key=lambda p: (
                _TYPE_PRIORITY[p.type],
                -p.main_rank,
                -p.sequence_length,
                p.length,
                p.body_ranks,
                p.wing_ranks,
            ),
        )
    )


def classify(cards: Sequence[Card], config: RuleConfig = DEFAULT_RULE_CONFIG) -> Pattern | None:
    """按稳定规则选择自由出牌时的首个候选。"""
    candidates = recognize(cards, config)
    return candidates[0] if candidates else None


def identify(cards: Sequence[Card], config: RuleConfig = DEFAULT_RULE_CONFIG) -> Pattern | None:
    """classify 的语义别名，方便服务端使用。"""
    return classify(cards, config)
