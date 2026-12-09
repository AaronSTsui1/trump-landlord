"""连接身份绑定的权威房间服务；规则裁判全部委托已验证的core引擎。"""

from __future__ import annotations

import asyncio
import logging
import secrets
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable
from uuid import uuid4

from trump_game.common.identity import IdentityError, normalize_nickname
from trump_game.core.bidding import FirstBidRotation
from trump_game.core.errors import RuleError
from trump_game.core.round import GameRound, RoundPhase
from trump_game.core.rule_config import DEFAULT_RULE_CONFIG, RuleConfig
from trump_game.protocol.messages import Request
from trump_game.storage.scores import ScoreRepository, StorageError

logger = logging.getLogger(__name__)
Emit = Callable[[str, dict[str, Any]], None]


def _json_value(value: Any) -> Any:
    """只投影已选中的数据，绝不序列化完整GameRound到客户端。"""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


@dataclass(slots=True)
class Member:
    session_id: str
    nickname: str
    nickname_key: str
    seat: int
    joined_order: int
    total_score: int
    ready: bool = False


@dataclass(slots=True)
class Room:
    room_id: str
    host_seat: int
    config: RuleConfig = DEFAULT_RULE_CONFIG
    members: list[Member | None] = field(default_factory=lambda: [None, None, None])
    state_version: int = 0
    rotation: FirstBidRotation = field(default_factory=FirstBidRotation)
    game: GameRound | None = None
    round_id: str | None = None
    last_result: dict[str, Any] | None = None
    last_action: dict[str, Any] | None = None

    @property
    def phase(self) -> str:
        return self.game.phase.value if self.game is not None else "lobby"


