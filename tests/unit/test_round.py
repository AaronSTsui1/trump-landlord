"""UNIT-TURN：用完整54张真实实体牌验证权威回合，不存在产品模拟玩家。"""

import random
from dataclasses import FrozenInstanceError, replace

import pytest

from trump_game.core.cards import Card, Deal, create_deck, deal_cards
from trump_game.core.errors import RuleError
from trump_game.core.patterns import PatternType, classify
from trump_game.core.round import GameRound, RoundPhase
from trump_game.core.scoring import Winner


def _partition(
    landlord_cards: tuple[Card, ...],
    *,
    first_farmer: tuple[Card, ...] | None = None,
    landlord: int = 0,
) -> Deal:
    """从实际标准牌堆做确定性分割；测试输入也须满足17/17/17/3守恒。"""
    assert len(landlord_cards) == 20
    remaining = tuple(card for card in create_deck() if card not in landlord_cards)
    farmer_one = first_farmer if first_farmer is not None else remaining[:17]
    farmer_two = tuple(card for card in remaining if card not in farmer_one)
    assert len(farmer_one) == len(farmer_two) == 17
    farmers = [seat for seat in range(3) if seat != landlord]
    hands = [(), (), ()]
    hands[landlord] = landlord_cards[:17]
    hands[farmers[0]] = farmer_one
    hands[farmers[1]] = farmer_two
    return Deal((hands[0], hands[1], hands[2]), landlord_cards[17:])


def _low_rank_deal(landlord: int = 0) -> Deal:
    cards = tuple(card for card in create_deck() if card.rank <= 7)
    return _partition(cards, landlord=landlord)


def _suit_deal() -> Deal:
    wanted = tuple(
        card for card in create_deck() if card.suit == "S" or (card.suit == "H" and card.rank <= 9)
    )
    return _partition(wanted)


def _owned(state: GameRound, seat: int, rank: int, count: int = 1) -> tuple[Card, ...]:
    cards = tuple(card for card in state.hands[seat] if card.rank == rank)[:count]
    assert len(cards) == count
    return cards


def _playing(deal: Deal | None = None, landlord: int = 0) -> GameRound:
    return GameRound.start(deal or _suit_deal(), landlord).bid(landlord, 3)


@pytest.mark.parametrize("first", (0, 1, 2))
def test_real_shuffled_deal_starts_bidding_private_hand_and_hidden_bottom(first: int) -> None:
    state = GameRound.new(first, random.Random(121))
    assert state.phase is RoundPhase.BIDDING
    assert state.current_seat == first
    assert state.landlord_seat is state.base_score is state.winner is None
    assert state.public_bottom == ()
    for seat in range(3):
        snapshot = state.snapshot_for(seat)
        assert set(snapshot.hand) == set(state.hands[seat])
        assert snapshot.hand_counts == (17, 17, 17)
        assert snapshot.bottom == ()
        assert len(snapshot.hand) == 17
        assert not set(snapshot.hand) & set(state.hands[(seat + 1) % 3])
        assert not hasattr(snapshot, "hands")
    assert sum(map(len, state.hands)) + len(state.bottom) == 54


@pytest.mark.parametrize("first", (0, 1, 2))
def test_all_pass_allocates_bottom_once_to_first_bidder_and_landlord_leads(first: int) -> None:
    initial = GameRound.new(first, random.Random(17))
    state = initial
    for offset in range(3):
        state = state.bid((first + offset) % 3, 0)
    assert state.phase is RoundPhase.PLAYING
    assert state.landlord_seat == first
    assert state.base_score == 1
    assert state.current_seat == first
    assert len(state.hands[first]) == 20
    assert set(initial.hands[first]) | set(initial.bottom) == set(state.hands[first])
    assert len(set(state.hands[0] + state.hands[1] + state.hands[2])) == 54
    for seat in range(3):
        assert state.snapshot_for(seat).bottom == state.bottom
    assert tuple(map(len, initial.hands)) == (17, 17, 17)


