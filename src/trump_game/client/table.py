"""服务器快照驱动的原生牌桌；不识别牌型、不计算胜负、不代玩家操作。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .widgets import AvatarWidget, CardWidget, HandWidget, PlayerPanel, card_label


class CardStrip(QWidget):
    """只显示服务器已公开的底牌或桌面出牌。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cards: list[CardWidget] = []
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(4)
        self.layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._compact = True

    def set_cards(self, cards: list[dict[str, Any] | None], *, compact: bool = True) -> None:
        self._compact = compact
        for card in self.cards:
            card.hide()
            card.deleteLater()
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        self.cards = []
        for card in cards:
            widget = CardWidget(card, self, compact=compact)
            widget.show()
            self.cards.append(widget)
        self.setMinimumHeight(76 if compact else 110)
        self._position()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position()

    def _position(self) -> None:
        # QLayout不支持负间距；显式定位才能在20张出牌时保持固定桌面宽度。
        if not self.cards:
            return
        width = self.cards[0].width()
        step = min(width + 4, max(14, (self.width() - width) / max(1, len(self.cards) - 1)))
        left = (self.width() - width - step * (len(self.cards) - 1)) / 2
        for index, card in enumerate(self.cards):
            card.move(round(left + index * step), 0)
            card.raise_()