class RoomService:
    """所有变更在同一服务锁内串行，包含跨房同名积分的刷新。

    emit仅负责将不可变JSON快照排入对应连接的发送队列，不执行网络等待。
    request_id/序号去重由WebSocket传输层负责；这里不接受客户端身份或裁判结果。
    """

    def __init__(
        self,
        repository: ScoreRepository,
        emit: Emit | None = None,
        *,
        config: RuleConfig = DEFAULT_RULE_CONFIG,
    ) -> None:
        self.repository = repository
        self.emit: Emit = emit if emit is not None else lambda _session, _event: None
        self.config = config
        self.rooms: dict[str, Room] = {}
        self.membership: dict[str, tuple[str, int]] = {}
        self._lock = asyncio.Lock()
        self._joined_order = 0

    def has_room(self, room_id: str) -> bool:
        return room_id in self.rooms

    @property
    def member_count(self) -> int:
        return len(self.membership)

    def snapshot(self, session_id: str) -> dict[str, Any] | None:
        location = self.membership.get(session_id)
        if location is None:
            return None
        room_id, seat = location
        room = self.rooms[room_id]
        players = [
            None
            if member is None
            else {
                "seat": member.seat,
                "nickname": member.nickname,
                "avatar_id": member.seat,
                "ready": member.ready,
                "online": True,
                "total_score": member.total_score,
            }
            for member in room.members
        ]
        return _json_value(
            {
                "room_id": room.room_id,
                "state_version": room.state_version,
                "phase": room.phase,
                "host_seat": room.host_seat,
                "you_seat": seat,
                "players": players,
                "round_id": room.round_id,
                "game": asdict(room.game.snapshot_for(seat)) if room.game is not None else None,
                "last_result": room.last_result,
                "last_action": room.last_action,
                "next_first_bid_seat": room.rotation.next_seat,
                "rule_config_id": room.config.rule_config_id,
                "rule_summary": asdict(room.config),
            }
        )

    def _broadcast(self, room: Room) -> None:
        for member in room.members:
            if member is not None:
                self.emit(
                    member.session_id,
                    {"type": "state", "snapshot": self.snapshot(member.session_id)},
                )

    @staticmethod
    def _clear_ready(room: Room) -> None:
        for member in room.members:
            if member is not None:
                member.ready = False

    def _room_for(self, session_id: str) -> tuple[Room, Member]:
        location = self.membership.get(session_id)
        if location is None:
            raise RuleError("NOT_IN_ROOM", "请先创建或加入房间。")
        room_id, seat = location
        room = self.rooms[room_id]
        member = room.members[seat]
        assert member is not None and member.session_id == session_id
        return room, member

    @staticmethod
    def _validate_context(room: Room, request: Request) -> None:
        if request.room_id != room.room_id:
            raise RuleError("ROOM_MISMATCH", "操作的房间与当前连接所在房间不一致。")
        if request.round_id != room.round_id:
            raise RuleError("ROUND_MISMATCH", "该局已经结束或局号不匹配，请同步状态。")
        if request.expected_state_version != room.state_version:
            raise RuleError("STALE_STATE", "牌桌状态已经更新，请同步后重试。")

    @staticmethod
    def _require_lobby(room: Room) -> None:
        if room.game is not None:
            raise RuleError("WRONG_PHASE", "本局进行中，不能执行大厅操作。")

    async def _new_member(self, session_id: str, nickname: str, seat: int) -> Member:
        try:
            display, key = normalize_nickname(nickname)
            total_score = await asyncio.to_thread(self.repository.ensure_player, display)
        except IdentityError as exc:
            raise RuleError("INVALID_NICKNAME", str(exc)) from exc
        except StorageError as exc:
            logger.exception("读取昵称积分失败")
            raise RuleError("STORAGE_ERROR", "无法读取累计积分，请检查服务器存储。") from exc
        self._joined_order += 1
        return Member(session_id, display, key, seat, self._joined_order, total_score)

    async def _create_room(self, session_id: str, request: Request) -> None:
        if request.room_id is not None or request.round_id is not None:
            raise RuleError("INVALID_CONTEXT", "创建房间时不能指定已有房间或局号。")
        if request.expected_state_version is not None:
            raise RuleError("INVALID_CONTEXT", "创建房间时不能指定已有状态版本。")
        member = await self._new_member(session_id, request.payload["nickname"], 0)
        for _ in range(100):
            room_id = f"{secrets.randbelow(1_000_000):06d}"
            if room_id not in self.rooms:
                break
        else:
            raise RuleError("ROOM_CAPACITY", "暂时无法分配房间号，请稍后重试。")
        room = Room(room_id, 0, self.config)
        room.members[0] = member
        room.state_version = 1
        self.rooms[room_id] = room
        self.membership[session_id] = (room_id, 0)
        self._broadcast(room)

    async def _join_room(self, session_id: str, request: Request) -> None:
        room = self.rooms.get(request.room_id or "")
        if room is None:
            raise RuleError("ROOM_NOT_FOUND", "房间号不存在。")
        self._require_lobby(room)
        if request.round_id is not None:
            raise RuleError("ROUND_MISMATCH", "加入房间时不能指定旧局号。")
        if (
            request.expected_state_version is not None
            and request.expected_state_version != room.state_version
        ):
            raise RuleError("STALE_STATE", "房间已经更新，请重新加入。")
        if all(member is not None for member in room.members):
            raise RuleError("ROOM_FULL", "房间已满，最多只能有三名玩家。")
        try:
            _display, key = normalize_nickname(request.payload["nickname"])
        except IdentityError as exc:
            raise RuleError("INVALID_NICKNAME", str(exc)) from exc
        if any(member is not None and member.nickname_key == key for member in room.members):
            raise RuleError("NICKNAME_TAKEN", "房间内昵称已存在，请更换昵称。")
        seat = next(index for index, member in enumerate(room.members) if member is None)
        member = await self._new_member(session_id, request.payload["nickname"], seat)
        room.members[seat] = member
        self.membership[session_id] = (room.room_id, seat)
        self._clear_ready(room)
        room.state_version += 1
        self._broadcast(room)

    def _remove_member(self, room: Room, member: Member) -> None:
        self.membership.pop(member.session_id, None)
        room.members[member.seat] = None
        self._clear_ready(room)
        remaining = [item for item in room.members if item is not None]
        if not remaining:
            self.rooms.pop(room.room_id, None)
            return
        if room.host_seat == member.seat:
            room.host_seat = min(remaining, key=lambda item: item.joined_order).seat
        room.state_version += 1
        self._broadcast(room)

    def _abort_room(self, room: Room, reason: str) -> None:
        if room.game is None:
            return
        aborted = room.game.abort(reason)
        room.last_result = {
            "status": "aborted",
            "round_id": room.round_id,
            "reason": aborted.abort_reason,
        }
        room.last_action = {"action": "aborted", "reason": aborted.abort_reason}
        room.game = None
        room.round_id = None
        self._clear_ready(room)

    async def _finish_round(self, room: Room, candidate: GameRound) -> None:
        assert candidate.phase is RoundPhase.FINISHED
        assert room.round_id is not None
        settlement, deltas = candidate.settlement, candidate.score_deltas
        assert settlement is not None and deltas is not None
        members = [member for member in room.members if member is not None]
        assert len(members) == 3
        nicknames = [member.nickname for member in members]
        round_id = room.round_id

        def persist() -> tuple[tuple[int, ...], bool]:
            # 同一工作线程完成读基线与提交，不阻塞心跳事件循环。
            # 成功后不再读库，避免已提交的局被后续读失败误报中止。
            previous = self.repository.get_scores(nicknames)
            return previous, self.repository.apply_round(round_id, nicknames, deltas)

        try:
            previous_scores, applied = await asyncio.to_thread(persist)
        except StorageError as exc:
            logger.exception("牌局积分提交失败 room_id=%s round_id=%s", room.room_id, room.round_id)
            self._abort_room(room, "服务器积分存储异常，本局中止且不结算。")
            room.state_version += 1
            self._broadcast(room)
            raise RuleError("STORAGE_ERROR", "积分保存失败，本局中止，请检查服务器存储。") from exc

        scores = tuple(
            score + delta if applied else score
            for score, delta in zip(previous_scores, deltas, strict=True)
        )
        by_key = {member.nickname_key: score for member, score in zip(members, scores, strict=True)}
        room.last_action = {"action": "play", "seat": candidate.winner_seat}
        room.last_result = {
            "status": "finished",
            "round_id": room.round_id,
            "winner": settlement.winner.value,
            "winner_seat": candidate.winner_seat,
            "landlord_seat": candidate.landlord_seat,
            "base_score": settlement.base_score,
            "multiplier": settlement.multiplier,
            "bombs": settlement.bombs,
            "rockets": settlement.rockets,
            "spring": settlement.spring,
            "anti_spring": settlement.anti_spring,
            "deltas": list(deltas),
            "total_scores": list(scores),
            "final_play": asdict(candidate.table_pattern)
            if candidate.table_pattern is not None
            else None,
        }
        room.game = None
        room.round_id = None
        self._clear_ready(room)
        # 多房间共享同名积分键时，所有在线投影一起更新，不能留旧累计分。
        changed_rooms: list[Room] = []
        for other_room in self.rooms.values():
            changed = other_room is room
            for member in other_room.members:
                if member is not None and member.nickname_key in by_key:
                    member.total_score = by_key[member.nickname_key]
                    changed = True
            if changed:
                other_room.state_version += 1
                changed_rooms.append(other_room)
        for other_room in changed_rooms:
            self._broadcast(other_room)

    async def handle(self, session_id: str, request: Request) -> dict[str, Any] | None:
        """动作取消不能中断正在落盘的积分事务与其对应状态发布。

        to_thread取消不会终止SQLite工作线程，因此将整个已接收动作保护到完成，
        再向调用方传播取消。服务锁在提交/回滚及状态发布前绝不提前释放。
        """
        task = asyncio.create_task(self._handle(session_id, request))
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
                if not task.done():
                    continue
                # 取得内部异常，避免后台任务错误被遗忘；取消仍优先传回调用方。
                if not task.cancelled():
                    task.exception()
                raise
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError from None
                raise
            if cancelled:
                raise asyncio.CancelledError
            return result

    async def _handle(self, session_id: str, request: Request) -> dict[str, Any] | None:
        """锁内处理；普通同步等待动作完成，传输层心跳可读取已提交投影。"""
        async with self._lock:
            action = request.action
            if action in ("sync", "heartbeat"):
                if session_id in self.membership and request.room_id not in (
                    None,
                    self.membership[session_id][0],
                ):
                    raise RuleError("ROOM_MISMATCH", "不能同步其他房间。")
                return self.snapshot(session_id)
            if action in ("create_room", "join_room"):
                if session_id in self.membership:
                    raise RuleError("ALREADY_IN_ROOM", "当前连接已经在房间中。")
                if action == "create_room":
                    await self._create_room(session_id, request)
                else:
                    await self._join_room(session_id, request)
                return self.snapshot(session_id)

            room, member = self._room_for(session_id)
            self._validate_context(room, request)
            if action == "leave_room":
                self._require_lobby(room)
                self._remove_member(room, member)
                return None
            if action == "ready":
                self._require_lobby(room)
                member.ready = request.payload["ready"]
                room.last_action = {"action": "ready", "seat": member.seat, "ready": member.ready}
            elif action == "start_round":
                self._require_lobby(room)
                if member.seat != room.host_seat:
                    raise RuleError("HOST_ONLY", "只有房主可以开始下一局。")
                if any(item is None for item in room.members):
                    raise RuleError("NEED_THREE_PLAYERS", "必须恰好三名在线玩家才能开始。")
                if not all(item.ready for item in room.members if item is not None):
                    raise RuleError("NOT_ALL_READY", "三名玩家全部准备后才能开始。")
                first_seat, rotation = room.rotation.next_round()
                game = GameRound.new(first_seat, config=room.config)
                room.game, room.rotation = game, rotation
                room.round_id = uuid4().hex
                room.last_result = None
                self._clear_ready(room)
                room.last_action = {"action": "start_round", "first_bid_seat": first_seat}
            elif action in ("bid", "play", "pass"):
                if room.game is None:
                    raise RuleError("WRONG_PHASE", "当前没有进行中的牌局。")
                if action == "bid":
                    candidate = room.game.bid(member.seat, request.payload["score"])
                elif action == "play":
                    candidate = room.game.play_ids(member.seat, request.payload["card_ids"])
                else:
                    candidate = room.game.pass_turn(member.seat)
                if candidate.phase is RoundPhase.FINISHED:
                    await self._finish_round(room, candidate)
                    return self.snapshot(session_id)
                room.last_action = {"action": action, "seat": member.seat}
                if action == "bid":
                    room.last_action["score"] = request.payload["score"]
                room.game = candidate
            else:
                raise RuleError("UNKNOWN_ACTION", "不支持的操作。")
            room.state_version += 1
            self._broadcast(room)
            return self.snapshot(session_id)

    async def disconnect(self, session_id: str, reason: str = "玩家连接断开") -> None:
        """检测到断线即在锁内中止活动局，绝不将断线转换成不要或胜负结算。"""
        async with self._lock:
            if session_id not in self.membership:
                return
            room, member = self._room_for(session_id)
            if room.game is not None:
                self._abort_room(room, reason)
            self._remove_member(room, member)
