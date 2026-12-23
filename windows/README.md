# Windows x64

[下载单文件版 / Download the standalone EXE](https://github.com/allensteveshaw/CS2Radar/releases/latest/download/CS2Radar-Windows-x64.exe)

双击运行。看板仅在本机开放，优先使用端口 8765，端口已占用时会自动选择空闲端口。浏览器未打开时可点击「打开看板」。关闭控制台会退出服务。重复启动会尝试唤起已有窗口。

### 第一次打开，选一种用法

1. **我想先试试看。** 点击「先看演示」，打开独立的模拟仓库。点击顶部的「设置我的仓库」可回到正式环境。
2. **我想知道库存值多少钱。** 点「导入我的库存」，按页面提示打开 Steam 主页并粘贴链接。预览后再确认，接着配置行情。如果不想公开库存，可选择本机库存 JSON、CSV 表格或手动登记。
3. **我只看价格。** 直接点「连接行情」。登录 [SteamDT](https://steamdt.com/)，在个人中心的 API 管理申请 API Key，参见[官方说明](https://doc.steamdt.com/)。点「填写行情密钥」，在弹出的本机窗口保存后回到看板。出现「已连通」表示收到行情数据。库存报价会按配额陆续显示。
4. **我想看 AI 解读。** 这是可选付费功能。用[百炼北京通用按量密钥](https://help.aliyun.com/zh/model-studio/get-api-key)或 [DeepSeek 官方密钥](https://platform.deepseek.com/api_keys)，保存后手动勾选费用确认并启用。只有手动请求时才调用。AI 关闭时本地规则仍然可用。

每一步都能跳过。以后点右上角「新手引导」继续，桌面控制台也有同名按钮。程序已内置来自 [ByMykel/CSGO-API](https://github.com/ByMykel/CSGO-API) 的公共中英文目录和图片链接，首次显示图片仍需要连接 Steam CDN。[目录许可](CSGO-API-LICENSE.txt)

### 桌面大盘

控制台点击「桌面大盘」即可显示组件。双击切换极简或完整模式，右键可设置提醒、鼠标穿透或退出。误开穿透时可从托盘菜单取消。组件和主程序可以分别退出。

组件优先读取本地非演示行情，控制台只传入回环服务端口。关闭控制台后，组件需要单独配置 SteamDT 密钥或已有的 `STEAMDT_API_KEY` 才能继续直连。组件文件、独立凭据和缓存放在 `%LOCALAPPDATA%\CS2RadarWidget`，与仓库数据库分开。[组件说明](../widget/README.md)

从源码打包时需要 Visual Studio 2022 的 C++ x64 工具和 Windows SDK。运行 `windows\build.ps1` 将测试、编译并内嵌组件。运行 `windows\smoke.ps1` 可在临时目录检查全新安装、组件二进制一致性、真实模式接口结构和演示隔离。

### 常见问题

- **找不到密钥窗口。** 在任务栏切回 CS2Radar 桌面控制台。行情和 AI 分开填写，无需 Steam 密码、Cookie、交易链接。密钥由当前 Windows 用户的 DPAPI 加密保存，修改后自动生效。
- **没有报价。** 看「新手引导 → 连接行情」的状态。额度用完时等窗口恢复；密钥被拒绝时先核对来源和复制内容。不要连续刷新。
- **升级后找不到入口。** 先退出旧版，再打开新 EXE。已有库存会直接打开总览，「新手引导」随时可用。
- 数据库位于 `%LOCALAPPDATA%\CS2RadarDesktop\data`，备份位于同级 `backups`。升级只替换 EXE。迁移前请先备份，并在停止应用后复制文件。不要分享数据目录或凭据。
- 软件未签名。请从本仓库 Releases 下载，核对校验文件后使用。

## Verify / 校验

~~~powershell
Get-FileHash .\CS2Radar-Windows-x64.exe -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
~~~

Compare the calculated hash against the release. The binary is unsigned.

## Build and test / 构建与测试

Run in the repository root on Windows x64 with Python 3.12 and Node.js 22.

~~~powershell
.\scripts\install.bat
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File windows\build.ps1
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File windows\smoke.ps1
~~~

The build fetches a pinned MIT-licensed public catalog and bundles the generated name and image-link index alongside the frontend, schema, code, icon and runtime. Outputs are written to `windows/dist`. The smoke test launches the EXE with a temporary local profile, no browser auto-launch and a system-only PATH. It checks startup, frontend assets, single-instance behavior, a simulated inventory, backups, persistence and shutdown. It does not contact paid providers.

Launch with `--no-browser` to keep the service window without opening a browser tab. The desktop app keeps its database and credentials separate from source installs. To stop the server, choose **停止并退出** in the launcher.
