from collections import Counter
from dataclasses import FrozenInstanceError
from itertools import permutations

import pytest

from trump_game.core.cards import Card, create_deck
from trump_game.core.patterns import PatternType, classify, recognize
from trump_game.core.rule_config import RuleConfig


def hand(*ranks: int) -> tuple[Card, ...]:
    used: Counter[int] = Counter()
    cards: list[Card] = []
    deck = create_deck()
    for rank in ranks:
        card = [card for card in deck if card.rank == rank][used[rank]]
        used[rank] += 1
        cards.append(card)
    return tuple(cards)


@pytest.mark.parametrize(
    ("ranks", "expected"),
    [
        ((3,), PatternType.SINGLE),
        ((3, 3), PatternType.PAIR),
        ((3, 3, 3), PatternType.TRIPLE),
        ((3, 3, 3, 4), PatternType.TRIPLE_SINGLE),
        ((3, 3, 3, 4, 4), PatternType.TRIPLE_PAIR),
        ((3, 4, 5, 6, 7), PatternType.STRAIGHT),
        ((3, 3, 4, 4, 5, 5), PatternType.PAIR_STRAIGHT),
        ((3, 3, 3, 4, 4, 4), PatternType.AIRPLANE),
        ((3, 3, 3, 4, 4, 4, 5, 6), PatternType.AIRPLANE_SINGLE),
        ((3, 3, 3, 4, 4, 4, 5, 5, 6, 6), PatternType.AIRPLANE_PAIR),
        ((3, 3, 3, 3, 4, 5), PatternType.FOUR_TWO_SINGLE),
        ((3, 3, 3, 3, 4, 4, 5, 5), PatternType.FOUR_TWO_PAIR),
        ((3, 3, 3, 3), PatternType.BOMB),
        ((16, 17), PatternType.ROCKET),
    ],
)
def test_all_standard_pattern_types(ranks: tuple[int, ...], expected: PatternType) -> None:
    assert classify(hand(*ranks)).type == expected


@pytest.mark.parametrize(
    "ranks",
    [
        (3, 3, 4, 4, 5),  # 不完整双顺
        (3, 4, 5, 6),  # 单顺少于五张
        (3, 4, 5, 6, 7, 15),  # 顺子含2
        (11, 12, 13, 14, 15),  # 顺子含2
        (3, 3, 3, 5, 5, 5),  # 飞机主体不连续
        (14, 14, 14, 15, 15, 15),  # 飞机主体含2
        (3, 3, 3, 4, 4, 4, 5),  # 飞机缺一只单翅
        (3, 3, 3, 4, 4, 4, 5, 5, 5, 5),  # 对翅不成k个对子
        (3, 3, 3, 3, 4, 4, 4, 4),  # 不能识别四带两对
    ],
)
def test_illegal_patterns_are_rejected(ranks: tuple[int, ...]) -> None:
    assert recognize(hand(*ranks)) == ()


def test_airplane_single_allows_repeated_wing_ranks_by_default() -> None:
    assert classify(hand(3, 3, 3, 4, 4, 4, 5, 5)).type == PatternType.AIRPLANE_SINGLE
    config = RuleConfig(airplane_single_wings_allow_repeated_ranks=False)
    assert recognize(hand(3, 3, 3, 4, 4, 4, 5, 5), config) == ()


def test_airplane_single_rejects_two_jokers_as_wings() -> None:
    assert recognize(hand(3, 3, 3, 4, 4, 4, 16, 17)) == ()


def test_airplane_pair_requires_distinct_rank_pairs() -> None:
    assert classify(hand(3, 3, 3, 4, 4, 4, 5, 5, 6, 6)).type == PatternType.AIRPLANE_PAIR
    assert recognize(hand(3, 3, 3, 4, 4, 4, 5, 5, 5, 5)) == ()


def test_four_two_single_allows_one_pair_but_not_two_jokers() -> None:
    assert classify(hand(3, 3, 3, 3, 4, 4)).type == PatternType.FOUR_TWO_SINGLE
    assert recognize(hand(3, 3, 3, 3, 16, 17)) == ()


def test_ambiguous_airplane_returns_all_candidates() -> None:
    candidates = recognize(hand(3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6))
    assert {candidate.type for candidate in candidates} >= {
        PatternType.AIRPLANE,
        PatternType.AIRPLANE_SINGLE,
    }
    assert classify(hand(3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6)).type == PatternType.AIRPLANE


def test_airplane_wings_cannot_reuse_body_rank() -> None:
    assert recognize(hand(3, 3, 3, 3, 4, 4, 4, 4)) == ()
    assert classify(hand(3, 3, 3, 4, 4, 4)).type == PatternType.AIRPLANE


def test_four_equal_single_wings_are_not_counted_as_a_bomb() -> None:
    cards = hand(*(3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 7, 7))
    pattern = classify(cards)
    assert pattern.type == PatternType.AIRPLANE_SINGLE
    assert pattern.wing_ranks == (7, 7, 7, 7)
    assert not pattern.is_bomb


