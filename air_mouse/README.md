# 空中飞鼠（AirMouse）独立工程

手机 120Hz 陀螺仪空中飞鼠 + 无线中文输入服务端与 Android 原生客户端。与 `toolbox/` 完全独立、零依赖解耦。

## 目录结构

```text
air_mouse/
├── airmouse.ps1         # PowerShell CLI (start / stop / qr / status / run / test)
├── AirMouse.vbs         # Windows 无黑框双击后台启动器
├── config.json          # 飞鼠默认配置（默认蓝牙+加密Wi-Fi双模、禁用0.0.0.0）
├── server/              # PC 端服务端与蓝牙/TLS/Win32 输入模块
│   ├── air_mouse_server.py
│   ├── air_mouse_config.py
│   ├── air_mouse_bt.py
│   ├── air_mouse_tls.py
│   ├── air_mouse_engine.py
│   ├── win_input.py
│   └── air_mouse_web/   # iPhone / Safari Web 客户端资源
├── android_client/      # Android 原生双模客户端（Bluetooth RFCOMM + WSS 证书钉扎）
└── tests/               # 飞鼠独立自动化测试套件
```

## 快速使用

```powershell
cd d:\convientScript\air_mouse

# 启动双模服务（蓝牙直连 + 自动热点/单网卡 WSS 加密通道）
.\airmouse.ps1 start

# 校园网严格隔离：仅启动蓝牙直连（0 网络端口暴露）
.\airmouse.ps1 start --mode bluetooth

# 查看连接二维码、证书指纹与蓝牙状态 / 停止服务 / 运行测试
.\airmouse.ps1 qr
.\airmouse.ps1 stop
.\airmouse.ps1 test
```