class TablePage(QWidget):
    """固定座位顺时针：本人下方、下家右侧、上家左侧。"""

    action_requested = Signal(str, dict)
    bid_requested = Signal(int)
    play_requested = Signal(list)
    pass_requested = Signal()
    selection_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.snapshot: dict[str, Any] = {}
        self.busy = False
        self._round_id: str | None = None
        self._seen_version: int | None = None
        self._seat_activity: dict[int, str] = {}
        self.setMinimumSize(1060, 620)
        self.setObjectName("tablePage")
        self.setStyleSheet("QLabel { color: #f7f6e8; }")

        self.room_label = QLabel("牌桌")
        self.room_label.setStyleSheet("font-size: 20px; font-weight: 700; color: #f8f5df;")
        self.round_label = QLabel("三人斗地主")
        self.round_label.setStyleSheet("font-size: 12px; color: #bdd4c7;")
        title_block = QVBoxLayout()
        title_block.setSpacing(1)
        title_block.addWidget(self.room_label)
        title_block.addWidget(self.round_label)
        self.score_label = QLabel("底分 —    倍数 ×1")
        self.score_label.setStyleSheet("color: #efcf86; font-size: 17px; font-weight: 600;")
        top = QHBoxLayout()
        top.addLayout(title_block)
        top.addStretch()
        top.addWidget(self.score_label)

        self.left_player = PlayerPanel()
        self.right_player = PlayerPanel()
        self.self_player = PlayerPanel()
        self.self_player.setMaximumWidth(150)
        self.left_action = QLabel("")
        self.right_action = QLabel("")
        self.self_action = QLabel("")
        for label in (self.left_action, self.right_action, self.self_action):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet("color: #e6cc91; font-size: 13px;")
            label.setWordWrap(True)
            label.setMaximumWidth(164)
            label.setTextFormat(Qt.TextFormat.PlainText)

        left = QVBoxLayout()
        left.addWidget(self.left_player)
        left.addWidget(self.left_action)
        left.addStretch()
        right = QVBoxLayout()
        right.addWidget(self.right_player)
        right.addWidget(self.right_action)
        right.addStretch()

        self.bottom_label = QLabel("底牌 · 叫地主后公开")
        self.bottom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bottom_label.setStyleSheet("font-size: 12px; color: #bcd2c1;")
        self.bottom_cards = CardStrip()
        self.bottom_cards.set_cards([None, None, None])
        self.table_cards = CardStrip()
        self.table_cards.setMinimumHeight(80)
        self.target_label = QLabel("等待叫地主")
        self.target_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.target_label.setStyleSheet("font-size: 12px; color: #bfd6c6;")
        self.status_label = QLabel("等待服务器状态")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setMinimumHeight(35)
        self.status_label.setStyleSheet("font-size: 19px; color: #f9eed1; font-weight: 600;")
        self.error_label = QLabel("")
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.error_label.setStyleSheet("font-size: 12px; color: #ffc6a7;")
        self.error_label.setMinimumHeight(18)
        self.bid_area = QWidget()
        self.bid_area.setObjectName("bidControls")
        bid_layout = QHBoxLayout(self.bid_area)
        bid_layout.setContentsMargins(0, 0, 0, 0)
        bid_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bid_buttons: dict[int, QPushButton] = {}
        for score, text in ((0, "不叫"), (1, "叫 1 分"), (2, "叫 2 分"), (3, "叫 3 分")):
            button = QPushButton(text)
            button.setMinimumWidth(96)
            button.clicked.connect(lambda _checked=False, value=score: self._bid(value))
            bid_layout.addWidget(button)
            self.bid_buttons[score] = button
        self.bid_buttons[3].setProperty("primary", True)

        self.play_area = QWidget()
        self.play_area.setObjectName("playControls")
        play_layout = QHBoxLayout(self.play_area)
        play_layout.setContentsMargins(0, 0, 0, 0)
        play_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.clear_button = QPushButton("清空选择")
        self.pass_button = QPushButton("不要")
        self.play_button = QPushButton("出牌")
        self.play_button.setProperty("primary", True)
        self.play_button.setMinimumWidth(138)
        for button in (self.clear_button, self.pass_button, self.play_button):
            play_layout.addWidget(button)
        self.clear_button.clicked.connect(self.clear_selection)
        self.pass_button.clicked.connect(self._pass)
        self.play_button.clicked.connect(self._play)

        center = QVBoxLayout()
        center.setSpacing(4)
        center.addWidget(self.bottom_label)
        center.addWidget(self.bottom_cards)
        center.addStretch(1)
        center.addWidget(self.target_label)
        center.addWidget(self.table_cards)
        center.addStretch(1)
        center.addWidget(self.status_label)
        center.addWidget(self.error_label)
        center.addWidget(self.bid_area)
        center.addWidget(self.play_area)
        middle = QHBoxLayout()
        middle.setSpacing(16)
        middle.addLayout(left)
        middle.addLayout(center, 1)
        middle.addLayout(right)

        self.hand = HandWidget()
        self.hand.selection_changed.connect(self._on_selection)
        self.hand_caption = QLabel("你的手牌")
        self.hand_caption.setStyleSheet("font-size: 12px; color: #c8ddc8;")
        self.self_caption = QLabel()
        self.self_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.self_caption.setStyleSheet("font-size: 12px; color: #e4d9b8;")
        self.self_avatar = AvatarWidget()
        self.self_avatar.setFixedSize(30, 30)
        hand_header = QHBoxLayout()
        hand_header.addWidget(self.hand_caption)
        hand_header.addStretch()
        hand_header.addWidget(self.self_avatar)
        hand_header.addWidget(self.self_caption)
        hand_header.addWidget(self.self_action)
        hand_block = QVBoxLayout()
        hand_block.setSpacing(2)
        hand_block.addLayout(hand_header)
        hand_block.addWidget(self.hand)

        root = QVBoxLayout(self)
        root.setContentsMargins(30, 18, 30, 16)
        root.setSpacing(10)
        root.addLayout(top)
        root.addLayout(middle, 1)
        root.addLayout(hand_block)
        self.hand.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.self_player.hide()
        self.render({})

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gradient = QLinearGradient(0, 0, self.width(), self.height())
        gradient.setColorAt(0, QColor("#153e38"))
        gradient.setColorAt(0.5, QColor("#24604d"))
        gradient.setColorAt(1, QColor("#173e34"))
        painter.fillRect(self.rect(), gradient)
        painter.setPen(QPen(QColor("#6e8b66"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(13, 9, self.width() - 26, self.height() - 18), 20, 20)
        painter.setPen(QPen(QColor("#49745c"), 1))
        painter.drawEllipse(
            QRectF(self.width() * 0.2, 89, self.width() * 0.6, self.height() * 0.52)
        )

    def set_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.render(snapshot, self.busy)

    def update_snapshot(self, snapshot: dict[str, Any]) -> None:
        self.set_snapshot(snapshot)

    def set_pending(self, pending: bool) -> None:
        self.render(self.snapshot, pending)

    def show_error(self, message: str) -> None:
        self.error_label.setText(message)

    def clear_selection(self) -> None:
        self.hand.clear_selection()

    def render(self, snapshot: dict[str, Any], busy: bool = False) -> None:
        """仅按权威快照更新可见状态，所有按钮仍由服务器最终验证。"""
        changed_round = snapshot.get("round_id") != self._round_id
        if changed_round:
            self.hand.clear_selection()
            self._seat_activity.clear()
            self._seen_version = None
            self.error_label.clear()
        self._round_id = snapshot.get("round_id")
        self.snapshot = snapshot
        self.busy = busy
        game = snapshot.get("game") or {}
        phase = snapshot.get("phase", "lobby")
        you = snapshot.get("you_seat", 0)
        players = snapshot.get("players") or [None, None, None]
        # 根窗口主题给普通QWidget深色背景；区域容器透明保留同一张牌桌。
        for area in (self.bid_area, self.play_area):
            area.setStyleSheet(f"QWidget#{area.objectName()} {{ background: transparent; }}")
        current = game.get("current_seat")
        landlord = game.get("landlord_seat")
        counts = game.get("hand_counts", [0, 0, 0])
        self.room_label.setText(f"房间 {snapshot.get('room_id', '—')}")
        self.round_label.setText("经典斗地主  ·  顺时针出牌")
        self.score_label.setText(
            f"底分 {game.get('base_score') or '—'}    倍数 ×{game.get('multiplier', 1)}"
        )
        for panel, seat in (
            (self.left_player, (you + 2) % 3),
            (self.right_player, (you + 1) % 3),
            (self.self_player, you),
        ):
            role = "地主" if landlord == seat else "农民" if landlord is not None else "待定身份"
            panel.set_player(
                players[seat],
                role=role,
                card_count=counts[seat] if game else None,
                current=current == seat,
            )
        own = players[you] or {}
        self.self_avatar.avatar_id = int(own.get("avatar_id", you)) % 3
        self.self_avatar.update()
        role = "地主" if landlord == you else "农民" if landlord is not None else "等待叫地主"
        self.self_caption.setText(
            f"{own.get('nickname', '')} · {role} · 累计 {own.get('total_score', 0):+d}"
        )
        self.hand.set_cards(game.get("hand", []))
        self.hand.set_interactive(phase == "playing" and not busy)
        self.hand_caption.setText(f"你的手牌 · {len(game.get('hand', []))} 张")
        bottom = game.get("bottom") or []
        self.bottom_label.setText("地主底牌 · 已公开" if bottom else "底牌 · 叫地主后公开")
        self.bottom_cards.set_cards(bottom or [None, None, None])
        target = game.get("table_pattern")
        self.table_cards.set_cards(target.get("cards", []) if target else [])
        last_player = game.get("last_player")
        last_name = (
            (players[last_player] or {}).get("nickname", "") if last_player is not None else ""
        )
        self.target_label.setText(
            f"{last_name} 的出牌"
            if target
            else "本轮自由出牌"
            if phase == "playing"
            else "每人一次叫分机会"
        )
        version = snapshot.get("state_version")
        if version != self._seen_version:
            self.error_label.clear()
            action = snapshot.get("last_action") or {}
            seat = action.get("seat")
            if seat is not None:
                if action.get("action") == "bid":
                    score = action.get("score", 0)
                    self._seat_activity[seat] = f"叫 {score} 分" if score else "不叫"
                elif action.get("action") == "pass":
                    self._seat_activity[seat] = "不要"
                elif action.get("action") == "play":
                    cards = target.get("cards", []) if target else []
                    marks = ["".join(card_label(card)[:2]) for card in cards]
                    self._seat_activity[seat] = "出牌 " + " ".join(marks)
            if phase == "playing":
                self._seat_activity = {
                    seat: text
                    for seat, text in self._seat_activity.items()
                    if text == "不要" or text.startswith("出牌 ")
                }
            self._seen_version = version
        for label, seat in (
            (self.left_action, (you + 2) % 3),
            (self.right_action, (you + 1) % 3),
            (self.self_action, you),
        ):
            label.setText(self._seat_activity.get(seat, ""))
        if busy:
            self.status_label.setText("正在提交，请稍候…")
        elif phase == "bidding":
            name = (players[current] or {}).get("nickname", "") if current is not None else ""
            self.status_label.setText("轮到你叫地主" if current == you else f"等待 {name} 叫地主")
        elif phase == "playing":
            name = (players[current] or {}).get("nickname", "") if current is not None else ""
            self.status_label.setText("轮到你出牌" if current == you else f"等待 {name} 出牌")
        else:
            self.status_label.setText("本局已结束，请返回大厅")
        self.bid_area.setVisible(phase == "bidding")
        self.play_area.setVisible(phase == "playing")
        highest = max((score for _seat, score in game.get("bidding_history", [])), default=0)
        for score, button in self.bid_buttons.items():
            button.setEnabled(
                phase == "bidding"
                and current == you
                and not busy
                and (score == 0 or score > highest)
            )
        self._update_buttons()

    def _update_buttons(self) -> None:
        game = self.snapshot.get("game") or {}
        is_turn = self.snapshot.get("phase") == "playing" and game.get(
            "current_seat"
        ) == self.snapshot.get("you_seat")
        selected = self.hand.selected_ids()
        self.play_button.setEnabled(is_turn and not self.busy and bool(selected))
        self.pass_button.setEnabled(
            is_turn and not self.busy and game.get("table_pattern") is not None
        )
        self.clear_button.setEnabled(not self.busy and bool(selected))

    def _on_selection(self, selected: list[str]) -> None:
        self._update_buttons()
        self.selection_changed.emit(len(selected))

    def _bid(self, score: int) -> None:
        if not self.bid_buttons[score].isEnabled():
            return
        self.set_pending(True)
        self.bid_requested.emit(score)
        self.action_requested.emit("bid", {"score": score})

    def _play(self) -> None:
        if not self.play_button.isEnabled():
            return
        selected = self.hand.selected_ids()
        self.set_pending(True)
        self.play_requested.emit(selected)
        self.action_requested.emit("play", {"card_ids": selected})

    def _pass(self) -> None:
        if not self.pass_button.isEnabled():
            return
        self.set_pending(True)
        self.pass_requested.emit()
        self.action_requested.emit("pass", {})
