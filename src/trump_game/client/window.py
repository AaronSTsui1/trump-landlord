"""固定尺寸桌面主窗口；所有牌局变化均来自真实服务器的接收者快照。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from trump_game.client.addresses import lan_addresses
from trump_game.client.discovery import Discovery
from trump_game.client.hosting import LocalServer
from trump_game.client.network import GameConnection
from trump_game.client.table import TablePage
from trump_game.client.widgets import AvatarWidget
from trump_game.common.identity import IdentityError, normalize_nickname

logger = logging.getLogger(__name__)

STYLE = """
QWidget { font-family: 'Microsoft YaHei UI', 'Microsoft YaHei'; font-size:15px;
 color:#e9f1eb; background:#123c38; }
QFrame#header { background:#0c302d; border-bottom:1px solid #31524a; }
QLabel#brand { font-size:24px; font-weight:700; letter-spacing:2px; color:#f6e7bc; }
QLabel#eyebrow { color:#b6c9bb; font-size:14px; }
QLabel#hero { font-size:48px; color:#f5ebd4; font-weight:700; }
QLabel#pageTitle { font-size:30px; font-weight:700; color:#f5ebd4; }
QLabel#muted { color:#adc3b6; }
QLabel#status { background:#0d302c; border-top:1px solid #355148; color:#f2d891;
 padding:8px 24px; font-size:14px; }
