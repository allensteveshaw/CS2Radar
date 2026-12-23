<p align="center"><img src="images/preview.png" width="342" alt="CS2 market widget with a seven-day chart"></p>

# CS2Radar Widget

[简体中文](README.md) · [English](README.en.md) · [CS2Radar dashboard](https://github.com/allensteveshaw/CS2Radar)

**[Download the Windows x64 executable](https://github.com/allensteveshaw/CS2Radar-Widget/releases/latest/download/CS2Radar-Widget-x64.exe)** · [Release notes and SHA-256](https://github.com/allensteveshaw/CS2Radar-Widget/releases/latest)

Keep the CS2 market index in the corner of your desktop. Double-click to turn the chart into a single line. A native Win32 and Direct2D app for Windows 10/11 x64. No Python, Node.js or browser runtime required.

![Compact mode](images/compact.png)

Both screenshots show public market quotes at capture time. The interface is in Simplified Chinese. This independent project does not execute trades or provide investment advice.

## Quick start

1. Download the EXE to a permanent folder. The build is unsigned. Check its SHA-256 with `Get-FileHash .\CS2Radar-Widget-x64.exe` before launching it.
2. For standalone use, right-click the panel or its tray icon and select **连接 SteamDT…**. Obtain your own key from Personal Center → API Management on [SteamDT](https://www.steamdt.com/), paste it into the masked field and select **保存**. [Provider documentation](https://doc.steamdt.com/)
3. If you use CS2Radar for Windows v1.3.0 or newer, click **桌面大盘** in the launcher. The widget checks the dashboard's local market feed first, skips demo data and receives only a port number from the launcher. Configure a separate key in the widget if you want updates after closing the dashboard.

The widget uses Windows DPAPI for its own saved key. Select **移除已存密钥** in the same dialog to remove it. Without a saved key, it checks the existing user or process environment variable `STEAMDT_API_KEY`. Never enter a Steam password, cookies or an AI key. Do not publish your local data directory.

## Controls

- Drag to move. Double-click for compact mode. Click 24 hours, 7, 30 or 90 days to change the chart. Hover for sample values in Beijing time.
- Red indicates gains and green indicates losses. The headline compares with yesterday's close. The line compares the endpoints of your selected period. The weather icon summarizes the daily change.
- Right-click for opacity, position lock, click-through, pause, alerts, optional login startup and exit. Click the tray icon to restore the panel. Disable click-through from the tray menu.
- Optional notifications cover daily and short-term changes and index thresholds. They share a 30-minute cooldown. Hiding the panel keeps updates running. Locking Windows pauses them.

## Data and limits

The panel checks loopback only (default port 8765 or the port passed by CS2Radar) without a key. For direct data it uses SteamDT's HTTPS index and daily bar endpoints. The default schedule follows the observed five-minute update interval with a 45-second publication allowance. It adapts to late samples, honors Retry-After and backs off after repeated limits. Daily bars are fetched for missing history and day changes. The last quote is retained offline. Neither the update interval nor a particular API allowance is guaranteed. [MCP and direct requests share quota](https://doc.steamdt.com/9475656m0).

Settings, encrypted widget credentials, price history and limited polling diagnostics are under `%LOCALAPPDATA%\CS2RadarWidget`. To uninstall, disable login startup, exit via the tray, then remove the widget executable and its own folder. Leave the separate dashboard directory intact.

## Build and test

Use Visual Studio 2022 with C++ x64 tools and a Windows SDK that includes C++/WinRT. Run from this directory on Windows.

```bat
build.cmd test
build.cmd
out\CS2Radar-Widget-x64.exe
```

The offline tests cover scheduling and backoff. The optional `--preview` mode renders local cache data into BMP files without network access. `--check-api=8765` checks the dashboard response on loopback without reading a key or writing data. It returns 0 for the live schema, 8 for demo mode and 7 for an unavailable or invalid response.

[MIT license](LICENSE). Unaffiliated with Valve, Steam or SteamDT. Provider terms apply to market data.
