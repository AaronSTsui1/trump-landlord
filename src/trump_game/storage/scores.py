"""服务器SQLite累计积分仓库：三方零和、事务更新、局ID幂等。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from threading import RLock
from typing import Sequence

from trump_game.common.identity import normalize_nickname

SQLITE_MIN = -(1 << 63)
SQLITE_MAX = (1 << 63) - 1
SCHEMA_VERSION = 1


class StorageError(RuntimeError):
    """存储不可用或事务失败；不得对客户端发布成功结算。"""


class ScoreRepository:
    """一个服务器持有一个仓库；跨线程串行读写，跨连接以SQLite事务协调。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path) if str(path) != ":memory:" else Path(":memory:")
        self._lock = RLock()
        self._closed = False
        self._connection: sqlite3.Connection | None = None
        try:
            if str(path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(
                str(path), timeout=5, isolation_level=None, check_same_thread=False
            )
            self._connection.execute("PRAGMA busy_timeout = 5000")
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._initialize_schema()
        except (OSError, sqlite3.Error) as exc:
            if self._connection is not None:
                self._connection.close()
            self._closed = True
            raise StorageError("无法打开或初始化积分数据库。") from exc

    def _initialize_schema(self) -> None:
        connection = self._db()
        connection.execute("BEGIN IMMEDIATE")
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise sqlite3.DatabaseError("不支持的积分数据库版本")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS scores ("
                "nickname_key TEXT PRIMARY KEY, display_nickname TEXT NOT NULL, "
                "total_score INTEGER NOT NULL DEFAULT 0 CHECK(typeof(total_score) = 'integer'))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS applied_rounds (round_id TEXT PRIMARY KEY)"
            )
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def _db(self) -> sqlite3.Connection:
        if self._closed or self._connection is None:
            raise StorageError("积分数据库已经关闭。")
        return self._connection

    def ensure_player(self, nickname: str) -> int:
        """新昵称从0开始；规范化同名读取同一行，不覆盖已经累计的分数。"""
        display, key = normalize_nickname(nickname)
        with self._lock:
            connection = self._db()
            try:
                connection.execute(
                    "INSERT INTO scores(nickname_key, display_nickname, total_score) "
                    "VALUES (?, ?, 0) ON CONFLICT(nickname_key) DO NOTHING",
                    (key, display),
                )
                return self._read_score(connection, key)
            except (sqlite3.Error, OverflowError) as exc:
                raise StorageError("无法创建或读取昵称积分。") from exc

    @staticmethod
    def _read_score(connection: sqlite3.Connection, key: str) -> int:
        row = connection.execute(
            "SELECT total_score FROM scores WHERE nickname_key = ?", (key,)
        ).fetchone()
        # 未入座过的昵称逻辑上为0；读分不产生永久账号或额外资料。
        if row is None:
            return 0
        if type(row[0]) is not int or not SQLITE_MIN <= row[0] <= SQLITE_MAX:
            raise StorageError("积分数据库包含无效分数。")
        return row[0]

    def get_score(self, nickname: str) -> int:
        """读取一个昵称的累计分，未知昵称返回0。"""
        return self.get_scores((nickname,))[0]

    def get_scores(self, nicknames: Sequence[str]) -> tuple[int, ...]:
        """在同一读事务中读取快照，避免三方分数跨越一次结算提交。"""
        if isinstance(nicknames, (str, bytes)):
            raise ValueError("昵称必须是序列。")
        keys = tuple(normalize_nickname(nickname)[1] for nickname in nicknames)
        with self._lock:
            connection = self._db()
            try:
                connection.execute("BEGIN")
                result = tuple(self._read_score(connection, key) for key in keys)
                connection.commit()
                return result
            except (sqlite3.Error, OverflowError, StorageError) as exc:
                connection.rollback()
                raise StorageError("无法读取累计积分。") from exc

    def apply_round(self, round_id: str, nicknames: Sequence[str], deltas: Sequence[int]) -> bool:
        """原子提交三人分差和去重标记；已提交局返回False且完全不改分。"""
        if not isinstance(round_id, str) or not round_id.strip() or len(round_id) > 64:
            raise ValueError("牌局ID必须是1～64字符的非空字符串。")
        if isinstance(nicknames, (str, bytes)) or isinstance(deltas, (str, bytes)):
            raise ValueError("结算必须提供三名昵称和对应分差。")
        names = tuple(normalize_nickname(nickname) for nickname in nicknames)
        changes = tuple(deltas)
        if len(names) != 3 or len(changes) != 3 or len({key for _, key in names}) != 3:
            raise ValueError("结算必须恰好包含三个不同昵称。")
        if any(
            type(delta) is not int or not SQLITE_MIN <= delta <= SQLITE_MAX for delta in changes
        ):
            raise ValueError("分差必须是SQLite支持范围内的整数。")
        if sum(changes) != 0:
            raise ValueError("三名玩家的积分变化必须严格零和。")
        with self._lock:
            connection = self._db()
            try:
                # 获取写锁后再检查去重与当前积分，跨房间/仓库实例不会丢失更新。
                connection.execute("BEGIN IMMEDIATE")
                if connection.execute(
                    "SELECT 1 FROM applied_rounds WHERE round_id = ?", (round_id,)
                ).fetchone():
                    connection.rollback()
                    return False
                for (display, key), delta in zip(names, changes, strict=True):
                    current = self._read_score(connection, key)
                    if not SQLITE_MIN <= current + delta <= SQLITE_MAX:
                        raise StorageError("累计积分超过SQLite整数范围，整局结算已回滚。")
                    connection.execute(
                        "INSERT INTO scores(nickname_key, display_nickname, total_score) "
                        "VALUES (?, ?, ?) ON CONFLICT(nickname_key) DO UPDATE SET "
                        "total_score = scores.total_score + excluded.total_score",
                        (key, display, delta),
                    )
                connection.execute("INSERT INTO applied_rounds(round_id) VALUES (?)", (round_id,))
                connection.commit()
                return True
            except (sqlite3.Error, OverflowError, StorageError) as exc:
                connection.rollback()
                raise StorageError("积分结算事务失败，已全部回滚。") from exc

    def close(self) -> None:
        """结束仓库生命周期；多次关闭安全。"""
        with self._lock:
            if not self._closed and self._connection is not None:
                self._connection.close()
            self._closed = True

    def __enter__(self) -> ScoreRepository:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
