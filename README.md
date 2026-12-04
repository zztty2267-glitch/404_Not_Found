# ConvenientScript 双独立子项目仓库

本仓库内部划分为两个完全独立、零相互依赖的工程子目录：

| 目录 | 项目说明 | 独立入口 | 独立测试 |
| :--- | :--- | :--- | :--- |
| [`toolbox/`](file:///d:/convientScript/toolbox/README.md) | **ConvenientBox 桌面效率工具箱**（剪贴板净化、秒记、截图瘦身、代理情景、AHK 热键、系统清理） | `toolbox\ConvenientBox.vbs` / `toolbox\cbox.ps1` | `toolbox\cbox.ps1 test` |
| [`air_mouse/`](file:///d:/convientScript/air_mouse/README.md) | **AirMouse 手机空中飞鼠**（PC 服务端 + 蓝牙 RFCOMM / WSS 证书钉扎双模 + Android 原生客户端） | `air_mouse\AirMouse.vbs` / `air_mouse\airmouse.ps1` | `air_mouse\airmouse.ps1 test` |
