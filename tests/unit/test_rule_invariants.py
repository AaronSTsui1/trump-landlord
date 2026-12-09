"""使用标准牌堆检查规则不变量；不创建玩家、机器人或伪造牌实体。"""

from __future__ import annotations

from itertools import combinations, combinations_with_replacement

from trump_game.core.cards import Card, create_deck
from trump_game.core.comparison import can_beat
from trump_game.core.patterns import PatternType, classify, recognize


def cards_for_ranks(ranks: tuple[int, ...]) -> tuple[Card, ...]:
    """从真实54张标准牌实体中取所需牌，不产生第五张同点数或第二张王。"""
    deck = create_deck()
    picked: list[Card] = []
    for rank in ranks:
        picked.append(next(card for card in deck if card.rank == rank and card not in picked))
    return tuple(picked)


def test_every_physical_single_and_pair() -> None:
    deck = create_deck()
    for card in deck:
        result = classify((card,))
        assert result is not None
        assert result.type == PatternType.SINGLE and result.main_rank == card.rank
    # 穷举54选2：普通同点数对子、唯一王炸，其他组合都不能作为一手牌。
    pair_count = rocket_count = 0
    for first, second in combinations(deck, 2):
        candidates = recognize((first, second))
        if first.rank == second.rank:
            pair_count += 1
            assert len(candidates) == 1 and candidates[0].type == PatternType.PAIR
        elif {first.rank, second.rank} == {16, 17}:
            rocket_count += 1
            assert len(candidates) == 1 and candidates[0].type == PatternType.ROCKET
        else:
            assert candidates == ()
    assert pair_count == 78 and rocket_count == 1


def test_all_small_rank_shapes_match_independent_structural_definition() -> None:
    # 3～5张的所有物理可构造点数组成，独立按频数判断而非复用识别器分支。
    for size in (3, 4, 5):
        for ranks in combinations_with_replacement(range(3, 18), size):
            frequencies = sorted(ranks.count(rank) for rank in set(ranks))
            if max(frequencies) > 4 or ranks.count(16) > 1 or ranks.count(17) > 1:
                continue
            expected: PatternType | None = None
            if size == 3 and frequencies == [3]:
                expected = PatternType.TRIPLE
            elif size == 4 and frequencies == [4]:
                expected = PatternType.BOMB
            elif size == 4 and frequencies == [1, 3]:
                expected = PatternType.TRIPLE_SINGLE
            elif size == 5 and frequencies == [2, 3]:
                expected = PatternType.TRIPLE_PAIR
            elif size == 5 and len(set(ranks)) == 5 and ranks[-1] <= 14:
                if ranks[-1] - ranks[0] == 4:
                    expected = PatternType.STRAIGHT
            result = classify(cards_for_ranks(ranks))
            assert (result.type if result is not None else None) == expected, ranks


def test_every_allowed_contiguous_sequence_and_card_limit() -> None:
    for multiplicity, minimum, kind in (
        (1, 5, PatternType.STRAIGHT),
        (2, 3, PatternType.PAIR_STRAIGHT),
        (3, 2, PatternType.AIRPLANE),
    ):
        for start in range(3, 15):
            for stop in range(start + minimum, 16):
                ranks = tuple(rank for rank in range(start, stop) for _ in range(multiplicity))
                result = classify(cards_for_ranks(ranks))
                if len(ranks) > 20:
                    assert result is None
                else:
                    assert result is not None
                    assert result.type == kind and result.main_rank == stop - 1
                    assert result.sequence_length == stop - start


def test_bomb_order_and_rocket_domination_for_every_rank() -> None:
    bombs = [classify(cards_for_ranks((rank,) * 4)) for rank in range(3, 16)]
    rocket = classify(cards_for_ranks((16, 17)))
    assert rocket is not None
    for index, left in enumerate(bombs):
        assert left is not None
        assert can_beat(rocket, left) and not can_beat(left, rocket)
        for other_index, right in enumerate(bombs):
            assert right is not None
            assert can_beat(left, right) == (index > other_index)
    assert not can_beat(rocket, rocket)


def test_recognition_is_invariant_under_card_order() -> None:
    submitted = cards_for_ranks((3, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6))
    expected = recognize(submitted)
    for offset in range(len(submitted)):
        rotated = submitted[offset:] + submitted[:offset]
        assert recognize(rotated) == expected
        assert recognize(tuple(reversed(rotated))) == expected
