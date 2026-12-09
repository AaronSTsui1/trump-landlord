"""真实Qt鼠标交互和权威快照驱动的扑克牌/牌桌测试。"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest

from trump_game.client.table import CardStrip, TablePage
from trump_game.client.widgets import CardWidget, HandWidget, card_label
from trump_game.core.cards import create_deck
from trump_game.protocol.messages import parse_request
from trump_game.server.rooms import RoomService
from trump_game.storage.scores import ScoreRepository

pytestmark = pytest.mark.gui


def card_views(count: int = 20) -> list[dict]:
    return [asdict(card) for card in create_deck()[:count]]


def click_card(hand: HandWidget, index: int) -> None:
    QTest.mouseClick(hand.card_widgets[index], Qt.MouseButton.LeftButton, pos=QPoint(12, 12))


def test_real_cards_red_black_and_jokers(qapp) -> None:
    cards = [asdict(card) for card in create_deck()]
    for card in cards:
        rank, suit, color = card_label(card)
        assert rank
        if card["suit"] in ("H", "D"):
            assert color.name() == "#b73e38"
        elif card["rank"] < 16:
            assert color.name() == "#263630"
        if card["rank"] >= 16:
            assert suit == "JOKER"
        widget = CardWidget(card)
        widget.show()
        qapp.processEvents()
        assert not widget.grab().isNull()
        widget.close()
    hidden = CardWidget(None, compact=True)
    hidden.show()
    qapp.processEvents()
    assert hidden.width() == 52 and not hidden.grab().isNull()
    hidden.close()


def test_hand_mouse_toggle_clear_and_pending_lock(qapp) -> None:
    hand = HandWidget()
    hand.resize(1080, 132)
    hand.set_cards(card_views())
    hand.show()
    qapp.processEvents()
    spy = QSignalSpy(hand.selection_changed)
    click_card(hand, 0)
    assert hand.selected_ids() == [hand.cards[0]["card_id"]]
    assert hand.card_widgets[0].selected and hand.card_widgets[0].y() == 3
    click_card(hand, 0)
    assert hand.selected_ids() == [] and not hand.card_widgets[0].selected
    click_card(hand, 1)
    click_card(hand, 2)
    assert len(hand.selected_ids()) == 2
    hand.set_selection_enabled(False)
    click_card(hand, 1)
    assert len(hand.selected_ids()) == 2
    hand.clear_selection()
    assert hand.selected_ids() == []
    hand.set_selection_enabled(True)
    click_card(hand, 19)
    assert hand.selected_ids() == [hand.cards[19]["card_id"]]
    assert spy.count() == 6
    hand.close()


def test_hand_preserves_rejected_selection_but_removes_accepted_cards(qapp) -> None:
    hand = HandWidget()
    hand.resize(1080, 132)
    cards = card_views()
    hand.set_cards(cards)
    hand.show()
    qapp.processEvents()
    click_card(hand, 0)
    selected = hand.selected_ids()
    hand.set_cards(cards)
    assert hand.selected_ids() == selected
    hand.set_cards(cards[1:])
    assert hand.selected_ids() == []
    assert hand.cards == cards[1:]
    hand.close()


def test_all_hand_cards_and_twenty_public_cards_stay_inside_bounds(qapp) -> None:
    hand = HandWidget()
    hand.resize(1050, 132)
    hand.set_cards(card_views())
    strip = CardStrip()
    strip.resize(700, 80)
    strip.set_cards(card_views())
    hand.show()
    strip.show()
    qapp.processEvents()
    for container, cards in ((hand, hand.card_widgets), (strip, strip.cards)):
        assert len(cards) == 20
        assert all(
            card.geometry().left() >= 0 and card.geometry().right() < container.width()
            for card in cards
        )
        assert all(card.geometry().bottom() < container.height() for card in cards)
        assert not container.grab().isNull()
    hand.close()
    strip.close()


def table_snapshots(tmp_path: Path) -> tuple[dict, dict, dict]:
    """直接调用真实权威服务取得快照，不在GUI内制造假局。"""

    async def build():
        repository = ScoreRepository(tmp_path / "table.sqlite3")
        service = RoomService(repository)

        async def action(session, name, payload=None, room_id=None):
            current = service.snapshot(session) or {}
            request = parse_request(
                {
                    "protocol_version": 1,
                    "request_id": uuid4().hex,
                    "client_seq": 1,
                    "room_id": room_id or current.get("room_id"),
                    "round_id": current.get("round_id"),
                    "expected_state_version": current.get("state_version"),
                    "action": name,
                    "payload": payload or {},
                }
            )
            return await service.handle(session, request)

        created = await action("a", "create_room", {"nickname": "牌桌房主"})
        for session, nickname in (("b", "玩家乙"), ("c", "玩家丙")):
            await action(session, "join_room", {"nickname": nickname}, created["room_id"])
        for session in ("a", "b", "c"):
            await action(session, "ready", {"ready": True})
        await action("a", "start_round")
        current = service.snapshot("a")["game"]["current_seat"]
        session = ("a", "b", "c")[current]
        bidding = service.snapshot(session)
        await action(session, "bid", {"score": 3})
        playing = service.snapshot(session)
        await action(session, "play", {"card_ids": [playing["game"]["hand"][0]["card_id"]]})
        following = service.snapshot(("a", "b", "c")[(current + 1) % 3])
        repository.close()
        return bidding, playing, following

    return asyncio.run(build())


def test_table_bidding_and_play_buttons_follow_authoritative_snapshot(qapp, tmp_path: Path) -> None:
    bidding, playing, following = table_snapshots(tmp_path)
    table = TablePage()
    table.resize(1280, 720)
    table.render(bidding)
    table.show()
    qapp.processEvents()
    assert all(button.isEnabled() for button in table.bid_buttons.values())
    spy = QSignalSpy(table.bid_requested)
    QTest.mouseClick(table.bid_buttons[3], Qt.MouseButton.LeftButton)
    QTest.mouseClick(table.bid_buttons[3], Qt.MouseButton.LeftButton)
    assert spy.count() == 1 and table.busy
    table.render(playing)
    assert not table.pass_button.isEnabled()
    assert not table.play_button.isEnabled()
    click_card(table.hand, 0)
    assert table.play_button.isEnabled() and table.clear_button.isEnabled()
    selected = table.hand.selected_ids()
    play_spy = QSignalSpy(table.play_requested)
    QTest.mouseClick(table.play_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(table.play_button, Qt.MouseButton.LeftButton)
    assert play_spy.count() == 1 and play_spy.at(0)[0] == selected
    assert table.busy and not table.clear_button.isEnabled()
    table.render(playing, busy=False)
    table.show_error("所选牌不能压过当前桌面牌。")
    assert table.hand.selected_ids() == selected
    assert table.error_label.text()
    table.render(following)
    assert table.pass_button.isEnabled()
    assert "等待" not in table.status_label.text()
    pass_spy = QSignalSpy(table.pass_requested)
    QTest.mouseClick(table.pass_button, Qt.MouseButton.LeftButton)
    assert pass_spy.count() == 1 and table.busy
    table.close()


def test_table_renders_only_own_hand_and_paints_fixed_view(qapp, tmp_path: Path) -> None:
    bidding, playing, _following = table_snapshots(tmp_path)
    table = TablePage()
    table.resize(1280, 720)
    table.render(bidding)
    table.show()
    qapp.processEvents()
    assert len(table.hand.cards) == 17
    assert all(card.card is None for card in table.bottom_cards.cards)
    table.render(playing)
    qapp.processEvents()
    assert len(table.hand.cards) == 20
    assert len(table.bottom_cards.cards) == 3
    assert all(card.card is not None for card in table.bottom_cards.cards)
    table.render(playing)
    qapp.processEvents()
    assert (
        len([card for card in table.bottom_cards.findChildren(CardWidget) if card.isVisible()]) == 3
    )
    assert table.width() == 1280 and table.height() == 720
    assert table.hand.geometry().bottom() < table.height()
    assert not table.grab().isNull()
    table.close()


def test_nickname_labels_are_plain_text_and_new_server_state_clears_old_error(
    qapp, tmp_path: Path
) -> None:
    _bidding, playing, following = table_snapshots(tmp_path)
    table = TablePage()
    table.render(playing)
    assert table.left_player.name_label.textFormat() == Qt.TextFormat.PlainText
    table.show_error("出牌被拒绝")
    table.render(playing)
    assert table.error_label.text() == "出牌被拒绝"
    table.render(following)
    assert table.error_label.text() == ""
    assert any(text.startswith("出牌 ") for text in table._seat_activity.values())
    table.close()
