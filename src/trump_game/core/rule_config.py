"""规则引擎中冻结的传统玩法边界配置。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RuleConfig:
    """服务端建房时冻结的牌型边界；客户端不能自行改变。"""

    airplane_single_wings_allow_repeated_ranks: bool = True
    airplane_single_wings_allow_both_jokers: bool = False
    airplane_pair_wings_require_distinct_ranks: bool = True
    four_two_single_allow_pair: bool = True
    four_two_single_allow_both_jokers: bool = False
    four_two_pair_require_distinct_ranks: bool = True

    def __post_init__(self) -> None:
        for name in (
            "airplane_single_wings_allow_repeated_ranks",
            "airplane_single_wings_allow_both_jokers",
            "airplane_pair_wings_require_distinct_ranks",
            "four_two_single_allow_pair",
            "four_two_single_allow_both_jokers",
            "four_two_pair_require_distinct_ranks",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"规则配置{name}必须是布尔值")

    @property
    def rule_config_id(self) -> str:
        """规则标识完全由冻结选项决定，避免相同标识代表不同裁判规则。"""
        bits = "".join(
            "1" if option else "0"
            for option in (
                self.airplane_single_wings_allow_repeated_ranks,
                self.airplane_single_wings_allow_both_jokers,
                self.airplane_pair_wings_require_distinct_ranks,
                self.four_two_single_allow_pair,
                self.four_two_single_allow_both_jokers,
                self.four_two_pair_require_distinct_ranks,
            )
        )
        return "classic-v1" if bits == "101101" else f"classic-v1-{bits}"


DEFAULT_RULE_CONFIG = RuleConfig()
