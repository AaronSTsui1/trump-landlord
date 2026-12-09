"""纯规则引擎共用的可识别业务错误。"""

from __future__ import annotations


class RuleError(ValueError):
    """拒绝一次规则操作；code供协议层映射，message供中文界面展示。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