def test_three_bid_finishes_early_and_wrong_phase_is_rejected() -> None:
    state = GameRound.new(1, random.Random(21))
    with pytest.raises(RuleError):
        state.play(1, state.hands[1][:1])
    with pytest.raises(RuleError):
        state.pass_turn(1)
    after = state.bid(1, 0).bid(2, 3)
    assert len(after.bidding.history) == 2
    assert after.landlord_seat == 2
    assert len(after.hands[2]) == 20
    with pytest.raises(RuleError) as exc:
        after.bid(0, 0)
    assert exc.value.code == "WRONG_PHASE"


def test_clockwise_and_two_passes_restore_lead_without_losing_future_rights() -> None:
    original = _playing()
    state = original.play(0, _owned(original, 0, 3))
    assert state.current_seat == 1
    assert state.play_counts == (1, 0, 0)
    assert state.table_pattern.type is PatternType.SINGLE
    state = state.pass_turn(1)
    assert state.current_seat == 2 and state.pass_count == 1
    state = state.pass_turn(2)
    assert state.current_seat == 0
    assert state.table_pattern is None
    assert state.pass_count == 0
    state = state.play(0, _owned(state, 0, 4))
    # 先前不要不会永久跳过该玩家，仍可以合法跟牌。
    state = state.play(1, _owned(state, 1, 5))
    assert state.current_seat == 2
    assert state.play_counts == (2, 1, 0)
    assert len(original.hands[0]) == 20
    assert original.played_cards == ()


def test_intervening_higher_play_resets_pass_count_and_returns_to_last_player() -> None:
    state = _playing()
    state = state.play(0, _owned(state, 0, 3)).pass_turn(1)
    state = state.play(2, _owned(state, 2, 5))
    assert state.pass_count == 0 and state.last_player == 2
    state = state.pass_turn(0).pass_turn(1)
    assert state.current_seat == 2
    assert state.table_pattern is None
    assert state.play_counts == (1, 0, 1)


def test_free_leader_cannot_pass_and_wrong_turn_leaves_state_unchanged() -> None:
    state = _playing()
    with pytest.raises(RuleError) as exc:
        state.pass_turn(0)
    assert exc.value.code == "CANNOT_PASS"
    with pytest.raises(RuleError) as exc:
        state.play(1, state.hands[1][:1])
    assert exc.value.code == "NOT_YOUR_TURN"
    assert state.current_seat == 0
    assert state.play_counts == (0, 0, 0)


@pytest.mark.parametrize(
    ("case", "code"),
    (
        ("empty", "EMPTY_PLAY"),
        ("duplicate", "DUPLICATE_CARD"),
        ("not_owned", "CARD_NOT_OWNED"),
        ("invalid_type", "INVALID_CARDS"),
        ("invalid_pattern", "INVALID_PATTERN"),
        ("not_iterable", "INVALID_CARDS"),
    ),
)
def test_illegal_plays_are_rejected_without_any_side_effect(case: str, code: str) -> None:
    state = _playing()
    choices = {
        "empty": (),
        "duplicate": (state.hands[0][0], state.hands[0][0]),
        "not_owned": (state.hands[1][0],),
        "invalid_type": ("S3",),
        "invalid_pattern": _owned(state, 0, 3) + _owned(state, 0, 4),
        "not_iterable": None,
    }
    before = state.snapshot_for(0)
    with pytest.raises(RuleError) as exc:
        state.play(0, choices[case])
    assert exc.value.code == code
    assert state.snapshot_for(0) == before
    assert state.bomb_count == state.rocket_count == 0


def test_following_requires_same_type_strictly_higher_and_no_state_change_on_rejection() -> None:
    state = _playing()
    state = state.play(0, _owned(state, 0, 7))
    before = state.snapshot_for(1)
    with pytest.raises(RuleError) as exc:
        state.play(1, _owned(state, 1, 3))
    assert exc.value.code == "CANNOT_BEAT"
    assert state.snapshot_for(1) == before


def test_play_ids_resolves_only_owned_cards_and_duplicate_unknown_invalid_ids_reject() -> None:
    state = _playing()
    card = state.hands[0][0]
    assert state.play_ids(0, [card.card_id]) == state.play(0, [card])
    for ids, expected in (
        ([card.card_id, card.card_id], "DUPLICATE_CARD"),
        ([state.hands[1][0].card_id], "CARD_NOT_OWNED"),
        (["not-a-card"], "CARD_NOT_OWNED"),
        ([1], "INVALID_CARDS"),
        (card.card_id, "INVALID_CARDS"),
        (None, "INVALID_CARDS"),
    ):
        with pytest.raises(RuleError) as exc:
            state.play_ids(0, ids)
        assert exc.value.code == expected


