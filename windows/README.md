# Windows x64

[下载单文件版 / Download the standalone EXE](https://github.com/allensteveshaw/CS2Radar/releases/latest/download/CS2Radar-Windows-x64.exe)

双击运行。看板仅在本机开放，优先使用端口 8765，端口已占用时会自动选择空闲端口。浏览器未打开时可点击「打开看板」。关闭控制台会退出服务。重复启动会尝试唤起已有窗口。

- 首次启动是空库存。网页右上角的演示入口使用独立模拟库。
- 点击「下载图鉴」获取公共目录。下载完成后停止并重开程序。该操作访问 GitHub，物品图片可能来自 Steam CDN。
- 点击「配置密钥」分别配置 SteamDT 及可选的按量 AI 接口。输入后重启。桌面版使用当前 Windows 用户的 DPAPI 加密存储，独立于源码版的凭据。若切换供应商，请先暂停 AI 并重新填写对应密钥。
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

The build includes the production frontend, schema, application code, icon and runtime. Outputs are written to `windows/dist`. The smoke test launches the EXE with a temporary local profile, no browser auto-launch and a system-only PATH. It checks startup, frontend assets, single-instance behavior, a simulated inventory, backups, persistence and shutdown. It does not contact paid providers.

Launch with `--no-browser` to keep the service window without opening a browser tab. The desktop app keeps its database and credentials separate from source installs. To stop the server, choose **停止并退出** in the launcher.
