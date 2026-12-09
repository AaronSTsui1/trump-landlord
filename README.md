# 三人斗地主（Trump Landlord）

Python 3.12 / PySide6 Windows 桌面游戏，支持三位真人在同一局域网联机。

## 功能

- 三名真人玩家；不提供机器人补位、聊天、音效、智能提示或自动出牌。
- 房主在本机运行服务器，另外两名玩家通过房间号和局域网地址加入。
- 服务器负责发牌、行动合法性、胜负与积分；累计积分保存在房主电脑。
- 支持叫分、经典牌型、炸弹与王炸倍数、春天/反春天结算。

## 获取与运行

目前仓库提供源码，不提供预构建的 EXE 或 ZIP。运行需要 Windows 11 x64、Python 3.12，并且三台电脑可以通过局域网互相连接。

在项目目录中创建虚拟环境、安装依赖并启动桌面客户端：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m trump_game.client
```

房主客户端可启动本机服务器并创建房间。也可以单独启动服务器：

```powershell
.\.venv\Scripts\python.exe -m trump_game.server --host 0.0.0.0 --port 8765
```

默认游戏通信使用 TCP 8765，房间发现使用 UDP 18765。发现不可用时，可在客户端手动填写房主的局域网 IPv4 地址和端口。不要将 `127.0.0.1` 或 `0.0.0.0` 当作发给其他玩家的地址。

## 使用说明

- [启动与游玩指南](docs/startup-guide.md)
- [故障排查](docs/troubleshooting.md)

## 许可

本项目采用 [GNU GPL-3.0-only](LICENSE)。
