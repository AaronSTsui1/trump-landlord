"""纯 Python 规则引擎。"""

from .bidding import BiddingState, FirstBidRotation
from .cards import Card, Deal, create_deck, deal_cards, shuffle_deck
from .comparison import can_beat, compare_patterns
from .errors import RuleError
from .patterns import Pattern, PatternType, classify, identify, recognize
from .round import GameRound, RoundPhase, RoundSnapshot
from .rule_config import DEFAULT_RULE_CONFIG, RuleConfig
from .scoring import Settlement, Winner, calculate_multiplier, calculate_settlement

__all__ = [
    "Card",
    "Deal",
    "Pattern",
    "PatternType",
    "RuleConfig",
    "DEFAULT_RULE_CONFIG",
    "create_deck",
    "deal_cards",
    "shuffle_deck",
    "recognize",
    "classify",
    "identify",
    "can_beat",
    "compare_patterns",
    "BiddingState",
    "FirstBidRotation",
    "RuleError",
    "GameRound",
    "RoundPhase",
    "RoundSnapshot",
    "Settlement",
    "Winner",
    "calculate_multiplier",
    "calculate_settlement",
]
