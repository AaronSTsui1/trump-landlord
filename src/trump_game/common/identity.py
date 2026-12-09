"""昵称规范化：只作为同一服务器积分键，不创建永久玩家账号。"""

from __future__ import annotations

import unicodedata


class IdentityError(ValueError):
    """不符合项目约定的昵称。"""


def normalize_nickname(value: str) -> tuple[str, str]:
    """返回显示昵称与唯一键，长度按trim和NFC后的Unicode码点计数。"""
    if not isinstance(value, str):
        raise IdentityError("昵称必须是字符串。")
    # 首尾的换行/控制字符也不能被strip悄悄接受；拒绝不可见格式和代理码点。
    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value):
        raise IdentityError("昵称不能包含控制字符、换行或不可见格式字符。")
    display = unicodedata.normalize("NFC", value.strip())
    if not 2 <= len(display) <= 12:
        raise IdentityError("昵称长度必须为2～12个字符。")
    return display, display.casefold()
