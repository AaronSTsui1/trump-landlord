"""复现阶段1独立飞机/四带二结构审查，不创建玩家或游戏动作。

使用标准54张牌实体，独立按频数和连续区间计算预期，只调用公开recognize
获取实际结果。此脚本补充pytest边界覆盖，不是对全部6～20张子集的穷举。
"""

from __future__ import annotations

import sys
from collections import Counter
from itertools import combinations_with_replacement

from trump_game.core.cards import Card, create_deck
from trump_game.core.patterns import PatternType, recognize
from trump_game.core.rule_config import RuleConfig

AIRPLANE_TYPES = {
    PatternType.AIRPLANE,
    PatternType.AIRPLANE_SINGLE,
    PatternType.AIRPLANE_PAIR,
}
FOUR_TYPES = {PatternType.FOUR_TWO_SINGLE, PatternType.FOUR_TWO_PAIR}
REPRESENTATIVE_RANKS = (3, 4, 7, 10, 15, 16, 17)


def cards_for(ranks: tuple[int, ...]) -> tuple[Card, ...]:
    """从真实标准牌堆取实体，不产生额外的同点数牌或王。"""
    deck = create_deck()
    picked: list[Card] = []
    for rank in ranks:
        picked.append(next(card for card in deck if card.rank == rank and card not in picked))
    return tuple(picked)


def physically_possible(ranks: tuple[int, ...]) -> bool:
    """保持首次独立审查的物理牌数量和单手长度过滤范围。"""
    counts = Counter(ranks)
    return len(ranks) <= 20 and not any(
        count > 4 or (rank >= 16 and count > 1) for rank, count in counts.items()
    )


def expected_airplanes(
    ranks: tuple[int, ...], config: RuleConfig
) -> set[tuple[PatternType, tuple[int, ...]]]:
    """独立按点数频数枚举完整主体；不复用识别器内部算法。"""
    counts = Counter(ranks)
    size = len(ranks)
    result: set[tuple[PatternType, tuple[int, ...]]] = set()
    for groups in range(2, 7):
        for start in range(3, 16 - groups):
            body = tuple(range(start, start + groups))
            if not all(counts[rank] == 3 for rank in body):
                continue
            remaining = tuple(rank for rank in ranks if rank not in body)
            remainder_counts = Counter(remaining)
            if size == 3 * groups and not remaining:
                result.add((PatternType.AIRPLANE, body))
            if size == 4 * groups and len(remaining) == groups:
                if (
                    not config.airplane_single_wings_allow_repeated_ranks
                    and len(remainder_counts) != groups
                ):
                    continue
                if (
                    not config.airplane_single_wings_allow_both_jokers
                    and 16 in remaining
                    and 17 in remaining
                ):
                    continue
                result.add((PatternType.AIRPLANE_SINGLE, body))
            if (
                size == 5 * groups
                and len(remaining) == 2 * groups
                and all(count % 2 == 0 for count in remainder_counts.values())
            ):
                if config.airplane_pair_wings_require_distinct_ranks and (
                    len(remainder_counts) != groups
                    or any(count != 2 for count in remainder_counts.values())
                ):
                    continue
                result.add((PatternType.AIRPLANE_PAIR, body))
    return result


def expected_four_with_wings(
    ranks: tuple[int, ...], config: RuleConfig
) -> set[tuple[PatternType, int]]:
    """独立检查每个可能四张主体及其余全部附件。"""
    counts = Counter(ranks)
    result: set[tuple[PatternType, int]] = set()
    for body, count in counts.items():
        if count != 4:
            continue
        remaining = [rank for rank in ranks if rank != body]
        remainder_counts = Counter(remaining)
        if len(ranks) == 6:
            if not config.four_two_single_allow_pair and len(remainder_counts) != 2:
                continue
            if not config.four_two_single_allow_both_jokers and 16 in remaining and 17 in remaining:
                continue
            result.add((PatternType.FOUR_TWO_SINGLE, body))
        if len(ranks) == 8:
            if any(count % 2 for count in remainder_counts.values()):
                continue
            if config.four_two_pair_require_distinct_ranks and sorted(
                remainder_counts.values()
            ) != [2, 2]:
                continue
            result.add((PatternType.FOUR_TWO_PAIR, body))
    return result


