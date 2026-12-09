import random

import pytest

from trump_game.core.cards import Card, create_deck, deal_cards, shuffle_deck


def test_standard_deck_is_complete_and_unique() -> None:
    deck = create_deck()
    assert len(deck) == 54
    assert len({card.card_id for card in deck}) == 54
    assert sum(card.rank <= 15 for card in deck) == 52
    assert {card.rank for card in deck if card.rank >= 16} == {16, 17}
    assert all(card.suit in {"S", "H", "C", "D"} for card in deck if card.rank <= 15)


def test_shuffle_is_reproducible_with_injected_rng() -> None:
    assert shuffle_deck(random.Random(42)) == shuffle_deck(random.Random(42))
    assert set(shuffle_deck(random.Random(42))) == set(create_deck())


@pytest.mark.parametrize("first_seat", [0, 1, 2])
def test_deal_has_17_17_17_and_three_bottom_cards(first_seat: int) -> None:
    deal = deal_cards(random.Random(7), first_seat=first_seat)
    assert tuple(len(hand) for hand in deal.hands) == (17, 17, 17)
    assert len(deal.bottom) == 3
    assert len({card.card_id for card in deal.all_cards()}) == 54
    assert set(deal.all_cards()) == set(create_deck())


def test_deal_rejects_invalid_seat() -> None:
    with pytest.raises(ValueError):
        deal_cards(first_seat=3)


def test_card_rejects_invalid_rank_and_joker_suit() -> None:
    with pytest.raises(ValueError):
        Card(2, "S", "bad")
    with pytest.raises(ValueError):
        Card(16, "S", "small")


@pytest.mark.parametrize("rank", [True, 3.0, "3", 2, 18])
def test_card_rejects_wrong_rank_type_and_range(rank: object) -> None:
    with pytest.raises(ValueError):
        Card(rank, "S")


def test_canonical_card_ids_cannot_impersonate_another_card() -> None:
    assert Card(3, "S").card_id == "S3"
    assert Card(16, "J").card_id == "SJ"
    with pytest.raises(ValueError):
        Card(3, "S", "H3")
    with pytest.raises(ValueError):
        Card(16, "J", "fake-small-joker")


@pytest.mark.parametrize(("suit", "card_id"), [(None, ""), ("S", None), ("S", 0), (4, "")])
def test_card_identity_types_are_strict(suit: object, card_id: object) -> None:
    with pytest.raises(ValueError):
        Card(3, suit, card_id)


def test_new_deck_and_shuffle_called_on_every_deal() -> None:
    class CountingShuffle:
        def __init__(self) -> None:
            self.calls = 0

        def shuffle(self, cards: list[object]) -> None:
            self.calls += 1
            cards.reverse()

    rng = CountingShuffle()
    first = deal_cards(rng)
    second = deal_cards(rng)
    assert rng.calls == 2
    assert first == second  # 测试源刻意固定顺序，不能要求随机结果永不重复。
    assert first.hands[0] is not second.hands[0]


@pytest.mark.parametrize("seat", [True, 1.0, "1", -1, 3])
def test_deal_rejects_bad_seat_types(seat: object) -> None:
    with pytest.raises(ValueError):
        deal_cards(first_seat=seat)