QFrame#panel { background:#194740; border:1px solid #3a5d50; border-radius:16px; }
QLabel { background:transparent; }
QLineEdit,QSpinBox,QComboBox { background:#f5f1e5; color:#183c32; border:2px solid #d8d6bd;
 border-radius:8px; min-height:40px; padding:3px 12px; selection-background-color:#ae6f36; }
QLineEdit:focus,QSpinBox:focus { border-color:#e7b950; }
QPushButton { background:#245d50; border:1px solid #507964; border-radius:8px;
 min-height:40px; padding:4px 20px; color:#f5f2df; font-weight:600; }
QPushButton:hover { background:#34715f; border-color:#b1bd88; }
QPushButton:pressed { background:#194d40; }
QPushButton:disabled { color:#8ba49a; background:#25463d; border-color:#36594d; }
QPushButton[primary="true"] { background:#e9bf68; color:#263b27; border-color:#eccd91; }
QPushButton[primary="true"]:hover { background:#f2d18c; }
QPushButton[primary="true"]:disabled { background:#65745a; color:#a4b095; border-color:#65745a; }
QCheckBox { spacing:10px; background:transparent; }
QCheckBox::indicator { width:20px; height:20px; }
"""


def label(text: str, name: str = "", *, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def button(text: str, name: str, *, primary: bool = False) -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.setProperty("primary", primary)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    return widget


class MainWindow(QMainWindow):
    def __init__(
        self,
        connection: GameConnection | None = None,
        server: LocalServer | None = None,
        data_directory: Path | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("中国传统三人斗地主 · Trump")
        self.setFixedSize(1280, 800)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.setFont(QFont("Microsoft YaHei UI", 10))
        self.setStyleSheet(STYLE)
        self.connection = connection or GameConnection(self)
        self.server = server or LocalServer(data_directory=data_directory, parent=self)
        self.discovery = Discovery(self)
        self.nickname = ""
        self._destination = "create_room"
        self._pending_room_action: tuple[str, dict, str | None] | None = None
        self._snapshot: dict[str, Any] | None = None
        self._result_id: str | None = None
        self._dismissed_result: str | None = None
        self._leaving = False
        self._closing = False
        self._hosting = False
        self._hosted_port: int | None = None
        self._discovery_results: set[tuple[str, int, str]] = set()

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName("header")
        header.setFixedHeight(72)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(32, 12, 32, 12)
        header_layout.addWidget(label("三 人 斗 地 主", "brand"))
        header_layout.addWidget(label("中国传统 · 局域网对局", "eyebrow"))
        header_layout.addStretch()
        self.identity_label = label("欢迎入席", "muted")
        header_layout.addWidget(self.identity_label)
        outer.addWidget(header)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        self.pages: dict[str, QWidget] = {}
        self._build_menu()
        self._build_nickname()
        self._build_create()
        self._build_join()
        self._build_lobby()
        self.table_page = TablePage()
        self._register("table", self.table_page)
        self.table_page.action_requested.connect(self._table_action)
        self._build_result()
        self.status_label = label("三名真人，各自操作；同一局域网即可相聚。", "status")
        self.status_label.setFixedHeight(46)
        outer.addWidget(self.status_label)
        self.setCentralWidget(central)
        self._show("main_menu")

        self.connection.connected.connect(self._on_connected)
        self.connection.snapshot_changed.connect(self._on_snapshot)
        self.connection.disconnected.connect(self._on_disconnected)
        self.connection.error.connect(self._error)
        self.connection.busy_changed.connect(lambda _busy: self._refresh_controls())
        self.connection.action_finished.connect(self._on_action_finished)
        self.server.ready.connect(self._server_ready)
        self.server.error.connect(self._server_error)
        self.server.starting_changed.connect(lambda _starting: self._refresh_controls())
        self.discovery.found.connect(self._discovered)
        self.discovery.finished.connect(self._discovery_finished)
        self.discovery.error.connect(self._error)

    def _register(self, name: str, page: QWidget) -> None:
        page.setObjectName(name)
        self.pages[name] = page
        self.stack.addWidget(page)

    def _show(self, name: str) -> None:
        self.stack.setCurrentWidget(self.pages[name])

    def _form_page(self, name: str, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 24, 0, 24)
        layout.addStretch()
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(650)
        body = QVBoxLayout(panel)
        body.setContentsMargins(36, 28, 36, 28)
        body.setSpacing(16)
        body.addWidget(label(title, "pageTitle"))
        body.addWidget(label(subtitle, "muted", wrap=True))
        layout.addWidget(panel, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        self._register(name, page)
        return page, body

    def _back_button(self, layout: QVBoxLayout) -> None:
        back = button("返回主菜单", "back_menu")
        back.clicked.connect(lambda: self._show("main_menu"))
        layout.addWidget(back)

    def _build_menu(self) -> None:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(110, 70, 110, 70)
        row.setSpacing(96)
        intro = QVBoxLayout()
        intro.addStretch()
        intro.addWidget(label("一副好牌，一桌老友", "eyebrow"))
        intro.addWidget(label("三人入席\n好戏开局", "hero"))
        intro.addSpacing(24)
        intro.addWidget(label("54张标准牌 · 经典叫分制\n三名真人 · 同一局域网", "muted"))
        intro.addStretch()
        row.addLayout(intro, 1)
        panel = QFrame()
        panel.setObjectName("panel")
        panel.setFixedWidth(360)
        menu = QVBoxLayout(panel)
        menu.setContentsMargins(32, 40, 32, 40)
        menu.setSpacing(20)
        menu.addWidget(label("开始一桌", "pageTitle"))
        menu.addSpacing(10)
        self.menu_create_button = button("创建房间", "menu_create", primary=True)
        self.menu_join_button = button("房间号加入", "menu_join")
        exit_button = button("退出游戏", "menu_exit")
        menu.addWidget(self.menu_create_button)
        menu.addWidget(self.menu_join_button)
        menu.addWidget(exit_button)
        menu.addStretch()
        menu.addWidget(label("全程静音，专心打牌。", "muted"))
        self.menu_create_button.clicked.connect(lambda: self._choose("create_room"))
        self.menu_join_button.clicked.connect(lambda: self._choose("join_room"))
        exit_button.clicked.connect(self.close)
        row.addWidget(panel)
        self._register("main_menu", page)

    def _choose(self, destination: str) -> None:
        self._destination = destination
        if self.nickname:
            self._show(destination)
        else:
            self._show("nickname")
            self.nickname_input.setFocus()

    def _build_nickname(self) -> None:
        _, body = self._form_page(
            "nickname", "先认识一下", "本次启动使用这个昵称。同名累计积分保存在房主电脑。"
        )
        self.nickname_input = QLineEdit()
        self.nickname_input.setObjectName("nickname_input")
        self.nickname_input.setPlaceholderText("填写2～12个字符的昵称")
        self.nickname_input.setMaxLength(30)
        body.addWidget(self.nickname_input)
        body.addWidget(label("头像在入座时由系统分配。", "muted"))
        self.nickname_continue_button = button("确认昵称，继续", "nickname_continue", primary=True)
        body.addWidget(self.nickname_continue_button)
        self.nickname_continue_button.clicked.connect(self._set_nickname)
        self.nickname_input.returnPressed.connect(self._set_nickname)
        self._back_button(body)

    def _set_nickname(self) -> None:
        try:
            self.nickname = normalize_nickname(self.nickname_input.text())[0]
        except IdentityError as exc:
            self._error(str(exc))
            return
        self.identity_label.setText(self.nickname)
        self._show(self._destination)
        self.status_label.setText("昵称已确认，请创建房间或连接房主。")

    def _build_create(self) -> None:
        _, body = self._form_page(
            "create_room", "创建房间", "房主电脑提供本桌服务，另外两位输入房间号加入。"
        )
        self.create_local_checkbox = QCheckBox("在本机启动房主服务器")
        self.create_local_checkbox.setChecked(True)
        body.addWidget(self.create_local_checkbox)
        form = QFormLayout()
        self.create_host = QLineEdit("127.0.0.1")
        self.create_host.setObjectName("create_host")
        self.create_host.setEnabled(False)
        self.create_port = QSpinBox()
        self.create_port.setObjectName("create_port")
        self.create_port.setRange(1024, 65535)
        self.create_port.setValue(8765)
        form.addRow("服务器IP", self.create_host)
        form.addRow("端口", self.create_port)
        body.addLayout(form)
        self.create_local_checkbox.toggled.connect(
            lambda checked: self.create_host.setEnabled(not checked)
        )
        body.addWidget(label("已有运行中的服务器，可取消勾选后填写地址。", "muted", wrap=True))
        self.create_button = button("创建并入座", "create_button", primary=True)
        self.create_button.clicked.connect(self._create_room)
        body.addWidget(self.create_button)
        self._back_button(body)

    def _create_room(self) -> None:
        if not self.nickname:
            self._choose("create_room")
            return
        self._pending_room_action = ("create_room", {"nickname": self.nickname}, None)
        if self.create_local_checkbox.isChecked():
            self._hosting = True
            self.status_label.setText("正在启动本机服务器…")
            self.server.start(self.create_port.value())
        else:
            self._connect_for_room(self.create_host.text().strip(), self.create_port.value())

    def _server_ready(self, host: str, port: int) -> None:
        self._hosting = False
        self._hosted_port = port
        self._connect_for_room(host, port)

    def _server_error(self, reason: str) -> None:
        self._hosting = False
        self._pending_room_action = None
        self._error(reason)
        self._refresh_controls()

    def _build_join(self) -> None:
        _, body = self._form_page(
            "join_room", "找到朋友的那一桌", "填写房间号搜索；也可以直接输入房主IP和端口。"
        )
        form = QFormLayout()
        self.join_room = QLineEdit()
        self.join_room.setObjectName("join_room_input")
        self.join_room.setMaxLength(6)
        self.join_room.setPlaceholderText("6位房间号")
        self.join_host = QLineEdit()
        self.join_host.setObjectName("join_host")
        self.join_host.setPlaceholderText("例如 192.168.1.8")
        self.join_port = QSpinBox()
        self.join_port.setRange(1, 65535)
        self.join_port.setValue(8765)
        self.join_port.setObjectName("join_port")
        form.addRow("房间号", self.join_room)
        form.addRow("房主IP", self.join_host)
        form.addRow("端口", self.join_port)
        body.addLayout(form)
        search_row = QHBoxLayout()
        self.discovery_button = button("搜索局域网房间", "discover_button")
        self.discovery_choices = QComboBox()
        self.discovery_choices.setMinimumWidth(250)
        self.discovery_choices.setPlaceholderText("选择发现的房主")
        self.discovery_choices.currentIndexChanged.connect(self._choose_discovery)
        search_row.addWidget(self.discovery_button)
        search_row.addWidget(self.discovery_choices, 1)
        body.addLayout(search_row)
        self.discovery_button.clicked.connect(self._discover)
        self.join_button = button("加入并入座", "join_button", primary=True)
        self.join_button.clicked.connect(self._join_room)
        body.addWidget(self.join_button)
        self._back_button(body)

    def _room_number(self) -> str | None:
        room_id = self.join_room.text().strip()
        if len(room_id) != 6 or not room_id.isascii() or not room_id.isdecimal():
            self._error("请填写6位数字房间号，保留前导零。")
            return None
        return room_id

    def _discover(self) -> None:
        room_id = self._room_number()
        if room_id is None:
            return
        self._discovery_results.clear()
        self.discovery_choices.clear()
        self.discovery_button.setEnabled(False)
        self.status_label.setText("正在搜索局域网房间…")
        self.discovery.search(room_id)

    def _discovered(self, host: str, port: int, instance: str) -> None:
        result = host, port, instance
        if result not in self._discovery_results:
            self._discovery_results.add(result)
            self.discovery_choices.addItem(f"{host}:{port}", (host, port))

    def _choose_discovery(self, index: int) -> None:
        result = self.discovery_choices.itemData(index)
        if result:
            self.join_host.setText(result[0])
            self.join_port.setValue(result[1])

    def _discovery_finished(self) -> None:
        self.discovery_button.setEnabled(True)
        self.status_label.setText(
            "已找到房间，请核对房主地址后加入。"
            if self._discovery_results
            else "未发现房间，请手填房主IP、端口；确认双方在同一局域网。"
        )

    def _join_room(self) -> None:
        room_id = self._room_number()
        if room_id is None:
            return
        if not self.join_host.text().strip():
            self._discover()
            return
        self._pending_room_action = ("join_room", {"nickname": self.nickname}, room_id)
        self._connect_for_room(self.join_host.text().strip(), self.join_port.value())

    def _connect_for_room(self, host: str, port: int) -> None:
        if not host:
            self._pending_room_action = None
            self._error("请填写有效的房主IP或主机名。")
            return
        self.status_label.setText(f"正在连接 {host}:{port}…")
        self.connection.connect_to(host, port)
        self._refresh_controls()

    def _on_connected(self) -> None:
        pending = self._pending_room_action
        self._pending_room_action = None
        if pending is not None:
            action, payload, room_id = pending
            self.connection.send_action(action, payload, room_id=room_id)
        self._refresh_controls()

    def _build_lobby(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(72, 28, 72, 28)
        layout.setSpacing(18)
        head = QHBoxLayout()
        self.room_title = label("房间", "pageTitle")
        head.addWidget(self.room_title)
        head.addStretch()
        self.room_address = label("", "muted")
        self.room_address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        head.addWidget(self.room_address)
        layout.addLayout(head)
        address_row = QHBoxLayout()
        address_row.addWidget(label("分享给同一局域网的朋友", "muted"))
        self.share_address_combo = QComboBox()
        self.share_address_combo.setMinimumWidth(420)
        self.share_address_combo.setObjectName("share_address")
        self.copy_room_button = button("复制房号与地址", "copy_room")
        self.copy_room_button.clicked.connect(self._copy_room_address)
        address_row.addWidget(self.share_address_combo, 1)
        address_row.addWidget(self.copy_room_button)
        layout.addLayout(address_row)
        self.lobby_hint = label("等待三位玩家入座", "muted")
        layout.addWidget(self.lobby_hint)
        layout.addSpacing(18)
        seats = QHBoxLayout()
        seats.setSpacing(24)
        self.player_panels: list[tuple[QLabel, QLabel, QLabel]] = []
        for index in range(3):
            panel = QFrame()
            panel.setObjectName("panel")
            body = QVBoxLayout(panel)
            body.setContentsMargins(26, 24, 26, 24)
            body.setSpacing(14)
            avatar = AvatarWidget(index)
            name = label("等待入座", "pageTitle")
            name.setStyleSheet("font-size:21px; font-weight:600;")
            name.setWordWrap(True)
            name.setAlignment(Qt.AlignmentFlag.AlignCenter)
            details = label(f"座位 {index + 1}", "muted")
            details.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ready = label("空位")
            ready.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.addWidget(avatar, alignment=Qt.AlignmentFlag.AlignHCenter)
            for widget in (name, details, ready):
                body.addWidget(widget)
            seats.addWidget(panel, 1)
            self.player_panels.append((name, details, ready))
        layout.addLayout(seats, 1)
        layout.addSpacing(24)
        controls = QHBoxLayout()
        self.lobby_leave_button = button("离开房间", "lobby_leave")
        self.lobby_ready_button = button("准备", "lobby_ready", primary=True)
        self.lobby_start_button = button("开始对局", "lobby_start", primary=True)
        self.lobby_leave_button.clicked.connect(lambda: self._action("leave_room"))
        self.lobby_ready_button.clicked.connect(self._toggle_ready)
        self.lobby_start_button.clicked.connect(lambda: self._action("start_round"))
        controls.addWidget(self.lobby_leave_button)
        controls.addStretch()
        controls.addWidget(self.lobby_ready_button)
        controls.addWidget(self.lobby_start_button)
        layout.addLayout(controls)
        self._register("lobby", page)

    def _build_result(self) -> None:
        _, body = self._form_page("result", "本局结算", "")
        self.result_heading = label("", "pageTitle")
        self.result_details = label("", wrap=True)
        self.result_details.setStyleSheet("font-size:18px; line-height:1.6;")
        self.result_scores = label("", wrap=True)
        self.result_scores.setStyleSheet(
            "font-size:18px; padding:14px; background:#123d35; border-radius:8px;"
        )
        body.addWidget(self.result_heading)
        body.addWidget(self.result_details)
        body.addWidget(self.result_scores)
        self.result_continue_button = button("返回房间大厅", "result_continue", primary=True)
        self.result_continue_button.clicked.connect(self._dismiss_result)
        body.addWidget(self.result_continue_button)

    def _dismiss_result(self) -> None:
        self._dismissed_result = self._result_id
        self._show("lobby")

    def _toggle_ready(self) -> None:
        if self._snapshot is not None:
            member = self._snapshot["players"][self._snapshot["you_seat"]]
            self._action("ready", {"ready": not member["ready"]})

    def _table_action(self, action: str, payload: dict) -> None:
        self._action(action, payload)

    def _action(self, action: str, payload: dict | None = None) -> None:
        if self.connection.send_action(action, payload or {}):
            self.status_label.setText("等待服务器确认…")

    def _on_action_finished(self, action: str, accepted: bool, reply: dict) -> None:
        if not accepted:
            self._error(reply.get("message", "操作被拒绝，请同步后重试。"))
            return
        if action == "leave_room":
            self._snapshot = None
            self._leaving = True
            self.connection.disconnect_from_server()
            self._show("main_menu")
            self.status_label.setText("已离开房间。")
        elif action in ("play", "pass"):
            self.table_page.clear_selection()
            self.status_label.setText("操作已由服务器确认。")
        elif action not in ("heartbeat", "sync"):
            self.status_label.setText("操作已确认，请按牌桌状态继续。")
        self._refresh_controls()

    def _on_snapshot(self, snapshot: dict) -> None:
        if not snapshot:
            self._snapshot = None
            return
        self._snapshot = snapshot
        self.identity_label.setText(
            f"{self.nickname}  ·  累计 {snapshot['players'][snapshot['you_seat']]['total_score']:+d} 分"
        )
        self._render_lobby(snapshot)
        if snapshot["phase"] in ("bidding", "playing"):
            self.table_page.render(snapshot, busy=self.connection.busy)
            self._show("table")
        else:
            result = snapshot.get("last_result")
            if result and result["round_id"] != self._dismissed_result:
                self._result_id = result["round_id"]
                self._render_result(snapshot, result)
                self._show("result")
            else:
                self._show("lobby")
        self._refresh_controls()

    def _render_lobby(self, snapshot: dict) -> None:
        self.room_title.setText(f"房间  {snapshot['room_id']}")
        address = self.connection.endpoint
        if (
            self._hosted_port is not None
            and self.connection.endpoint == f"127.0.0.1:{self._hosted_port}"
        ):
            addresses = lan_addresses()
            if addresses:
                choices = [
                    (f"{name} · {ip}:{self._hosted_port}", f"{ip}:{self._hosted_port}")
                    for name, ip in addresses
                ]
            else:
                choices = [(f"本机 {address}（未发现活动局域网地址）", address)]
        else:
            choices = [(address, address)]
        previous = self.share_address_combo.currentData()
        if [
            self.share_address_combo.itemData(i) for i in range(self.share_address_combo.count())
        ] != [value for _, value in choices]:
            self.share_address_combo.clear()
            for description, value in choices:
                self.share_address_combo.addItem(description, value)
            index = self.share_address_combo.findData(previous)
            if index >= 0:
                self.share_address_combo.setCurrentIndex(index)
        self.room_address.setText(f"房主地址  {address}")
        count = sum(player is not None for player in snapshot["players"])
        self.lobby_hint.setText(f"{count}/3 人已入座 · 全员准备后，由房主开始。")
        for index, (name, details, ready) in enumerate(self.player_panels):
            member = snapshot["players"][index]
            if member is None:
                name.setText("等待入座")
                details.setText(f"座位 {index + 1}")
                ready.setText("空位")
            else:
                suffix = "（你）" if index == snapshot["you_seat"] else ""
                name.setText(member["nickname"] + suffix)
                role = "房主" if index == snapshot["host_seat"] else "玩家"
                details.setText(f"{role}  ·  累计 {member['total_score']:+d} 分")
                ready.setText("● 已准备" if member["ready"] else "○ 未准备")

    def _copy_room_address(self) -> None:
        if self._snapshot is not None:
            from PySide6.QtWidgets import QApplication

            QApplication.clipboard().setText(
                f"斗地主房间号：{self._snapshot['room_id']}  服务器：{self.share_address_combo.currentData()}"
            )
            self.status_label.setText("已复制房号与地址；请选择与朋友处于同一局域网的网卡。")

    def _render_result(self, snapshot: dict, result: dict) -> None:
        if result["status"] == "aborted":
            self.result_heading.setText("本局异常结束")
            self.result_details.setText(result.get("reason", "玩家连接断开"))
            self.result_scores.setText("本局不结算积分。\n回到大厅，等三位玩家重新准备。")
            return
        self.result_heading.setText("地主获胜" if result["winner"] == "landlord" else "农民获胜")
        events = []
        if result.get("spring"):
            events.append("春天")
        if result.get("anti_spring"):
            events.append("反春天")
        self.result_details.setText(
            f"叫地主底分 {result['base_score']}  ×  最终倍数 {result['multiplier']}\n"
            f"炸弹 {result['bombs']}  ·  王炸 {result['rockets']}"
            + ("  ·  " + " / ".join(events) if events else "")
        )
        rows = []
        for seat, delta in enumerate(result["deltas"]):
            member = snapshot["players"][seat]
            nickname = member["nickname"] if member else f"座位{seat + 1}"
            rows.append(f"{nickname}    {delta:+d} 分    累计 {result['total_scores'][seat]:+d} 分")
        self.result_scores.setText("\n\n".join(rows))

    def _refresh_controls(self) -> None:
        if not hasattr(self, "status_label"):
            return
        busy = self.connection.busy
        connecting = self._pending_room_action is not None or self._hosting
        self.create_button.setEnabled(not busy and not connecting)
        self.join_button.setEnabled(not busy and not connecting)
        snapshot = self._snapshot
        if snapshot is not None:
            players = snapshot["players"]
            you = players[snapshot["you_seat"]]
            self.lobby_ready_button.setText("取消准备" if you["ready"] else "准备")
            self.lobby_ready_button.setEnabled(not busy and snapshot["phase"] == "lobby")
            self.lobby_start_button.setEnabled(
                not busy
                and snapshot["phase"] == "lobby"
                and snapshot["host_seat"] == snapshot["you_seat"]
                and all(player is not None and player["ready"] for player in players)
            )
            self.lobby_leave_button.setEnabled(not busy and snapshot["phase"] == "lobby")
            if snapshot["game"] is not None:
                self.table_page.render(snapshot, busy=busy)

    def _error(self, reason: str) -> None:
        if hasattr(self, "status_label"):
            self.status_label.setText(reason)
        if hasattr(self, "table_page") and self._snapshot and self._snapshot.get("game"):
            self.table_page.show_error(reason)

    def _on_disconnected(self, reason: str) -> None:
        self._pending_room_action = None
        self._hosting = False
        if self._leaving or self._closing:
            self._leaving = False
            return
        had_game = self._snapshot is not None and self._snapshot["phase"] in ("bidding", "playing")
        self._snapshot = None
        self._show("main_menu")
        self.status_label.setText(
            "服务器连接断开，本局中止，客户端不会结算积分。请重新加入。"
            if had_game
            else reason or "连接已关闭，请检查房主地址后重试。"
        )
        self._refresh_controls()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._snapshot is not None and self._snapshot["phase"] in ("bidding", "playing"):
            event.ignore()
            self.status_label.setText("本局正在进行，不能正常退出。请在本局结束后返回大厅退出。")
            return
        self._closing = True
        self.connection.disconnect_from_server()
        event.accept()
