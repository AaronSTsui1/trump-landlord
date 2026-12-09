import pytest

from trump_game.core.cards import Card, create_deck
from trump_game.core.comparison import beats_any, can_beat, compare_patterns
from trump_game.core.patterns import Pattern, PatternType, classify, recognize


def hand(*ranks: int) -> tuple[Card, ...]:
    counts: dict[int, int] = {}
    cards: list[Card] = []
    deck = create_deck()
    for rank in ranks:
        occurrence = counts.get(rank, 0)
        counts[rank] = occurrence + 1
        cards.append([card for card in deck if card.rank == rank][occurrence])
    return tuple(cards)


def pattern(*ranks: int) -> Pattern:
    result = classify(hand(*ranks))
    assert result is not None
    return result


def test_same_type_compares_main_rank_only() -> None:
    assert compare_patterns(pattern(4), pattern(3)) == 1
    assert compare_patterns(pattern(3, 3, 3, 5), pattern(3, 3, 3, 4)) == 0
    assert compare_patterns(pattern(3, 3, 3, 4, 4), pattern(3, 3, 3, 5, 5)) == 0


def test_different_normal_types_cannot_beat_each_other() -> None:
    assert not can_beat(pattern(3, 3), pattern(3))
    assert not can_beat(pattern(3, 3, 3), pattern(3, 3, 3, 4))
    assert not can_beat(pattern(3, 4, 5, 6, 7, 8), pattern(3, 4, 5, 6, 7))


def test_bomb_beats_normal_and_larger_bomb_beats_smaller_bomb() -> None:
    assert can_beat(pattern(3, 3, 3, 3), pattern(3))
    assert can_beat(pattern(4, 4, 4, 4), pattern(3, 3, 3, 3))
    assert not can_beat(pattern(3, 3, 3, 3), pattern(4, 4, 4, 4))


def test_rocket_is_largest() -> None:
    rocket = pattern(16, 17)
    assert can_beat(rocket, pattern(15, 15, 15, 15))
    assert not can_beat(pattern(15, 15, 15, 15), rocket)
    assert not can_beat(rocket, rocket)


@pytest.mark.parametrize("copies", [1, 2, 3, 4])
def test_rank_order_for_every_plain_rank_and_bomb(copies: int) -> None:
    for low in range(3, 16):
        for high in range(3, 16):
            assert can_beat(pattern(*(high,) * copies), pattern(*(low,) * copies)) == (high > low)


def test_attachments_do_not_override_body_strength() -> None:
    assert can_beat(pattern(4, 4, 4, 5, 5), pattern(3, 3, 3, 14, 14))
    assert not can_beat(pattern(3, 3, 3, 14, 14), pattern(4, 4, 4, 5, 5))
    assert not can_beat(pattern(3, 3, 3, 3, 14, 14), pattern(3, 3, 3, 3, 4, 4))


def test_ambiguous_airplane_selects_matching_response() -> None:
    submitted = hand(4, 4, 4, 5, 5, 5, 6, 6, 6, 7, 7, 7)
    candidates = recognize(submitted)
    free = beats_any(candidates, None)
    assert free.type == PatternType.AIRPLANE
    target = pattern(3, 3, 3, 4, 4, 4, 5, 5, 5, 8, 9, 10)
    selected = beats_any(candidates, target)
    assert selected.type == PatternType.AIRPLANE_SINGLE
    assert selected.sequence_length == 3
    assert selected.main_rank == 7


def test_four_with_two_is_not_a_bomb() -> None:
    assert not can_beat(pattern(15, 15, 15, 15, 3, 3), pattern(3, 3, 3, 3))
    assert not can_beat(pattern(15, 15, 15, 15, 3, 3), pattern(14))
    assert can_beat(pattern(15, 15, 15, 15, 3, 3), pattern(14, 14, 14, 14, 4, 4))


def test_equal_rank_different_suits_cannot_beat() -> None:
    assert not can_beat(classify((Card(3, "H"),)), classify((Card(3, "S"),)))
