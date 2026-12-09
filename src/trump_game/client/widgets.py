"""扑克牌、手牌与内置头像；只显示服务器给出的牌，不进行游戏裁判。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from .theme import GOLD, PAPER

SUIT_SYMBOLS = {"S": "♠", "H": "♥", "C": "♣", "D": "♦"}
RANK_LABELS = {11: "J", 12: "Q", 13: "K", 14: "A", 15: "2"}


def card_label(card: dict[str, Any]) -> tuple[str, str, QColor]:
    """牌面文字仅用于显示；点数排序和合法性由服务器决定。"""
    rank = card.get("rank")
    if rank in (16, 17):
        return (
            "小王" if rank == 16 else "大王",
            "JOKER",
            QColor("#272d30" if rank == 16 else "#b73e38"),
        )
    suit = card.get("suit", "")
    return (
        RANK_LABELS.get(rank, str(rank)),
        SUIT_SYMBOLS.get(suit, ""),
        QColor("#b73e38" if suit in ("H", "D") else "#263630"),
    )


class CardWidget(QWidget):
    """白色标准牌面，可选牌只响应用户鼠标点击。"""

    clicked = Signal(str)
    WIDTH = 76
    HEIGHT = 108

    def __init__(
        self,
        card: dict[str, Any] | None,
        parent: QWidget | None = None,
        *,
        compact: bool = False,
        selectable: bool = False,
    ) -> None:
        super().__init__(parent)
        self.card = dict(card) if card is not None else None
        self.compact = compact
        self.selectable = selectable
        self.selected = False
        self.setFixedSize(QSize(52, 74) if compact else QSize(self.WIDTH, self.HEIGHT))
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if selectable else Qt.CursorShape.ArrowCursor
        )
        if self.card is not None:
            rank, suit, _ = card_label(self.card)
            self.setToolTip(f"{rank} {suit}")
            self.setAccessibleName(f"扑克牌 {rank} {suit}")
        else:
            self.setAccessibleName("未公开的底牌")

    def set_selected(self, selected: bool) -> None:
        self.selected = bool(selected)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.selectable
            and self.isEnabled()
            and self.card is not None
        ):
            self.clicked.emit(self.card["card_id"])
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(1, 1, self.width() - 2, self.height() - 3)
        if self.card is None:
            painter.setPen(QPen(QColor("#dfd5ad"), 1))
            painter.setBrush(QColor("#294e4b"))
            painter.drawRoundedRect(bounds, 6, 6)
            painter.setPen(QPen(QColor("#78948b"), 1))
            painter.drawRoundedRect(bounds.adjusted(5, 5, -5, -5), 3, 3)
            painter.setPen(QColor(GOLD))
            painter.setFont(QFont("Microsoft YaHei UI", 17, QFont.Weight.Bold))
            painter.drawText(bounds, Qt.AlignmentFlag.AlignCenter, "♠")
            return
        painter.setPen(
            QPen(QColor(GOLD if self.selected else "#d5d9cc"), 2 if self.selected else 1)
        )
        painter.setBrush(QColor("#fff5d9" if self.selected else PAPER))
        painter.drawRoundedRect(bounds, 6, 6)
        rank, suit, color = card_label(self.card)
        painter.setPen(color)
        if self.card.get("rank") in (16, 17):
            painter.setFont(
                QFont("Microsoft YaHei UI", 9 if self.compact else 11, QFont.Weight.Bold)
            )
            for index, character in enumerate(rank):
                painter.drawText(
                    QRectF(6, 5 + index * (13 if self.compact else 18), 25, 20), character
                )
            painter.setFont(QFont("Segoe UI", 8 if self.compact else 10, QFont.Weight.Bold))
            painter.drawText(bounds.adjusted(2, 38, -2, -8), Qt.AlignmentFlag.AlignCenter, "JOKER")
            return
        painter.setFont(QFont("Georgia", 13 if self.compact else 17, QFont.Weight.Bold))
        painter.drawText(
            QRectF(6, 3, 31, 27), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, rank
        )
        painter.setFont(QFont("Segoe UI Symbol", 14 if self.compact else 18))
        painter.drawText(
            QRectF(6, 25 if not self.compact else 20, 25, 27), Qt.AlignmentFlag.AlignCenter, suit
        )
        painter.setFont(QFont("Segoe UI Symbol", 24 if self.compact else 35))
        painter.drawText(bounds.adjusted(12, 30, -5, -4), Qt.AlignmentFlag.AlignCenter, suit)
        if not self.compact:
            painter.save()
            painter.translate(self.width(), self.height())
            painter.rotate(180)
            painter.setFont(QFont("Georgia", 11, QFont.Weight.Bold))
            painter.drawText(QRectF(7, 3, 28, 21), rank)
            painter.restore()


class HandWidget(QWidget):
    """重叠展示实际手牌；选中态只保存在未提交的本地选择中。"""

    selection_changed = Signal(list)
    MAX_WIDTH = 1060

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cards: list[dict[str, Any]] = []
        self.card_widgets: list[CardWidget] = []
        self._selected: set[str] = set()
        self._interactive = True
        self.setMinimumHeight(132)
        self.setMaximumHeight(132)
        self.setMinimumWidth(300)

    def set_cards(self, cards: list[dict[str, Any]]) -> None:
        incoming = [dict(card) for card in cards]
        if incoming == self.cards:
            return
        before = self.selected_ids()
        self.cards = incoming
        valid_ids = {card["card_id"] for card in incoming}
        self._selected.intersection_update(valid_ids)
        for widget in self.card_widgets:
            widget.hide()
            widget.deleteLater()
        self.card_widgets = []
        for card in incoming:
            widget = CardWidget(card, self, selectable=True)
            widget.clicked.connect(self._toggle)
            widget.setEnabled(self._interactive)
            widget.set_selected(card["card_id"] in self._selected)
            widget.show()
            self.card_widgets.append(widget)
        self._position()
        if self.selected_ids() != before:
            self.selection_changed.emit(self.selected_ids())

    def selected_ids(self) -> list[str]:
        return [card["card_id"] for card in self.cards if card["card_id"] in self._selected]

    def clear_selection(self) -> None:
        if not self._selected:
            return
        self._selected.clear()
        for widget in self.card_widgets:
            widget.set_selected(False)
        self._position()
        self.selection_changed.emit([])

    def set_selection_enabled(self, enabled: bool) -> None:
        self._interactive = enabled
        for widget in self.card_widgets:
            widget.setEnabled(enabled)

    def set_interactive(self, enabled: bool) -> None:
        self.set_selection_enabled(enabled)

    def _toggle(self, card_id: str) -> None:
        if not self._interactive:
            return
        if card_id in self._selected:
            self._selected.remove(card_id)
        else:
            self._selected.add(card_id)
        for widget in self.card_widgets:
            widget.set_selected(widget.card["card_id"] in self._selected)
        self._position()
        self.selection_changed.emit(self.selected_ids())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position()

    def _position(self) -> None:
        if not self.card_widgets:
            return
        available = max(CardWidget.WIDTH, min(self.width(), self.MAX_WIDTH))
        step = min(55, (available - CardWidget.WIDTH) / max(1, len(self.card_widgets) - 1))
        total = CardWidget.WIDTH + step * (len(self.card_widgets) - 1)
        left = (self.width() - total) / 2
        for index, widget in enumerate(self.card_widgets):
            widget.move(round(left + index * step), 3 if widget.selected else 21)
            widget.raise_()


class AvatarWidget(QWidget):
    """三款原创几何人物头像，资源内置且不接收上传文件。"""

    def __init__(self, avatar_id: int = 0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.avatar_id = avatar_id % 3
        self.setFixedSize(54, 54)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(self.width() / 54, self.height() / 54)
        palette = (("#d9b078", "#4e7c70"), ("#ead4a7", "#a75d4f"), ("#b9c8a8", "#375b68"))
        backdrop, clothing = palette[self.avatar_id]
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(backdrop))
        painter.drawEllipse(QRectF(1, 1, 52, 52))
        painter.setBrush(QColor(clothing))
        painter.drawRoundedRect(QRectF(10, 34, 34, 25), 14, 14)
        painter.setBrush(QColor("#f6e5c6"))
        painter.drawEllipse(QRectF(17, 13, 21, 25))
        painter.setBrush(QColor("#34433b"))
        hair = QPainterPath()
        hair.moveTo(QPointF(16, 24))
        hair.cubicTo(14, 7, 40, 5, 39, 23)
        hair.lineTo(QPointF(29, 17))
        hair.lineTo(QPointF(16, 24))
        painter.drawPath(hair)
        painter.setPen(QPen(QColor("#354039"), 1.3))
        painter.drawPoint(23, 25)
        painter.drawPoint(32, 25)
        painter.drawArc(QRectF(23, 27, 9, 6), 200 * 16, 140 * 16)


class PlayerPanel(QWidget):
    """固定座位玩家公开信息。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.avatar = AvatarWidget(parent=self)
        self.name_label = QLabel()
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.role_label = QLabel()
        self.role_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.score_label = QLabel()
        self.score_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count_label = QLabel()
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(2)
        layout.addWidget(self.avatar, alignment=Qt.AlignmentFlag.AlignHCenter)
        for label in (self.name_label, self.role_label, self.score_label, self.count_label):
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        self.setMinimumWidth(128)
        self.setMaximumWidth(164)
        self.set_player(None)

    def set_player(
        self,
        player: dict[str, Any] | None,
        *,
        role: str = "",
        card_count: int | None = None,
        current: bool = False,
    ) -> None:
        player = player or {}
        self.avatar.avatar_id = int(player.get("avatar_id", 0)) % 3
        self.avatar.update()
        self.name_label.setText(player.get("nickname", "等待入座"))
        self.name_label.setToolTip(player.get("nickname", ""))
        self.name_label.setStyleSheet("color: #fffdf7; font-size: 14px; font-weight: 700;")
        self.role_label.setText(role)
        self.role_label.setStyleSheet("color: #e9c982; font-size: 12px;")
        score = player.get("total_score", 0)
        self.score_label.setText(f"累计 {score:+d}" if player else "")
        self.score_label.setStyleSheet("color: #ceded2; font-size: 11px;")
        self.count_label.setText(f"剩余 {card_count} 张" if card_count is not None else "")
        self.count_label.setStyleSheet("color: #fffdf7; font-size: 12px;")
        self.setStyleSheet(
            f"PlayerPanel {{background: {'#2a6152' if current else '#1a4a40'}; "
            f"border: 1px solid {'#dfbf78' if current else '#48745e'}; border-radius: 14px;}}"
        )