def check_airplane_case(ranks: tuple[int, ...], config: RuleConfig) -> bool:
    """核对全部飞机类候选，不仅比较自由首出时的一个分类。"""
    actual = {
        (pattern.type, pattern.body_ranks)
        for pattern in recognize(cards_for(ranks), config)
        if pattern.type in AIRPLANE_TYPES
    }
    expected = expected_airplanes(ranks, config)
    if actual != expected:
        print(f"AIRPLANE MISMATCH: config={config}, ranks={ranks}")
        print(f"actual={actual}, expected={expected}")
        return False
    return True


def audit_airplanes() -> tuple[int, int]:
    """原始16,640组飞机输入：四配置、单翅各起点及对翅代表附件。"""
    configs = (
        RuleConfig(),
        RuleConfig(airplane_single_wings_allow_repeated_ranks=False),
        RuleConfig(airplane_single_wings_allow_both_jokers=True),
        RuleConfig(airplane_pair_wings_require_distinct_ranks=False),
    )
    checked = failures = 0
    for config in configs:
        for groups in range(2, 6):
            for start in range(3, 16 - groups):
                body = tuple(rank for rank in range(start, start + groups) for _ in range(3))
                for wings in combinations_with_replacement(REPRESENTATIVE_RANKS, groups):
                    ranks = body + wings
                    if not physically_possible(ranks):
                        continue
                    failures += int(not check_airplane_case(ranks, config))
                    checked += 1
            # 与首次审查保持相同范围：对翅输入主体从3开始，附件取2k张。
            for wings in combinations_with_replacement(REPRESENTATIVE_RANKS, 2 * groups):
                ranks = tuple(rank for rank in range(3, 3 + groups) for _ in range(3)) + wings
                if not physically_possible(ranks):
                    continue
                failures += int(not check_airplane_case(ranks, config))
                checked += 1
    return checked, failures


def audit_four_with_wings() -> tuple[int, int]:
    """原始118,248组四带二输入：全部主体、全点数附件及四配置。"""
    configs = (
        RuleConfig(),
        RuleConfig(four_two_single_allow_pair=False),
        RuleConfig(four_two_single_allow_both_jokers=True),
        RuleConfig(four_two_pair_require_distinct_ranks=False),
    )
    checked = failures = 0
    for config in configs:
        for body in range(3, 16):
            for size in (2, 4):
                for wings in combinations_with_replacement(range(3, 18), size):
                    ranks = (body,) * 4 + wings
                    if not physically_possible(ranks):
                        continue
                    actual = {
                        (pattern.type, pattern.main_rank)
                        for pattern in recognize(cards_for(ranks), config)
                        if pattern.type in FOUR_TYPES
                    }
                    expected = expected_four_with_wings(ranks, config)
                    if actual != expected:
                        print(f"FOUR MISMATCH: config={config}, ranks={ranks}")
                        print(f"actual={actual}, expected={expected}")
                        failures += 1
                    checked += 1
    return checked, failures


def main() -> int:
    """任一不符、范围计数漂移或未捕获异常都会返回非零退出码。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    airplane_cases, airplane_failures = audit_airplanes()
    four_cases, four_failures = audit_four_with_wings()
    print(f"Airplanes: cases={airplane_cases}, failures={airplane_failures}")
    print(f"Four with wings: cases={four_cases}, failures={four_failures}")
    counts_match = airplane_cases == 16_640 and four_cases == 118_248
    if not counts_match:
        print("审查输入范围计数与阶段1报告不符。")
    return int(bool(airplane_failures or four_failures or not counts_match))


if __name__ == "__main__":
    raise SystemExit(main())
