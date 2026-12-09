"""版本1客户端操作信封与严格负载校验；不信任客户端提供的裁判结果。"""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from trump_game.common.identity import normalize_nickname

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 16 * 1024
MAX_SEQUENCE = (1 << 63) - 1

Action = Literal[
    "create_room",
    "join_room",
    "ready",
    "start_round",
    "bid",
    "play",
    "pass",
    "leave_room",
    "sync",
    "heartbeat",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class EmptyPayload(StrictModel):
    """无参数动作不能夹带座位、胜负、分数等权威字段。"""


class NicknamePayload(StrictModel):
    nickname: str

    @field_validator("nickname")
    @classmethod
    def valid_nickname(cls, value: str) -> str:
        return normalize_nickname(value)[0]


class ReadyPayload(StrictModel):
    ready: StrictBool


class BidPayload(StrictModel):
    score: int = Field(ge=0, le=3)


class PlayPayload(StrictModel):
    card_ids: list[str] = Field(min_length=1, max_length=20)

    @field_validator("card_ids")
    @classmethod
    def valid_card_ids(cls, value: list[str]) -> list[str]:
        if any(not card_id or len(card_id) > 16 for card_id in value):
            raise ValueError("每张牌必须使用有效的实体ID。")
        if len(set(value)) != len(value):
            raise ValueError("同一张牌不能重复提交。")
        return value


PAYLOAD_MODELS: dict[str, type[StrictModel]] = {
    "create_room": NicknamePayload,
    "join_room": NicknamePayload,
    "ready": ReadyPayload,
    "start_round": EmptyPayload,
    "bid": BidPayload,
    "play": PlayPayload,
    "pass": EmptyPayload,
    "leave_room": EmptyPayload,
    "sync": EmptyPayload,
    "heartbeat": EmptyPayload,
}


class Request(StrictModel):
    """连接身份由服务端绑定；信封里没有可更改操作者的seat/session字段。"""

    protocol_version: Literal[1]
    request_id: str = Field(min_length=1, max_length=64)
    client_seq: int = Field(ge=1, le=MAX_SEQUENCE)
    room_id: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    round_id: str | None = Field(default=None, min_length=1, max_length=64)
    expected_state_version: int | None = Field(default=None, ge=0, le=MAX_SEQUENCE)
    action: Action
    payload: dict[str, Any]

    @field_validator("protocol_version", mode="before")
    @classmethod
    def strict_protocol_version(cls, value: object) -> object:
        # Literal在Python中可能将True视为1，协议版本必须明确是整数1。
        if type(value) is not int or value != PROTOCOL_VERSION:
            raise ValueError("不支持的协议版本。")
        return value

    @field_validator("request_id", "round_id")
    @classmethod
    def valid_identifiers(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or any(ord(char) < 32 for char in value)):
            raise ValueError("请求或牌局标识不能是空白或包含控制字符。")
        return value

    @model_validator(mode="after")
    def validate_payload(self) -> Self:
        validated = PAYLOAD_MODELS[self.action].model_validate(self.payload)
        # 下游统一读取dict，同时所有负载已按动作模型完成严格类型/未知字段校验。
        object.__setattr__(self, "payload", validated.model_dump())
        return self


def parse_request(raw: object) -> Request:
    """解析已JSON解码的对象；失败产生Pydantic ValidationError供统一处理。"""
    return Request.model_validate(raw)