@pytest.mark.parametrize("landlord", (0, 1, 2))
def test_landlord_spring_last_bomb_counts_and_deltas_map_fixed_seats(landlord: int) -> None:
    state = _playing(_low_rank_deal(landlord), landlord)
    for rank in range(3, 8):
        state = state.play(landlord, _owned(state, landlord, rank, 4))
        if rank != 7:
            state = state.pass_turn((landlord + 1) % 3).pass_turn((landlord + 2) % 3)
    assert state.phase is RoundPhase.FINISHED
    assert state.current_seat is None
    assert state.winner_seat == landlord
    assert state.winner is Winner.LANDLORD
    assert state.bomb_count == 5
    assert state.play_counts[landlord] == 5
    assert state.settlement.spring
    assert not state.settlement.anti_spring
    assert state.multiplier == 64
    assert state.score_deltas[landlord] == 384
    assert sorted(state.score_deltas) == [-192, -192, 384]
    assert sum(state.score_deltas) == 0
    assert len(state.played_cards) + sum(map(len, state.hands)) == 54
    for operation in (
        lambda: state.play(landlord, []),
        lambda: state.pass_turn((landlord + 1) % 3),
        lambda: state.bid(landlord, 3),
        lambda: state.abort("迟到的断线"),
    ):
        with pytest.raises(RuleError):
            operation()


def test_farmer_anti_spring_and_both_farmers_win_with_remaining_partner_cards() -> None:
    deck = create_deck()
    landlord_cards = tuple(card for card in deck if card.rank <= 7)
    farmer_cards = tuple(
        card
        for card in deck
        if (card.suit in ("S", "H") and 8 <= card.rank <= 15) or card.rank == 16
    )
    state = _playing(_partition(landlord_cards, first_farmer=farmer_cards))
    state = state.play(0, _owned(state, 0, 3))
    state = state.play(1, _owned(state, 1, 16)).pass_turn(2).pass_turn(0)
    for suit in ("S", "H"):
        straight = tuple(
            card for card in state.hands[1] if card.suit == suit and 8 <= card.rank <= 14
        )
        state = state.play(1, straight).pass_turn(2).pass_turn(0)
    state = state.play(1, _owned(state, 1, 15, 2))
    assert state.winner is Winner.FARMERS
    assert state.winner_seat == 1
    assert state.hands[1] == ()
    assert len(state.hands[2]) == 17
    assert state.play_counts == (1, 4, 0)
    assert state.settlement.anti_spring
    assert not state.settlement.spring
    assert state.score_deltas == (-12, 6, 6)


def test_rocket_count_is_once_and_ordinary_four_with_two_does_not_double() -> None:
    state = _playing(_low_rank_deal())
    state = state.play(0, _owned(state, 0, 3)).pass_turn(1)
    state = state.play(2, _owned(state, 2, 16) + _owned(state, 2, 17))
    assert state.rocket_count == 1
    assert state.bomb_count == 0
    assert state.multiplier == 2
    ordinary = _playing(_low_rank_deal())
    ordinary = ordinary.play(0, _owned(ordinary, 0, 3, 4) + _owned(ordinary, 0, 4, 2))
    assert ordinary.table_pattern.type is PatternType.FOUR_TWO_SINGLE
    assert ordinary.bomb_count == ordinary.rocket_count == 0
    assert ordinary.multiplier == 1
    assert state.multiplier == 2


@pytest.mark.parametrize("during_play", (False, True))
def test_abort_has_no_winner_or_settlement_and_cannot_continue(during_play: bool) -> None:
    state = GameRound.new(0, random.Random(27))
    if during_play:
        state = state.bid(0, 3)
    aborted = state.abort("玩家断线")
    assert aborted.phase is RoundPhase.ABORTED
    assert aborted.current_seat is None
    assert aborted.winner is None
    assert aborted.winner_seat is None
    assert aborted.settlement is None
    assert aborted.score_deltas is None
    assert aborted.hands == state.hands
    assert aborted.play_counts == state.play_counts
    for operation in (
        lambda: aborted.bid(0, 3),
        lambda: aborted.play(0, aborted.hands[0][:1]),
        lambda: aborted.pass_turn(0),
        lambda: aborted.abort("重复断线"),
    ):
        with pytest.raises(RuleError):
            operation()