def test_dual_joker_restriction_applies_to_more_than_two_wings() -> None:
    cards = hand(3, 3, 3, 4, 4, 4, 5, 5, 5, 8, 16, 17)
    assert recognize(cards) == ()
    allowed = RuleConfig(airplane_single_wings_allow_both_jokers=True)
    assert classify(cards, allowed).type == PatternType.AIRPLANE_SINGLE


def test_all_variant_flags_change_only_documented_wing_rules() -> None:
    repeated_pair_wings = hand(3, 3, 3, 4, 4, 4, 5, 5, 5, 5)
    assert recognize(repeated_pair_wings) == ()
    assert (
        classify(
            repeated_pair_wings, RuleConfig(airplane_pair_wings_require_distinct_ranks=False)
        ).type
        == PatternType.AIRPLANE_PAIR
    )
    assert recognize(hand(3, 3, 3, 3, 4, 4), RuleConfig(four_two_single_allow_pair=False)) == ()
    assert (
        classify(hand(3, 3, 3, 3, 16, 17), RuleConfig(four_two_single_allow_both_jokers=True)).type
        == PatternType.FOUR_TWO_SINGLE
    )
    double_bomb = hand(3, 3, 3, 3, 4, 4, 4, 4)
    candidates = recognize(double_bomb, RuleConfig(four_two_pair_require_distinct_ranks=False))
    assert [candidate.main_rank for candidate in candidates] == [4, 3]
    assert all(candidate.type == PatternType.FOUR_TWO_PAIR for candidate in candidates)


@pytest.mark.parametrize("size", range(5, 13))
def test_every_straight_length_up_to_ace(size: int) -> None:
    for start in range(3, 16 - size):
        pattern = classify(hand(*range(start, start + size)))
        assert pattern.type == PatternType.STRAIGHT
        assert pattern.main_rank == start + size - 1
        assert pattern.sequence_length == size


@pytest.mark.parametrize("size", range(3, 11))
def test_pair_straights_up_to_hand_capacity(size: int) -> None:
    for start in range(3, 16 - size):
        pattern = classify(hand(*(rank for rank in range(start, start + size) for _ in range(2))))
        assert pattern.type == PatternType.PAIR_STRAIGHT
        assert pattern.sequence_length == size


@pytest.mark.parametrize("size", range(2, 7))
def test_pure_airplane_lengths_and_upper_boundary(size: int) -> None:
    for start in range(3, 16 - size):
        cards = hand(*(rank for rank in range(start, start + size) for _ in range(3)))
        result = classify(cards)
        assert result.type == PatternType.AIRPLANE
        assert result.main_rank == start + size - 1


@pytest.mark.parametrize("size", range(2, 6))
def test_single_wing_airplane_lengths(size: int) -> None:
    body = tuple(rank for rank in range(3, 3 + size) for _ in range(3))
    wings = tuple(range(8, 8 + size))
    result = classify(hand(*(body + wings)))
    assert result.type == PatternType.AIRPLANE_SINGLE
    assert result.sequence_length == size


@pytest.mark.parametrize("size", range(2, 5))
def test_pair_wing_airplane_lengths(size: int) -> None:
    body = tuple(rank for rank in range(3, 3 + size) for _ in range(3))
    wings = tuple(rank for rank in range(8, 8 + size) for _ in range(2))
    result = classify(hand(*(body + wings)))
    assert result.type == PatternType.AIRPLANE_PAIR
    assert result.sequence_length == size


def test_candidates_are_independent_of_input_order() -> None:
    cards = hand(3, 3, 3, 4, 4, 4, 5, 5)
    expected = recognize(cards)
    for ordering in (cards[::-1], cards[::2] + cards[1::2]):
        assert recognize(ordering) == expected
    single_cards = hand(3, 4, 5, 6, 7)
    for ordering in permutations(single_cards):
        assert recognize(ordering) == recognize(single_cards)


def test_non_cards_duplicates_empty_and_over_capacity_are_rejected() -> None:
    assert recognize(()) == ()
    assert recognize(("S3",)) == ()
    assert recognize((Card(16, "J"), Card(16, "J"))) == ()
    assert recognize((Card(3, "S"), Card(3, "S"))) == ()
    # 七连飞机21张虽结构连续，也不能成为任何玩家单手出牌。
    assert recognize(hand(*(rank for rank in range(3, 10) for _ in range(3)))) == ()


def test_config_is_frozen_and_strictly_typed() -> None:
    with pytest.raises(FrozenInstanceError):
        RuleConfig().four_two_single_allow_pair = False
    with pytest.raises(ValueError):
        RuleConfig(four_two_single_allow_pair="false")
    assert RuleConfig().rule_config_id == "classic-v1"
    assert RuleConfig(four_two_single_allow_pair=False).rule_config_id == "classic-v1-101001"


def test_every_variant_configuration_has_unique_identifier() -> None:
    from itertools import product

    identifiers = {
        RuleConfig(*options).rule_config_id for options in product((False, True), repeat=6)
    }
    assert len(identifiers) == 64
