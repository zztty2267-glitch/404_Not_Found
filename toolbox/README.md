# 🧰 ConvenientBox 日常效率工具箱

将剪贴板净化、全局快捷短语、窗口置顶透明、CapsLock 超级键、灵感秒记、下载自动整理、截图瘦身、资源管理器右键工具、端口排查清理、情景模式切换**整合为统一桌面工具箱**，支持**图形控制中心 + 统一 CLI (`cbox`) + AHK 托盘热键**三位一体使用。

---

## 三种打开方式（任选其一）

1. **双击桌面/目录无黑框面板**：直接双击根目录 [ConvenientBox.vbs](file:///d:/convientScript/ConvenientBox.vbs)（或通过 `setup.ps1 -DesktopShortcuts` 生成桌面图标）。
2. **统一命令行 (`cbox`)**：运行 `.\cbox.ps1`（执行 `.\setup.ps1 -InstallProfile` 后，可在任意终端直接敲 `cbox`）。
3. **全局热键 / 托盘**（安装 AutoHotkey v2 后）：双击 `ahk\ConvenientSuite.ahk`，按 `Ctrl + Alt + B` 秒开工具箱，或双击系统托盘图标。

---

## 目录结构

```text
d:\convientScript\
├── ConvenientBox.vbs               # 无终端黑框双击启动图形化工具箱
├── cbox.ps1                        # 统一 CLI 总控入口（覆盖全部工具与体检/测试）
├── setup.ps1                       # 环境诊断、PowerShell 全局命令别名、开机自启与桌面快捷方式
├── config.json                     # 默认配置（所有模块通用）
├── config.local.example.json       # 个人配置模板（复制为 config.local.json 自定义，不入 Git）
├── ahk\                            # AutoHotkey v2 热键套件
│   ├── ConvenientSuite.ahk         # 主入口（Ctrl+Alt+B 开工具箱、托盘开关后台守护）
│   └── modules\                    # 窗口、CapsLock、快捷短语、剪贴板、秒记联动模块
├── python\                         # Python 图形面板与核心引擎
│   ├── toolbox_app.py              # ConvenientBox 图形控制中心（Tkinter 暗黑卡片面板）
│   ├── toolbox_core.py             # 状态聚合探测与安全子进程调度后端
│   ├── clipboard_purifier.py       # 剪贴板文本清洗与无损 URL 追踪参数剥离
│   ├── quick_capture.py            # 全局灵感/待办秒记浮窗 -> Markdown
│   ├── screenshot_optimizer.py     # 截图自动转 WebP/JPEG 瘦身与时间戳重命名
│   └── sync_ahk_config.py          # 将 config*.json 导出为纯 UTF-8 TSV 供 AHK 读取
├── powershell\                     # Windows PowerShell 5.1 零依赖脚本
│   ├── common\Utils.ps1            # 配置合并、高危路径护栏、回收站移动、Toast/WxPusher 通知
│   ├── organize-downloads.ps1      # 下载目录自动分拣 + 超期安装包移入回收站
│   ├── portkill.ps1                # 端口占用排查与一键结束进程（含系统关键进程保护）
│   ├── scene-mode.ps1              # 系统代理切换 + DNS 刷新 / 专注防休眠模式 / 完工通知
│   └── context-menu\               # 资源管理器右键效率工具箱（安装/卸载均在 HKCU）
└── tests\                          # Python + PowerShell 自动化对抗性测试套件
```

---

## 快速初始化

在 `d:\convientScript` 打开 PowerShell 执行：

```powershell
# 1. 环境体检
.\cbox.ps1 status

# 2. 注册终端全局命令 (cbox / portkill / scene / organize / purify / qnote / ssopt) + 桌面快捷方式
.\setup.ps1 -InstallProfile -DesktopShortcuts

# 3. 可选：安装 AutoHotkey v2 并配置开机自启（用于全局快捷键与 CapsLock 改造）
.\setup.ps1 -InstallAhk
.\setup.ps1 -InstallStartup

# 4. 可选：安装资源管理器右键效率菜单（当前用户 HKCU，无需管理员权限）
.\cbox.ps1 context-menu install
```

### 自定义个人配置
复制 `config.local.example.json` 为 `config.local.json`，按需修改邮箱、地址短语、笔记存放路径、默认代理端口、WxPusher 微信推送等。修改后在工具箱点击 **刷新/同步重载** 或执行 `python python\sync_ahk_config.py` 即生效。

---

## `cbox` 统一命令速查

```powershell
cbox                             # 打开图形化工具箱面板
cbox status                      # 一屏查看环境、代理、防休眠、右键菜单与定时任务状态
cbox note                        # 弹出置顶秒记小窗
cbox note "/t 买咖啡"             # 直接在终端追加一条待办到 Markdown
cbox purify [once|watch]         # 净化当前剪贴板或启动链接净化守护
cbox clean-downloads -DryRun     # 演练预览下载目录整理（去掉 -DryRun 真实整理）
cbox optimize-shots --dry-run    # 预览截图瘦身结果（去掉 --dry-run 真实执行）
cbox proxy toggle                # 一键开关系统代理并刷新 WinINet + DNS
cbox focus 45                    # 开启/停止 45 分钟防休眠专注模式（允许息屏）
cbox port 8080                   # 排查 8080 端口占用并询问清理
cbox context-menu install        # 安装或卸载 (uninstall) 右键效率菜单
cbox test                        # 一键跑全套 Python + PowerShell 回归测试
```

---

## 全局快捷键速查表（AutoHotkey v2）

| 分类 | 按键 / 触发词 | 功能说明 |
| :--- | :--- | :--- |
| **工具箱** | `Ctrl + Alt + B` | 打开 ConvenientBox 图形控制中心 |
| **剪贴板** | `Ctrl + Shift + V` | 净化当前剪贴板（保留代码块缩进与签名 URL）并粘贴 |
| **秒记小窗** | `Ctrl + Alt + N` | 呼出桌面居中浮窗，`Enter` 保存（`/t ` 开头记为待办） |
| **窗口效率** | `Ctrl + Alt + T` | 切换当前活动窗口“永远置顶”状态 |
| **窗口透明** | `Alt + 滚轮上下` | 调节鼠标下窗口透明度（`Alt + 中键` 一键恢复 100%） |
| **CapsLock** | 单按 `CapsLock` | 默认发送 `Esc`（可改为 `Shift` 切中英文）；`Shift + CapsLock` 切换真大写锁定 |
| **手不离区** | `CapsLock + I/J/K/L` | 上 / 左 / 下 / 右方向键（支持叠加 `Ctrl` 跳词、`Shift` 选区） |
| **手不离区** | `CapsLock + U/O/Y/P` | `Home` / `End` / `PgUp` / `PgDn` |
| **手不离区** | `CapsLock + H / N / Space` | `BackSpace` / `Delete` / `Enter` |
| **快捷短语** | `;date` `;time` `;dt` `;stamp` `;uuid` `;ip` `;gitc` | 动态展开日期时间、随机 UUID、局域网 IP 与 Git 模板 |
| **个人短语** | `;mail` `;phone` `;addr` `;sign` | 读取 `config.local.json` 安全粘贴中文/多行长文本 |
