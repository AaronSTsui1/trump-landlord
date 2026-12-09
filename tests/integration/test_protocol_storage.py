"""协议输入、昵称身份与真实SQLite事务验证；不创建产品模拟玩家。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from trump_game.common.identity import IdentityError, normalize_nickname
from trump_game.protocol.messages import Request, parse_request
from trump_game.storage.scores import SQLITE_MAX, ScoreRepository, StorageError

pytestmark = pytest.mark.integration
NAMES = ("地主甲", "农民乙", "农民丙")


def message(action: str = "sync", payload: dict | None = None, **changes: object) -> dict:
    """构造正常信封，拒绝路径每次只修改明确的一项。"""
    result = {
        "protocol_version": 1,
        "request_id": "test-request",
        "client_seq": 1,
        "room_id": "008126",
        "round_id": "round-one",
        "expected_state_version": 0,
        "action": action,
        "payload": {} if payload is None else payload,
    }
    result.update(changes)
    return result


@pytest.mark.parametrize(
    ("action", "payload"),
    [
        ("create_room", {"nickname": " 房主甲 "}),
        ("join_room", {"nickname": "农民乙"}),
        ("ready", {"ready": True}),
        ("start_round", {}),
        ("bid", {"score": 3}),
        ("play", {"card_ids": ["S3", "H3"]}),
        ("pass", {}),
        ("leave_room", {}),
        ("sync", {}),
        ("heartbeat", {}),
    ],
)
def test_all_actions_parse_strict_payload_to_dict(action: str, payload: dict) -> None:
    parsed = parse_request(message(action, payload))
    assert isinstance(parsed, Request)
    assert parsed.action == action
    assert type(parsed.payload) is dict
    assert parsed.client_seq == 1
    if action == "create_room":
        assert parsed.payload == {"nickname": "房主甲"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("protocol_version", True),
        ("protocol_version", 1.0),
        ("protocol_version", "1"),
        ("protocol_version", 2),
        ("client_seq", True),
        ("client_seq", 1.0),
        ("client_seq", "1"),
        ("client_seq", 0),
        ("client_seq", -1),
        ("client_seq", 1 << 64),
        ("request_id", ""),
        ("request_id", " " * 3),
        ("request_id", "a" * 65),
        ("request_id", "line\nbreak"),
        ("request_id", 123),
        ("room_id", "12345"),
        ("room_id", "１２３４５６"),
        ("room_id", 123456),
        ("round_id", ""),
        ("round_id", 1),
        ("expected_state_version", True),
        ("expected_state_version", -1),
        ("expected_state_version", "0"),
        ("action", "set_score"),
        ("payload", []),
    ],
)
def test_bad_envelope_fields_rejected(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        parse_request(message(**{field: value}))


@pytest.mark.parametrize("field", ["seat", "session_id", "winner", "multiplier", "score"])
def test_authority_fields_in_envelope_rejected(field: str) -> None:
    with pytest.raises(ValidationError):
        parse_request(message(**{field: 0}))


@pytest.mark.parametrize(
    ("action", "payload"),
    [
        ("create_room", {"nickname": "甲"}),
        ("create_room", {"nickname": "昵称", "avatar": "upload.png"}),
        ("join_room", {"nickname": "昵称", "seat": 2}),
        ("ready", {"ready": 1}),
        ("ready", {"ready": "true"}),
        ("bid", {"score": True}),
        ("bid", {"score": 1.0}),
        ("bid", {"score": -1}),
        ("bid", {"score": 4}),
        ("play", {"card_ids": []}),
        ("play", {"card_ids": ["S3", "S3"]}),
        ("play", {"card_ids": ["S3"] * 21}),
        ("play", {"card_ids": [3]}),
        ("play", {"card_ids": "S3"}),
        ("play", {"card_ids": ["S3"], "winner": "landlord"}),
        ("pass", {"seat": 1}),
        ("sync", {"scores": [100, 0, 0]}),
        ("heartbeat", {"session_id": "another-player"}),
    ],
)
def test_invalid_action_payload_rejected(action: str, payload: dict) -> None:
    with pytest.raises(ValidationError):
        parse_request(message(action, payload))


@pytest.mark.parametrize("raw", [None, [], 1, "{}", {"action": "sync"}])
def test_non_object_or_missing_envelope_rejected(raw: object) -> None:
    with pytest.raises(ValidationError):
        parse_request(raw)


def test_optional_context_null_and_leading_zero_room_number() -> None:
    parsed = parse_request(message(room_id="000001", round_id=None, expected_state_version=None))
    assert parsed.room_id == "000001" and parsed.round_id is None
    assert parse_request(message(room_id=None)).room_id is None


def test_nickname_canonicalization_and_limits() -> None:
    assert normalize_nickname("  Alice ") == ("Alice", "alice")
    assert normalize_nickname("e\u0301甲") == ("é甲", "é甲")
    assert normalize_nickname("Ａ甲") != normalize_nickname("A甲")  # NFC不是NFKC。
    assert normalize_nickname("ab")[0] == "ab"
    assert normalize_nickname("中" * 12)[0] == "中" * 12
    assert normalize_nickname("玩家 甲")[0] == "玩家 甲"


@pytest.mark.parametrize(
    "value",
    [None, 1, "", " ", "甲", "中" * 13, "甲\n乙", "甲\t乙", "甲\x00乙", "\n甲乙", "甲\u200b乙"],
)
def test_nickname_invalid_length_control_or_type(value: object) -> None:
    with pytest.raises(IdentityError):
        normalize_nickname(value)


def test_sqlite_initial_zero_same_normalized_nickname_and_restart(tmp_path: Path) -> None:
    path = tmp_path / "中文 路径" / "scores.sqlite3"
    with ScoreRepository(path) as repository:
        assert repository.get_score("Unknown") == 0
        assert repository.ensure_player(" Alice ") == 0
        assert repository.ensure_player("ALICE") == 0
        assert repository.apply_round("round-one", ("Alice", "Bob", "Charlie"), (4, -2, -2))
        assert repository.get_scores(("alice", "BOB", "charlie")) == (4, -2, -2)
    with ScoreRepository(path) as reopened:
        assert reopened.ensure_player("ALICE") == 4
        assert reopened.get_scores(("Alice", "Bob", "Charlie")) == (4, -2, -2)
        assert not reopened.apply_round("round-one", ("Alice", "Bob", "Charlie"), (4, -2, -2))
        assert reopened.get_score("Alice") == 4
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM applied_rounds").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM scores").fetchone() == (3,)
        assert connection.execute("SELECT sum(total_score) FROM scores").fetchone() == (0,)


def test_nickname_sql_injection_is_only_data(tmp_path: Path) -> None:
    with ScoreRepository(tmp_path / "scores.sqlite3") as repository:
        name = "x');DROP--"
        assert repository.ensure_player(name) == 0
        assert repository.apply_round("SQL';--", (name, "农民乙", "农民丙"), (2, -1, -1))
        assert repository.get_score(name) == 2
        assert repository.get_scores(NAMES) == (0, -1, -1)


@pytest.mark.parametrize(
    ("round_id", "names", "deltas"),
    [
        ("", NAMES, (2, -1, -1)),
        ("r" * 65, NAMES, (2, -1, -1)),
        ("round", NAMES[:2], (1, -1)),
        ("round", ("Alice", "ALICE", "Charlie"), (2, -1, -1)),
        ("round", NAMES, (2, -1, 0)),
        ("round", NAMES, (True, 0, -1)),
        ("round", NAMES, (2.0, -1, -1)),
        ("round", NAMES, (1 << 63, -(1 << 62), -(1 << 62))),
    ],
)
def test_invalid_settlement_never_changes_database(
    tmp_path: Path, round_id: str, names: tuple, deltas: tuple
) -> None:
    with ScoreRepository(tmp_path / "scores.sqlite3") as repository:
        for name in NAMES:
            repository.ensure_player(name)
        with pytest.raises(ValueError):
            repository.apply_round(round_id, names, deltas)
        assert repository.get_scores(NAMES) == (0, 0, 0)


def test_transaction_error_rolls_back_every_player_and_dedup_marker(tmp_path: Path) -> None:
    path = tmp_path / "scores.sqlite3"
    with ScoreRepository(path) as repository:
        for name in NAMES:
            repository.ensure_player(name)
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TRIGGER reject_second_update BEFORE UPDATE ON scores "
                "WHEN OLD.nickname_key = '农民乙' BEGIN SELECT RAISE(ABORT, 'fault'); END"
            )
        with pytest.raises(StorageError):
            repository.apply_round("rollback-round", NAMES, (4, -2, -2))
        assert repository.get_scores(NAMES) == (0, 0, 0)
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT count(*) FROM applied_rounds").fetchone() == (0,)
            connection.execute("DROP TRIGGER reject_second_update")
        assert repository.apply_round("rollback-round", NAMES, (4, -2, -2))
        assert repository.get_scores(NAMES) == (4, -2, -2)


def test_cumulative_overflow_rolls_back_all_players(tmp_path: Path) -> None:
    path = tmp_path / "scores.sqlite3"
    with ScoreRepository(path) as repository:
        for name in NAMES:
            repository.ensure_player(name)
        with sqlite3.connect(path) as connection:
            connection.execute(
                "UPDATE scores SET total_score = ? WHERE nickname_key = ?", (SQLITE_MAX, NAMES[0])
            )
        with pytest.raises(StorageError):
            repository.apply_round("overflow", NAMES, (2, -1, -1))
        assert repository.get_scores(NAMES) == (SQLITE_MAX, 0, 0)
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT count(*) FROM applied_rounds").fetchone() == (0,)


def test_multiple_instances_add_deltas_without_lost_updates_and_dedup(tmp_path: Path) -> None:
    path = tmp_path / "scores.sqlite3"
    with ScoreRepository(path) as first, ScoreRepository(path) as second:

        def submit(index: int) -> bool:
            repo = first if index % 2 == 0 else second
            return repo.apply_round(f"concurrent-{index % 20}", NAMES, (2, -1, -1))

        with ThreadPoolExecutor(max_workers=4) as pool:
            accepted = list(pool.map(submit, range(80)))
        assert sum(accepted) == 20
        assert first.get_scores(NAMES) == (40, -20, -20)
        assert second.get_scores(NAMES) == (40, -20, -20)


def test_unsupported_schema_and_invalid_database_fail_closed(tmp_path: Path) -> None:
    future = tmp_path / "future.sqlite3"
    with sqlite3.connect(future) as connection:
        connection.execute("PRAGMA user_version = 2")
    with pytest.raises(StorageError):
        ScoreRepository(future)
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")
    with pytest.raises(StorageError):
        ScoreRepository(corrupt)
    with pytest.raises(StorageError):
        ScoreRepository(tmp_path)  # 目录不能冒充数据库文件。


def test_repository_close_idempotent_and_closed_operations_fail() -> None:
    repository = ScoreRepository(":memory:")
    repository.ensure_player("房主甲")
    repository.close()
    repository.close()
    for action in (
        lambda: repository.ensure_player("房主甲"),
        lambda: repository.get_score("房主甲"),
        lambda: repository.apply_round("closed", NAMES, (2, -1, -1)),
    ):
        with pytest.raises(StorageError):
            action()
