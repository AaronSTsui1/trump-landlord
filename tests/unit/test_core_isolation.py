"""在无第三方site-packages的解释器中验证核心可独立导入和执行。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_rule_engine_runs_without_gui_network_or_database_dependencies() -> None:
    root = Path(__file__).resolve().parents[2]
    code = """
import sys
from trump_game.core.round import GameRound
from trump_game.core.scoring import calculate_settlement
from trump_game.core.patterns import classify, PatternType
from trump_game.core.cards import create_deck
game = GameRound.new(0).bid(0, 3)
assert tuple(map(len, game.hands)) == (20, 17, 17)
assert classify(create_deck()[-2:]).type is PatternType.ROCKET
assert calculate_settlement(3, 2, 1, 'landlord', 1, (0, 0)).deltas == (96, -48, -48)
assert not any(name in sys.modules for name in ('PySide6', 'fastapi', 'sqlite3', 'websockets'))
print('stdlib-only rule engine: OK')
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", code],
        env={**os.environ, "PYTHONPATH": str(root / "src"), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stdlib-only rule engine: OK" in result.stdout
