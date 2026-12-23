<p align="center">
  <img src="docs/images/banner.svg" width="100%" alt="CS2Radar — Inventory tracking, market charts, AI reviews">
</p>

<p align="center"><b>CS2Radar</b> &nbsp; · &nbsp; <a href="./README.md">简体中文</a> &nbsp; / &nbsp; <a href="./README.en.md">English</a></p>

# How did your CS2 inventory perform against the market?

**CS2Radar** is a local dashboard for Counter-Strike 2 items. Compare asking prices with actual bids, separate inventory transfers from price movements, and check how a skin has traded over time. The demo runs without a Steam account or API keys.

**[Download for Windows x64](https://github.com/allensteveshaw/CS2Radar/releases/latest/download/CS2Radar-Windows-x64.exe)** · [Release notes and SHA-256](https://github.com/allensteveshaw/CS2Radar/releases/latest)

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/allensteveshaw/CS2Radar@0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4"><img src="https://raw.githubusercontent.com/allensteveshaw/CS2Radar/0709e285f37b29ab97a73355362881223aa1606c/CS2Radar-cover.png" width="720" alt="CS2Radar and Widget video overview"></a>
  <br>
  <strong><a href="https://cdn.jsdelivr.net/gh/allensteveshaw/CS2Radar@0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4">▶ Watch the 32-second overview</a></strong> · <a href="https://raw.githubusercontent.com/allensteveshaw/CS2Radar/0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4">Download MP4</a>
</p>

See the Windows widget, inventory gallery and optional DeepSeek analysis. The video is in Simplified Chinese.

![Live inventory gallery with selected items, quotes and trade status](docs/images/holdings.png)

> The inventory and market screenshots show selected items and actual market quotes at capture time. Prices change. The interface is in Simplified Chinese and prices are in CNY.

## Explore the dashboard

| Question | View |
| --- | --- |
| What could I sell for today? | **Inventory · 仓库** compares median listings with eligible bids. It flags trade locks, missing quotes and unknown costs. |
| Is the whole market moving? | **Market · 大盘** lets you zoom, pan and select dates. Switch between candles, a line chart and box plots of closing prices. Daily and weekly coverage depends on the provider. |
| Is a skin expensive relative to its history? | **Research · 查饰品** combines Chinese and English search, cross-market spreads, percentiles, moving averages and seven-day returns. |
| What needs a second look? | **Watchlist and signals · 自选与信号** shows price targets, trend changes, counterevidence and conditions that would invalidate a signal. Request an optional DeepSeek review. |

![Production market dashboard with a 90-day candlestick chart](docs/images/market.png)

## Desktop market widget

Click **桌面大盘** in the Windows launcher to show the market index and its recent trend. The widget is bundled and starts only when requested. Double-click for compact mode. Right-click for alerts, opacity and optional login startup.

![Desktop market chart](widget/images/preview.png) ![Compact strip](widget/images/compact.png)

The widget uses the dashboard's local feed when fresh and skips simulated quotes. It stays open after the dashboard exits. For independent updates, right-click **连接 SteamDT…** and configure your own key in the widget. Quit from the system tray.

[Download only the widget](https://github.com/allensteveshaw/CS2Radar-Widget/releases/latest/download/CS2Radar-Widget-x64.exe) · [Standalone project](https://github.com/allensteveshaw/CS2Radar-Widget) · [Widget source and build instructions](widget/README.en.md)

## Windows one-click app

Download the standalone EXE above and double-click it. The dashboard opens in your default browser. No Git, Python or Node.js installation is required. Keep the launcher open and choose **停止并退出** to stop. The initial inventory is empty. Use **演示模式** to try the demo.

- Choose **先看演示** to explore without keys or **导入我的库存** to preview an inventory. **连接行情** guides you through obtaining a SteamDT key for live quotes. No inventory is required for market charts.
- The desktop build includes a bilingual catalog and image links. AI is optional and requires separate billing consent. Keys apply without restarting. Reopen the guide anytime via **新手引导**.

![First-run guide with an illustrative chart](docs/images/welcome.png)

- The app keeps its own data and backups under `%LOCALAPPDATA%\CS2RadarDesktop`, separate from source installations. Keep that folder private. The binary is unsigned. You can verify its checksum on the release page.

## Run from source

Install Git, Python 3.12 with the Windows `py` launcher and Node.js 22 with npm. The initial installation downloads dependencies.

~~~powershell
git clone https://github.com/allensteveshaw/CS2Radar.git
cd CS2Radar
.\scripts\install.bat
.\scripts\start.bat -Demo -NoBuild
~~~

Open [the local dashboard](http://127.0.0.1:8765/). The striped banner marks demo mode. Choose **退出演示** to switch to a separate personal database. Stop the server with `.\scripts\stop.bat` and restart it with `.\scripts\start.bat`. If needed, pass `-Port 18765` to both scripts.

## Configure a source install

1. **Inventory.** Preview a public Steam inventory or import a locally saved inventory JSON or [CSV](templates/inventory-template.csv). Verify the quantities before confirming. Enter purchase costs later if needed. Estimates exclude premiums for stickers, float and special patterns.
2. **Catalog.** Run `.\.venv\Scripts\python.exe scripts\build_item_catalog.py` at the project root and restart. To cache images, optionally pass a path to a local inventory JSON outside the repository.
3. **Market data.** Set the Windows user environment variable `STEAMDT_API_KEY`, open a new terminal and restart the server. Refreshes run in batches and respect provider quotas. Check quote timestamps and platform coverage before interpreting a price.
4. **Optional AI.** Run `scripts/setup-deepseek.bat` locally. Option 2 uses Alibaba Cloud Model Studio in Beijing with `deepseek-v4.1-flash-1214`. Option 1 uses the official `deepseek-flash` API. Enable AI in Settings. The app falls back to local rules when evidence is insufficient. It reuses successful item reviews for 15 minutes when the model and inputs are unchanged.

## Privacy and limitations

- This single-user app binds to localhost and has no login screen. Keep it off the public internet. Keep databases, exports, backups and credentials private. Use demo data in issue reports.
- Online imports send a profile identifier to Steam. Price requests send item names to SteamDT. Catalogs and images can load from GitHub and Steam's CDN. Manual AI reviews send a summary to the selected provider and may incur charges. Scheduled reports use local rules.
- The app never places orders or lists items. Estimates and AI explanations can be wrong. Spreads and available bid depth affect execution.

## Development

FastAPI and SQLite serve a React, TypeScript and ECharts frontend. After installation, run these checks from the project root.

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
npm.cmd --prefix web run build
~~~

The [MIT license](LICENSE) covers the project's original code and documentation. Catalog source: [ByMykel/CSGO-API](https://github.com/ByMykel/CSGO-API). Third-party trademarks, game imagery and pricing data belong to their respective owners. This independent project is unaffiliated with Valve, Steam, SteamDT or any marketplace.
