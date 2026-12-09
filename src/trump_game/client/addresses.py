"""列出可分享的活动IPv4；多网卡由房主明确选择，不截断地址列表。"""

from __future__ import annotations

from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface


def lan_addresses() -> list[tuple[str, str]]:
    """返回(interface label, IPv4)，优先物理无线/有线，排除断开/自分配地址。"""
    found: list[tuple[int, str, str]] = []
    virtual_markers = ("vmware", "vmnet", "vethernet", "virtual", "hyper-v", "wsl", "vpn")
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if not flags & QNetworkInterface.InterfaceFlag.IsUp:
            continue
        if not flags & QNetworkInterface.InterfaceFlag.IsRunning:
            continue
        if flags & QNetworkInterface.InterfaceFlag.IsLoopBack:
            continue
        name = interface.humanReadableName()
        virtual = interface.type() == QNetworkInterface.InterfaceType.Virtual or any(
            marker in name.casefold() for marker in virtual_markers
        )
        priority = (
            2 if virtual else 0 if interface.type() == QNetworkInterface.InterfaceType.Wifi else 1
        )
        for entry in interface.addressEntries():
            address = entry.ip()
            if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            value = address.toString()
            if address.isLoopback() or value.startswith(("169.254.", "0.")):
                continue
            found.append((priority, name, value))
    return [(name, address) for _, name, address in sorted(set(found))]
