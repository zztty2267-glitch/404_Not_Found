# ConvenientBox 手机空中飞鼠 Android 原生客户端

专为拉出显示器机械臂后远离键鼠场景打造的极简 Kotlin 原生客户端（~2–3MB，无 GMS 依赖，兼容所有国产 Android 机型）。

## 核心特性

1. **物理音量 +/- 键完整映射鼠标左右键（支持拖拽）**
   - 前台 `dispatchKeyEvent` 100% 拦截 `KEYCODE_VOLUME_UP` / `KEYCODE_VOLUME_DOWN` 并屏蔽系统音量条 HUD；
   - 默认 **音量+ = 左键（按下不放支持拖窗口/选文本）**、**音量- = 右键**，可在设置中一键对调或临时关闭接管。
2. **120Hz UDP 陀螺仪 + 重力矢量推流**
   - 采用 39 字节紧凑二进制帧 + HMAC-SHA256 签名直推 PC 端 `8766` UDP 端口，零队头阻塞；
   - 按住屏幕黑屏离合区或按住物理音量键即激活飞鼠，松手自动暂停防误触；支持一键切“常开模式”和双击归中。
3. **原生中文 / 语音输入直输 PC**
   - 自定义 `PcInputEditText` 直接拦截输入法 `commitText` 实时上屏中文/Emoji；空输入框按退格键直接向 PC 发送 `Backspace`。

## 获取 APK 方式（二选一）

### 方式一：GitHub Actions 云端一键出包（无需本机装 JDK/SDK）
1. 将仓库推送到你的 GitHub；
2. 打开仓库的 **Actions → Build Android AirMouse APK → Run workflow**；
3. 等待约 1~2 分钟构建完成，直接下载产物 `ConvenientBox-AirMouse-debug-apk` 传到手机安装。

### 方式二：Windows 本机编译
若本机已安装 JDK 17、Gradle 8.7 与 Android SDK（API 35），在 `android_client\` 目录运行：
```powershell
.\build_apk.ps1
```

## 使用前小贴士（国产 Android ROM）
- **连按音量键快拍冲突**：部分手机（如小米 HyperOS、OPPO ColorOS、vivo OriginOS）在系统设置中有「熄屏快拍/连按两次音量减启动相机」或全局音量快捷键，如发现偶发冲突，建议关闭该系统快捷手势。
- **单码直连**：先在电脑启动 `.\cbox.ps1 air-mouse start`（或在 ConvenientBox 主界面点「扫码」），用本 App 点右上角「扫码」扫描 **「扫码直连」** 二维码即可自动读取 IP、端口、UDP 与 Token（Android 无需安装 iPhone 用的 TLS 证书）。
