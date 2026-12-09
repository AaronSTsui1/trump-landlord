"""UNIT-BID：真实座位规则与不可变叫分状态，不创建模拟玩家。"""

import random
from dataclasses import FrozenInstanceError

import pytest

from trump_game.core.bidding import BidAction, BiddingState, FirstBidRotation
from trump_game.core.errors import RuleError


@pytest.mark.parametrize("first", (0, 1, 2))
@pytest.mark.parametrize(
    ("scores", "winner_offset", "base"),
    (
        ((0, 0, 0), 0, 1),
        ((1, 2, 0), 1, 2),
        ((0, 1, 2), 2, 2),
        ((2, 0, 0), 0, 2),
        ((3,), 0, 3),
        ((0, 3), 1, 3),
        ((0, 2, 3), 2, 3),
    ),
)
def test_bidding_flow(first: int, scores: tuple[int, ...], winner_offset: int, base: int) -> None:
    state = BiddingState(first)
    for offset, score in enumerate(scores):
        previous = state
        assert state.current_seat == (first + offset) % 3
        assert state.landlord_seat is None
        state = state.bid(state.current_seat, score)
        assert len(previous.history) == offset
    assert state.completed
    assert state.landlord_seat == (first + winner_offset) % 3
    assert state.base_score == base
    assert state.current_seat is None
    assert state.available_scores == ()


def test_available_scores_and_pass_always_allowed() -> None:
    state = BiddingState(1)
    assert state.available_scores == (0, 1, 2, 3)
    state = state.bid(1, 1)
    assert state.available_scores == (0, 2, 3)
    state = state.bid(2, 2)
    assert state.available_scores == (0, 3)
    state = state.bid(0, 0)
    assert state.landlord_seat == 2


@pytest.mark.parametrize("score", (-1, 4, 1.0, 1.5, "1", None, True, False, [], {}))
def test_invalid_bid_types_or_values_are_rejected_without_consuming_turn(score: object) -> None:
    original = BiddingState(2)
    with pytest.raises(RuleError) as exc:
        original.bid(2, score)
    assert exc.value.code == "INVALID_BID"
    assert original.history == ()
    assert original.current_seat == 2


@pytest.mark.parametrize("score", (1, 2))
def test_lower_or_equal_bid_is_rejected_without_state_change(score: int) -> None:
    state = BiddingState(0).bid(0, 2)
    with pytest.raises(RuleError, match="高于"):
        state.bid(1, score)
    assert state.history == (BidAction(0, 2),)
    assert state.current_seat == 1
    assert state.highest_bidder == 0


def test_wrong_seat_repeat_and_finished_bids_are_rejected() -> None:
    state = BiddingState(0)
    with pytest.raises(RuleError) as exc:
        state.bid(1, 1)
    assert exc.value.code == "NOT_YOUR_TURN"
    state = state.bid(0, 1)
    with pytest.raises(RuleError):
        state.bid(0, 2)
    final = state.bid(1, 3)
    with pytest.raises(RuleError) as exc:
        final.bid(2, 0)
    assert exc.value.code == "BIDDING_FINISHED"


@pytest.mark.parametrize("seat", (-1, 3, True, False, 1.0, "0", None))
def test_invalid_seats(seat: object) -> None:
    with pytest.raises(RuleError) as exc:
        BiddingState(seat)
    assert exc.value.code == "INVALID_SEAT"


def test_immutable_bidding_state_and_invalid_history() -> None:
    state = BiddingState(0)
    with pytest.raises(FrozenInstanceError):
        state.first_seat = 2
    with pytest.raises(RuleError):
        BiddingState(0, [BidAction(0, 0)])
    for history in (
        (BidAction(1, 1),),
        (BidAction(0, 2), BidAction(1, 1)),
        (BidAction(0, 3), BidAction(1, 0)),
        (BidAction(0, 0), BidAction(1, 0), BidAction(2, 0), BidAction(0, 0)),
    ):
        with pytest.raises(RuleError):
            BiddingState(0, history)


@pytest.mark.parametrize("initial", (0, 1, 2))
def test_first_bid_random_once_and_rotates_fixed_seats(initial: int) -> None:
    class InitialSeatSource:
        calls = 0

        def randrange(self, stop: int) -> int:
            assert stop == 3
            self.calls += 1
            return initial

    source = InitialSeatSource()
    original = FirstBidRotation()
    rotation = original
    seats = []
    for index in range(10):
        seat, rotation = rotation.next_round(source)
        seats.append(seat)
        assert rotation.dealt_rounds == index + 1
        assert rotation.next_seat == (initial + index + 1) % 3
    assert seats == [(initial + offset) % 3 for offset in range(10)]
    assert source.calls == 1
    assert original.dealt_rounds == 0
    assert original.first_seat is None


def test_rotation_is_reproducible_with_test_rng_but_default_is_system_random() -> None:
    first, _ = FirstBidRotation().next_round(random.Random(42))
    repeated, _ = FirstBidRotation().next_round(random.Random(42))
    assert first == repeated
    default, next_state = FirstBidRotation().next_round()
    assert default in (0, 1, 2)
    assert next_state.dealt_rounds == 1


def test_failed_start_does_not_advance_rotation_and_aborted_dealt_round_still_counts() -> None:
    rotation = FirstBidRotation()
    seat, dealt = rotation.next_round(random.Random(10))
    # 不保存候选新游标相当于未成功发牌；保存后即使该局中止也继续轮换。
    assert rotation.dealt_rounds == 0
    next_seat, after_abort = dealt.next_round()
    assert next_seat == (seat + 1) % 3
    assert after_abort.dealt_rounds == 2


@pytest.mark.parametrize(("first", "rounds"), ((None, 1), (0, 0), (2, -1), (1, True), (3, 1)))
def test_invalid_rotation_state(first: int | None, rounds: int) -> None:
    with pytest.raises(RuleError):
        FirstBidRotation(first, rounds)