def test_invalid_abort_reason_immutable_state_and_snapshot() -> None:
    state = _playing()
    snapshot = state.snapshot_for(0)
    with pytest.raises(FrozenInstanceError):
        state.current_seat = 1
    with pytest.raises(FrozenInstanceError):
        snapshot.hand = ()
    for reason in ("", "  ", None, 10):
        with pytest.raises(RuleError):
            state.abort(reason)
    with pytest.raises(RuleError):
        state.snapshot_for(True)


def test_invalid_deal_is_rejected_and_real_deal_conserved_through_actions() -> None:
    deal = deal_cards(random.Random(35))
    with pytest.raises(ValueError):
        GameRound.start(Deal((deal.hands[0], deal.hands[0], deal.hands[2]), deal.bottom), 0)
    with pytest.raises(ValueError):
        GameRound.start(
            Deal(
                (deal.hands[0][:-1], deal.hands[1] + deal.hands[0][-1:], deal.hands[2]), deal.bottom
            ),
            0,
        )
    state = _playing()
    for rank in (3, 4, 5):
        state = state.play(0, _owned(state, 0, rank)).pass_turn(1).pass_turn(2)
        cards = state.hands[0] + state.hands[1] + state.hands[2] + state.played_cards
        assert len(cards) == len(set(cards)) == 54
        assert set(cards) == set(create_deck())


def test_ambiguous_airplane_uses_matching_follow_candidate_instead_of_free_lead_type() -> None:
    deck = create_deck()
    lead = tuple(
        card
        for rank in (3, 4, 5, 14)
        for card in (tuple(item for item in deck if item.rank == rank)[:3])
    )
    reply = tuple(
        card
        for rank in (6, 7, 8, 9)
        for card in (tuple(item for item in deck if item.rank == rank)[:3])
    )
    remaining = tuple(card for card in deck if card not in lead + reply)
    deal = _partition(lead + remaining[:8], first_farmer=reply + remaining[8:13])
    state = _playing(deal)
    state = state.play(0, lead)
    assert state.table_pattern.type is PatternType.AIRPLANE_SINGLE
    assert classify(reply).type is PatternType.AIRPLANE
    state = state.play(1, reply)
    assert state.table_pattern.type is PatternType.AIRPLANE_SINGLE
    assert state.table_pattern.sequence_length == 3
    assert state.table_pattern.main_rank == 9
    assert state.current_seat == 2
    assert state.bomb_count == state.rocket_count == 0


@pytest.mark.parametrize(
    "changes",
    (
        {"current_seat": 1},
        {"winner_seat": 0},
        {"play_counts": (1, 0, 0)},
        {"bomb_count": 1},
        {"rocket_count": 2},
        {"pass_count": 1},
        {"last_player": 0},
        {"phase": RoundPhase.FINISHED, "current_seat": None, "winner_seat": 0},
        {"abort_reason": "活动局不应有异常原因"},
    ),
)
def test_public_round_constructor_rejects_impossible_states(changes: dict[str, object]) -> None:
    state = _playing()
    with pytest.raises(RuleError):
        replace(state, **changes)


def test_public_round_constructor_validates_table_cards_ownership_and_actual_pattern() -> None:
    state = _playing()
    state = state.play(0, _owned(state, 0, 3))
    with pytest.raises(RuleError):
        replace(state, table_pattern=classify(state.hands[1][:1]))
    with pytest.raises(RuleError):
        replace(state, table_pattern=replace(state.table_pattern, main_rank=17))
    with pytest.raises(RuleError):
        replace(state, played_by=((), state.played_cards, ()))
    with pytest.raises(RuleError):
        replace(state, play_counts=(0, 0, 0))
    with pytest.raises(RuleError):
        replace(state, current_seat=2)
