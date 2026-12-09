"""阶段1计分规则测试。"""

from __future__ import annotations

import pytest

from trump_game.core.scoring import (
    Settlement,
    Winner,
    calculate_multiplier,
    calculate_settlement,
)


def test_landlord_win_basic_is_zero_sum() -> None:
    result = calculate_settlement(1, 0, 0, Winner.LANDLORD, 3, (1, 2))
    assert isinstance(result, Settlement)
    assert result.multiplier == 1
    assert result.unit_score == 1
    assert result.deltas == (2, -1, -1)
    assert result.zero_sum
    assert not result.spring
    assert not result.anti_spring


def test_farmer_win_uses_two_landlord_units() -> None:
    result = calculate_settlement(3, 0, 0, "farmers", 2, (1, 2))
    assert result is not None
    assert result.deltas == (-6, 3, 3)
    assert result.zero_sum


def test_each_bomb_and_rocket_doubles_and_spring_adds_one() -> None:
    # 2炸弹 + 1王炸 + 春天 = 2**4 = 16；底分3时每个农民为48。
    result = calculate_settlement(3, 2, 1, "landlord", 1, (0, 0))
    assert result is not None
    assert result.multiplier == 16
    assert result.unit_score == 48
    assert result.spring
    assert result.deltas == (96, -48, -48)


def test_farmer_anti_spring_adds_one_multiplier() -> None:
    result = calculate_settlement(2, 1, 1, Winner.FARMERS, 1, (2, 0))
    assert result is not None
    assert result.anti_spring
    assert not result.spring
    # 1炸弹 + 1王炸 + 反春天 = 8；u=16。
    assert result.multiplier == 8
    assert result.deltas == (-32, 16, 16)


def test_spring_requires_both_farmers_to_have_zero_plays() -> None:
    result = calculate_settlement(1, 0, 0, Winner.LANDLORD, 1, (0, 1))
    assert result is not None
    assert not result.spring
    assert result.multiplier == 1


def test_anti_spring_requires_landlord_exactly_one_play() -> None:
    two_plays = calculate_settlement(1, 0, 0, Winner.FARMERS, 2, (1, 1))
    zero_plays = calculate_settlement(1, 0, 0, Winner.FARMERS, 0, (1, 1))
    assert two_plays is not None and zero_plays is not None
    assert not two_plays.anti_spring
    assert not zero_plays.anti_spring
    assert two_plays.multiplier == zero_plays.multiplier == 1


def test_spring_and_anti_spring_are_mutually_exclusive() -> None:
    assert calculate_multiplier(0, 0, spring=True, anti_spring=False) == 2
    assert calculate_multiplier(0, 0, spring=False, anti_spring=True) == 2
    with pytest.raises(ValueError, match="不能同时"):
        calculate_multiplier(0, 0, spring=True, anti_spring=True)


def test_aborted_round_has_no_settlement_even_with_invalid_stats() -> None:
    assert calculate_settlement(999, -1, -1, "invalid", -1, (), aborted=True) is None


@pytest.mark.parametrize("base_score", (1, 2, 3))
@pytest.mark.parametrize("bombs", range(5))
@pytest.mark.parametrize("rockets", (0, 1))
@pytest.mark.parametrize("winner", (Winner.LANDLORD, Winner.FARMERS))
def test_score_conservation_for_both_sides_and_all_bid_scores(
    base_score: int, bombs: int, rockets: int, winner: Winner
) -> None:
    result = calculate_settlement(base_score, bombs, rockets, winner, 5, (4, 3))
    assert result is not None
    assert sum(result.deltas) == 0
    assert result.farmer_deltas[0] == result.farmer_deltas[1]
    assert abs(result.landlord_delta) == 2 * abs(result.farmer_deltas[0])
    assert (result.landlord_delta > 0) == (winner is Winner.LANDLORD)
    assert (result.farmer_deltas[0] > 0) == (winner is Winner.FARMERS)
    assert result.multiplier >= 1


def test_single_rocket_is_one_doubling_event() -> None:
    without_rocket = calculate_settlement(3, 0, 0, Winner.LANDLORD, 3, (2, 1))
    with_rocket = calculate_settlement(3, 0, 1, Winner.LANDLORD, 3, (2, 1))
    assert without_rocket is not None and with_rocket is not None
    assert with_rocket.multiplier == 2 * without_rocket.multiplier
    assert with_rocket.landlord_delta == 2 * without_rocket.landlord_delta


def test_settlement_owns_an_immutable_copy_of_statistics() -> None:
    farmer_plays = [0, 0]
    result = calculate_settlement(1, 0, 0, Winner.LANDLORD, 1, farmer_plays)
    assert result is not None
    farmer_plays[0] = 1
    assert result.farmer_plays == (0, 0)
    assert result.spring


@pytest.mark.parametrize("base_score", [0, 4, -1, 1.5, True])
def test_invalid_base_score_is_rejected(base_score: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        calculate_settlement(base_score, 0, 0, Winner.LANDLORD, 1, (0, 0))  # type: ignore[arg-type]


@pytest.mark.parametrize("name,value", [("bombs", -1), ("rockets", -1), ("landlord_plays", -1)])
def test_negative_counts_are_rejected(name: str, value: int) -> None:
    kwargs = {name: value}
    with pytest.raises(ValueError):
        calculate_settlement(
            1,
            kwargs.get("bombs", 0),
            kwargs.get("rockets", 0),
            Winner.LANDLORD,
            kwargs.get("landlord_plays", 1),
            (0, 0),
        )


@pytest.mark.parametrize("value", [True, False, 1.5, "1", None])
def test_non_integer_multiplier_counts_are_rejected(value: object) -> None:
    with pytest.raises(TypeError):
        calculate_multiplier(value, 0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        calculate_multiplier(0, value)  # type: ignore[arg-type]


@pytest.mark.parametrize("event", [0, 1, "true", None])
def test_spring_flags_must_be_boolean(event: object) -> None:
    with pytest.raises(TypeError):
        calculate_multiplier(0, 0, spring=event)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        calculate_multiplier(0, 0, anti_spring=event)  # type: ignore[arg-type]


def test_aborted_flag_must_be_boolean() -> None:
    with pytest.raises(TypeError):
        calculate_settlement(1, 0, 0, Winner.LANDLORD, 1, (0, 0), aborted=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("farmer_plays", [(), (0,), (0, 0, 0), (0, -1), (True, 0), "00"])
def test_farmer_play_counts_must_be_two_non_negative_integers(farmer_plays: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        calculate_settlement(1, 0, 0, Winner.LANDLORD, 1, farmer_plays)  # type: ignore[arg-type]


@pytest.mark.parametrize("winner", ["", "landlordz", "farmerz", 1, None])
def test_unknown_winner_is_rejected(winner: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        calculate_settlement(1, 0, 0, winner, 1, (0, 0))  # type: ignore[arg-type]


def test_public_alias_properties() -> None:
    result = calculate_settlement(2, 0, 0, Winner.LANDLORD, 1, (1, 0))
    assert result is not None
    assert result.landlord_delta == 4
    assert result.farmer_deltas == (-2, -2)
