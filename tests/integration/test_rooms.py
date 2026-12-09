"""真实SQLite与权威房间服务集成；不包含产品玩家策略或机器人。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from trump_game.core.errors import RuleError
from trump_game.protocol.messages import parse_request
from trump_game.server.rooms import RoomService
from trump_game.storage.scores import ScoreRepository

pytestmark = pytest.mark.integration


@pytest.fixture
def service(tmp_path: Path) -> RoomService:
    repository = ScoreRepository(tmp_path / "scores.sqlite3")
    return RoomService(repository)


async def send(
    service: RoomService,
    session: str,
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    room_id: str | None = None,
    version: int | None = None,
    round_id: str | None = None,
    use_current: bool = True,
) -> dict[str, Any] | None:
    snapshot = service.snapshot(session)
    if snapshot is not None and use_current:
        room_id = snapshot["room_id"]
        round_id = snapshot["round_id"]
        version = snapshot["state_version"]
    request = parse_request(
        {
            "protocol_version": 1,
            "request_id": uuid4().hex,
            "client_seq": 1,
            "room_id": room_id,
            "round_id": round_id,
            "expected_state_version": version,
            "action": action,
            "payload": payload or {},
        }
    )
    return await service.handle(session, request)


async def three_members(service: RoomService) -> tuple[str, str, str]:
    sessions = ("connection-one", "connection-two", "connection-three")
    created = await send(service, sessions[0], "create_room", {"nickname": "玩家甲"})
    assert created is not None
    for session, nickname in zip(sessions[1:], ("玩家乙", "玩家丙"), strict=True):
        await send(
            service, session, "join_room", {"nickname": nickname}, room_id=created["room_id"]
        )
    return sessions


async def start(service: RoomService, sessions: tuple[str, str, str]) -> None:
    for session in sessions:
        await send(service, session, "ready", {"ready": True})
    await send(service, sessions[0], "start_round")


async def bidding_done(service: RoomService, sessions: tuple[str, str, str]) -> int:
    snapshot = service.snapshot(sessions[0])
    assert snapshot is not None
    first = snapshot["game"]["current_seat"]
    await send(service, sessions[first], "bid", {"score": 3})
    return first


async def finish_landlord_spring(
    service: RoomService, sessions: tuple[str, str, str]
) -> dict[str, Any]:
    """脚本化测试动作，从本人的真实洗牌结果逐张提交，其余测试连接按序不要。"""
    landlord = await bidding_done(service, sessions)
    initial = service.snapshot(sessions[landlord])
    assert initial is not None
    own_ids = [card["card_id"] for card in initial["game"]["hand"]]
    for index, card_id in enumerate(own_ids):
        await send(service, sessions[landlord], "play", {"card_ids": [card_id]})
        if index != len(own_ids) - 1:
            await send(service, sessions[(landlord + 1) % 3], "pass")
            await send(service, sessions[(landlord + 2) % 3], "pass")
    result = service.snapshot(sessions[landlord])
    assert result is not None
    return result


async def test_room_seats_host_readiness_and_capacity(service: RoomService) -> None:
    created = await send(service, "a", "create_room", {"nickname": "玩家甲"})
    assert created is not None
    assert len(created["room_id"]) == 6 and created["room_id"].isdigit()
    assert created["you_seat"] == created["host_seat"] == 0
    assert created["players"][0]["total_score"] == 0
    with pytest.raises(RuleError) as error:
        await send(service, "a", "start_round")
    assert error.value.code == "NEED_THREE_PLAYERS"
    with pytest.raises(RuleError) as error:
        await send(service, "a", "create_room", {"nickname": "其他昵称"})
    assert error.value.code == "ALREADY_IN_ROOM"
    for session, nickname in (("b", "玩家乙"), ("c", "玩家丙")):
        joined = await send(
            service, session, "join_room", {"nickname": nickname}, room_id=created["room_id"]
        )
        assert joined is not None
    assert [service.snapshot(session)["you_seat"] for session in ("a", "b", "c")] == [0, 1, 2]
    with pytest.raises(RuleError) as error:
        await send(service, "d", "join_room", {"nickname": "玩家丁"}, room_id=created["room_id"])
    assert error.value.code == "ROOM_FULL"
    with pytest.raises(RuleError) as error:
        await send(service, "b", "start_round")
    assert error.value.code == "HOST_ONLY"
    with pytest.raises(RuleError) as error:
        await send(service, "a", "start_round")
    assert error.value.code == "NOT_ALL_READY"
    await start(service, ("a", "b", "c"))
    assert service.snapshot("a")["phase"] == "bidding"
    assert not any(member["ready"] for member in service.snapshot("a")["players"])


async def test_nickname_normalization_and_one_connection_one_room(service: RoomService) -> None:
    created = await send(service, "a", "create_room", {"nickname": "  Alice  "})
    assert created is not None
    assert created["players"][0]["nickname"] == "Alice"
    with pytest.raises(RuleError) as error:
        await send(service, "b", "join_room", {"nickname": "ALICE"}, room_id=created["room_id"])
    assert error.value.code == "NICKNAME_TAKEN"
    joined = await send(
        service, "b", "join_room", {"nickname": "玩家乙"}, room_id=created["room_id"]
    )
    assert joined is not None
    with pytest.raises(RuleError):
        await send(service, "b", "join_room", {"nickname": "玩家丙"}, room_id=created["room_id"])


async def test_context_validation_rejects_stale_cross_room_and_cross_round(
    service: RoomService,
) -> None:
    sessions = await three_members(service)
    snapshot = service.snapshot(sessions[0])
    assert snapshot is not None
    for room_id, round_id, version, expected in (
        (
            "999999" if snapshot["room_id"] != "999999" else "888888",
            None,
            snapshot["state_version"],
            "ROOM_MISMATCH",
        ),
        (snapshot["room_id"], "old-round", snapshot["state_version"], "ROUND_MISMATCH"),
        (snapshot["room_id"], None, snapshot["state_version"] - 1, "STALE_STATE"),
    ):
        with pytest.raises(RuleError) as error:
            await send(
                service,
                sessions[0],
                "ready",
                {"ready": True},
                room_id=room_id,
                round_id=round_id,
                version=version,
                use_current=False,
            )
        assert error.value.code == expected
        assert service.snapshot(sessions[0]) == snapshot
    assert (
        await send(
            service,
            sessions[0],
            "sync",
            room_id=snapshot["room_id"],
            round_id="old-round",
            version=0,
            use_current=False,
        )
        == snapshot
    )


async def test_private_snapshot_and_public_state_sync(service: RoomService) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    service.emit = lambda session_id, event: events.append((session_id, event))
    sessions = await three_members(service)
    await start(service, sessions)
    snapshots = [service.snapshot(session) for session in sessions]
    own_sets = [set(card["card_id"] for card in snap["game"]["hand"]) for snap in snapshots]
    assert all(len(cards) == 17 for cards in own_sets)
    assert not own_sets[0] & own_sets[1] and not own_sets[1] & own_sets[2]
    assert all(snapshot["game"]["bottom"] == [] for snapshot in snapshots)
    assert all(
        "hands" not in snapshot["game"] and "played_by" not in snapshot["game"]
        for snapshot in snapshots
    )
    assert len(set.union(*own_sets)) == 51
    first = await bidding_done(service, sessions)
    snapshots = [service.snapshot(session) for session in sessions]
    assert all(len(snap["game"]["bottom"]) == 3 for snap in snapshots)
    assert all(snap["game"]["bottom"] == snapshots[0]["game"]["bottom"] for snap in snapshots)
    assert len(snapshots[first]["game"]["hand"]) == 20
    assert len({snap["state_version"] for snap in snapshots}) == 1
    latest = {session: event for session, event in events[-3:]}
    assert set(latest) == set(sessions)
    for session in sessions:
        assert latest[session] == {"type": "state", "snapshot": service.snapshot(session)}
        json.dumps(latest[session], ensure_ascii=False)


async def test_authoritative_turn_ownership_and_two_passes(service: RoomService) -> None:
    sessions = await three_members(service)
    await start(service, sessions)
    landlord = await bidding_done(service, sessions)
    initial = service.snapshot(sessions[landlord])
    card_id = initial["game"]["hand"][0]["card_id"]
    with pytest.raises(RuleError) as error:
        await send(service, sessions[landlord], "pass")
    assert error.value.code == "CANNOT_PASS"
    with pytest.raises(RuleError) as error:
        await send(service, sessions[(landlord + 1) % 3], "play", {"card_ids": [card_id]})
    assert error.value.code == "NOT_YOUR_TURN"
    assert service.snapshot(sessions[landlord]) == initial
    await send(service, sessions[landlord], "play", {"card_ids": [card_id]})
    with pytest.raises(RuleError) as error:
        await send(service, sessions[(landlord + 1) % 3], "play", {"card_ids": [card_id]})
    assert error.value.code == "CARD_NOT_OWNED"
    await send(service, sessions[(landlord + 1) % 3], "pass")
    await send(service, sessions[(landlord + 2) % 3], "pass")
    snapshot = service.snapshot(sessions[landlord])
    assert snapshot["game"]["current_seat"] == landlord
    assert snapshot["game"]["table_pattern"] is None


async def test_normal_end_scores_persist_and_next_round_rotates(service: RoomService) -> None:
    sessions = await three_members(service)
    await start(service, sessions)
    before = service.snapshot(sessions[0])
    first = before["game"]["first_bid_seat"]
    round_id = before["round_id"]
    finished = await finish_landlord_spring(service, sessions)
    assert finished["phase"] == "lobby" and finished["round_id"] is None
    result = finished["last_result"]
    assert result["status"] == "finished" and result["round_id"] == round_id
    assert result["spring"] and not result["anti_spring"]
    assert sorted(result["deltas"]) == [-6, -6, 12] and sum(result["deltas"]) == 0
    assert [member["total_score"] for member in finished["players"]] == result["deltas"]
    assert service.repository.get_scores(["玩家甲", "玩家乙", "玩家丙"]) == tuple(result["deltas"])
    assert all(service.snapshot(session)["last_result"] == result for session in sessions)
    assert all(not member["ready"] for member in finished["players"])
    assert finished["next_first_bid_seat"] == (first + 1) % 3
    with pytest.raises(RuleError) as error:
        await send(service, sessions[0], "start_round")
    assert error.value.code == "NOT_ALL_READY"
    await start(service, sessions)
    next_round = service.snapshot(sessions[0])
    assert next_round["round_id"] != round_id
    assert next_round["game"]["first_bid_seat"] == (first + 1) % 3
    assert next_round["game"]["hand_counts"] == [17, 17, 17]
    assert next_round["last_result"] is None


@pytest.mark.parametrize("during_play", (False, True))
async def test_disconnect_aborts_without_score_and_host_transfers(
    service: RoomService, during_play: bool
) -> None:
    sessions = await three_members(service)
    await start(service, sessions)
    if during_play:
        await bidding_done(service, sessions)
    previous = service.snapshot(sessions[0])
    await service.disconnect(sessions[0], "玩家连接中断")
    after = service.snapshot(sessions[1])
    assert service.snapshot(sessions[0]) is None
    assert after["phase"] == "lobby" and after["game"] is None and after["round_id"] is None
    assert after["last_result"] == {
        "status": "aborted",
        "round_id": previous["round_id"],
        "reason": "玩家连接中断",
    }
    assert after["players"][0] is None and after["host_seat"] == 1
    assert after["players"][1]["seat"] == 1 and after["players"][2]["seat"] == 2
    assert service.repository.get_scores(["玩家甲", "玩家乙", "玩家丙"]) == (0, 0, 0)
    assert after["next_first_bid_seat"] == (previous["game"]["first_bid_seat"] + 1) % 3
    with pytest.raises(RuleError):
        await send(service, sessions[1], "pass")
    await service.disconnect(sessions[0], "重复断线")
    assert service.snapshot(sessions[1]) == after


async def test_active_leave_forbidden_lobby_leave_clears_ready_and_reuses_empty_seat(
    service: RoomService,
) -> None:
    sessions = await three_members(service)
    await start(service, sessions)
    with pytest.raises(RuleError) as error:
        await send(service, sessions[0], "leave_room")
    assert error.value.code == "WRONG_PHASE"
    await service.disconnect(sessions[1])
    await send(service, sessions[0], "ready", {"ready": True})
    room_id = service.snapshot(sessions[0])["room_id"]
    joined = await send(
        service, "new-connection", "join_room", {"nickname": "新玩家"}, room_id=room_id
    )
    assert joined["you_seat"] == 1
    assert all(not member["ready"] for member in joined["players"])
    for session in (sessions[0], sessions[2], "new-connection"):
        await send(service, session, "leave_room")
    assert not service.has_room(room_id) and service.member_count == 0


async def test_cross_room_same_nickname_receives_updated_cumulative_score(
    service: RoomService,
) -> None:
    sessions = await three_members(service)
    other = await send(service, "other-room", "create_room", {"nickname": "玩家甲"})
    assert other["players"][0]["total_score"] == 0
    await start(service, sessions)
    finished = await finish_landlord_spring(service, sessions)
    expected = finished["players"][0]["total_score"]
    refreshed = service.snapshot("other-room")
    assert refreshed["players"][0]["total_score"] == expected
    assert refreshed["state_version"] > other["state_version"]


async def test_database_failure_rolls_back_and_aborts_without_success(tmp_path: Path) -> None:
    path = tmp_path / "fault.sqlite3"
    service = RoomService(ScoreRepository(path))
    sessions = await three_members(service)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TRIGGER reject_score BEFORE UPDATE ON scores BEGIN SELECT RAISE(ABORT, 'storage test fault'); END"
        )
    await start(service, sessions)
    with pytest.raises(RuleError) as error:
        await finish_landlord_spring(service, sessions)
    assert error.value.code == "STORAGE_ERROR"
    snapshot = service.snapshot(sessions[0])
    assert snapshot["phase"] == "lobby"
    assert snapshot["last_result"]["status"] == "aborted"
    assert "deltas" not in snapshot["last_result"]
    assert service.repository.get_scores(["玩家甲", "玩家乙", "玩家丙"]) == (0, 0, 0)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM applied_rounds").fetchone() == (0,)


async def test_concurrent_joins_never_overfill_room(service: RoomService) -> None:
    created = await send(service, "host", "create_room", {"nickname": "并发房主"})
    assert created is not None
    attempts = await asyncio.gather(
        *(
            send(
                service,
                f"candidate-{index}",
                "join_room",
                {"nickname": f"玩家{index}"},
                room_id=created["room_id"],
            )
            for index in range(8)
        ),
        return_exceptions=True,
    )
    accepted = [attempt for attempt in attempts if isinstance(attempt, dict)]
    failures = [attempt for attempt in attempts if isinstance(attempt, RuleError)]
    assert len(accepted) == 2 and len(failures) == 6
    assert all(error.code == "ROOM_FULL" for error in failures)
    assert service.member_count == 3
    assert [member["seat"] for member in service.snapshot("host")["players"]] == [0, 1, 2]


async def test_failed_join_does_not_clear_existing_ready_or_create_member(
    service: RoomService,
) -> None:
    created = await send(service, "host", "create_room", {"nickname": "唯一房主"})
    assert created is not None
    await send(service, "host", "ready", {"ready": True})
    before = service.snapshot("host")
    with pytest.raises(RuleError) as error:
        await send(
            service, "rejected", "join_room", {"nickname": "唯一房主"}, room_id=created["room_id"]
        )
    assert error.value.code == "NICKNAME_TAKEN"
    assert service.snapshot("host") == before
    assert service.snapshot("rejected") is None


@pytest.mark.parametrize("storage_fails", (False, True))
async def test_cancelled_settlement_finishes_storage_before_unlock_and_event_loop_stays_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, storage_fails: bool
) -> None:
    """外部真实SQLite写锁+取消请求，不能产生后台落分却向玩家发布中止。"""
    path = tmp_path / "blocked.sqlite3"
    repository = ScoreRepository(path)
    service = RoomService(repository)
    sessions = await three_members(service)
    await start(service, sessions)
    landlord = await bidding_done(service, sessions)
    own_ids = [card["card_id"] for card in service.snapshot(sessions[landlord])["game"]["hand"]]
    for card_id in own_ids[:-1]:
        await send(service, sessions[landlord], "play", {"card_ids": [card_id]})
        await send(service, sessions[(landlord + 1) % 3], "pass")
        await send(service, sessions[(landlord + 2) % 3], "pass")
    before = service.snapshot(sessions[0])
    reached_storage = threading.Event()
    original = repository.apply_round

    def observe_storage(round_id, nicknames, deltas):
        reached_storage.set()
        return original(round_id, nicknames, deltas)

    monkeypatch.setattr(repository, "apply_round", observe_storage)
    blocker = sqlite3.connect(path)
    if storage_fails:
        blocker.execute(
            "CREATE TRIGGER reject_score BEFORE UPDATE ON scores "
            "BEGIN SELECT RAISE(ABORT, 'storage test fault'); END"
        )
        blocker.commit()
    blocker.execute("BEGIN IMMEDIATE")
    pending = asyncio.create_task(
        send(service, sessions[landlord], "play", {"card_ids": [own_ids[-1]]})
    )
    try:
        assert await asyncio.wait_for(asyncio.to_thread(reached_storage.wait, 2), 3)
        assert not pending.done()
        assert service.snapshot(sessions[0]) == before
        # 等锁只阻塞工作线程；事件循环的其他任务（例如网络心跳）必须继续执行。
        ticked = asyncio.Event()
        asyncio.get_running_loop().call_later(0.01, ticked.set)
        await asyncio.wait_for(ticked.wait(), 0.5)
        pending.cancel()
        await asyncio.sleep(0)
        pending.cancel()
        await asyncio.sleep(0)
        assert not pending.done()
        # 断线必须等已进锁的结算完成，不能抢先把一局判成中止又由后台线程扣分。
        disconnect = asyncio.create_task(service.disconnect(sessions[landlord], "等待结算时断线"))
        await asyncio.sleep(0)
        assert not disconnect.done()
        blocker.rollback()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 3)
        await asyncio.wait_for(disconnect, 3)
    finally:
        blocker.rollback()
        blocker.close()
    survivor = sessions[(landlord + 1) % 3]
    snapshot = service.snapshot(survivor)
    assert snapshot["phase"] == "lobby"
    assert snapshot["players"][landlord] is None
    stored = repository.get_scores(["玩家甲", "玩家乙", "玩家丙"])
    if storage_fails:
        assert snapshot["last_result"]["status"] == "aborted"
        assert stored == (0, 0, 0)
    else:
        assert snapshot["last_result"]["status"] == "finished"
        assert stored[landlord] == 12 and sum(stored) == 0
        assert sorted(stored) == [-6, -6, 12]
