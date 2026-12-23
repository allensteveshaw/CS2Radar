<p align="center">
  <img src="docs/images/banner.svg" width="100%" alt="CS2Radar — Inventory tracking, market charts, AI reviews">
</p>

<p align="center"><b>CS2Radar</b> &nbsp; · &nbsp; <a href="./README.md">简体中文</a> &nbsp; / &nbsp; <a href="./README.en.md">English</a></p>

# 你的 CS2 仓库，跑赢大盘了吗？

**CS2Radar** 是运行在自己电脑上的 CS2 饰品看板。你可以同时查看多平台在售价和有效求购价，分清资产变化中有多少来自价格波动，有多少来自饰品转入转出。无需绑定账号或配置密钥即可体验演示版。

**[下载 Windows 64 位版](https://github.com/allensteveshaw/CS2Radar/releases/latest/download/CS2Radar-Windows-x64.exe)** · [版本说明与 SHA-256 校验](https://github.com/allensteveshaw/CS2Radar/releases/latest)

<p align="center">
  <a href="https://cdn.jsdelivr.net/gh/allensteveshaw/CS2Radar@0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4"><img src="https://raw.githubusercontent.com/allensteveshaw/CS2Radar/0709e285f37b29ab97a73355362881223aa1606c/CS2Radar-cover.png" width="720" alt="CS2Radar 与桌面大盘宣传片"></a>
  <br>
  <strong><a href="https://cdn.jsdelivr.net/gh/allensteveshaw/CS2Radar@0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4">▶ 观看 32 秒宣传片</a></strong> · <a href="https://raw.githubusercontent.com/allensteveshaw/CS2Radar/0709e285f37b29ab97a73355362881223aa1606c/CS2Radar.mp4">下载 MP4</a>
</p>

看看如何在桌面上跟踪大盘、在仓库中查价，以及用 DeepSeek 辅助分析饰品走势。

![正式版库存图鉴，显示部分饰品的多平台价格和交易状态](docs/images/holdings.png)

> 库存与大盘截图来自正式运行环境，仅展示部分饰品和截取时的市场行情。价格会随时间变化。界面为简体中文，金额以人民币显示。

## 从仓库到单品

| 想了解什么 | 去哪里看 |
| --- | --- |
| 现在卖出大概能拿到多少？ | **仓库** 对比在售中位价与有效求购估值，区分锁定、缺价和成本未知的物品。 |
| 这周是市场整体上涨吗？ | **大盘** 切换日线和周线，拖动或缩放时间区间，用箱线图比较收盘价分布。 |
| 某款皮肤最近贵不贵？ | **查饰品** 用中英文名和磨损搜索，查看跨平台价差、历史分位、均线与七日涨跌。 |
| 哪些变化值得留意？ | **自选与信号** 跟踪目标价和趋势，查看触发条件、反向证据和风险。可手动请求 DeepSeek 解读。 |

![正式版市场大盘，显示九十日 K 线和区间涨跌](docs/images/market.png)

## 桌面大盘 · Windows 小组件

在桌面控制台点击 **「桌面大盘」**，无需另装组件。完整模式显示指数和趋势，双击收起成一行，右键设置透明度、涨跌提醒或登录时启动。不会自动启动。

![桌面大盘完整模式](widget/images/preview.png)　![极简模式](widget/images/compact.png)

组件优先读取主程序的非演示行情。关闭控制台后组件会继续运行，若要独立更新，请在组件右键菜单选择「连接 SteamDT…」保存自己的行情密钥。退出组件请使用托盘菜单。

[仅下载小组件](https://github.com/allensteveshaw/CS2Radar-Widget/releases/latest/download/CS2Radar-Widget-x64.exe) · [独立开源项目](https://github.com/allensteveshaw/CS2Radar-Widget) · [组件源码与构建步骤](widget/README.md)

## Windows 一键运行

下载后双击 EXE，浏览器会自动打开。无需安装 Python、Node.js 或 Git。升级时先退出旧版，直接使用新 EXE，已有库存不会被覆盖。

- **先体验** · 点「先看演示」，无需密钥。退出后模拟数据不会混入自己的库存。
- **看我的库存** · 点「导入我的库存」，按提示粘贴 Steam 个人主页链接，预览后确认。
- **只看价格** · 点「连接行情」，跟着引导申请并保存自己的 SteamDT 密钥。图鉴已内置，无需另行下载和重启。
- **按需开 AI** · 使用独立的按量 API 密钥，需要手动确认开启。随时可从「新手引导」返回任一步。[图文指引和常见问题](windows/README.md)

![首次启动的新手引导，图表为页面自带的示例](docs/images/welcome.png)

- 数据和备份保存在 `%LOCALAPPDATA%\CS2RadarDesktop`，与源码版分开。请勿上传该目录。程序未进行代码签名，下载后可核对发布页的校验值。

## 从源码运行

准备 Windows、Git、带 `py` 启动器的 Python 3.12 和 Node.js 22（含 npm）。首次安装需要联网下载依赖。

~~~powershell
git clone https://github.com/allensteveshaw/CS2Radar.git
cd CS2Radar
.\scripts\install.bat
.\scripts\start.bat -Demo -NoBuild
~~~

打开 [本机看板](http://127.0.0.1:8765/)。顶部条纹横幅表示正在使用模拟数据。点击「退出演示」切换至独立的正式库。停止服务用 `.\scripts\stop.bat`，下次运行用 `.\scripts\start.bat`。端口冲突时可在起停命令中加 `-Port 18765`。

## 源码版配置

1. **导入仓库。** 在导入页预览公开 Steam 库存，也可使用本机 Steam 库存 JSON、[CSV 模板](templates/inventory-template.csv)或手工登记。确认物品和数量后再导入。成本可后补，特殊磨损、相位与贴纸溢价需要自行核价。
2. **启用中英文搜索。** 在仓库根目录执行 `.\.venv\Scripts\python.exe scripts\build_item_catalog.py`，下载公共目录后重启服务。可选的图片缓存见[图鉴说明](docs/ITEM_DISPLAY.md)。
3. **接入市场行情。** 在 Windows 用户环境变量中设置自己的 `STEAMDT_API_KEY` 后重新打开终端并重启服务。行情按配额分批拉取，历史长度由数据源决定。判断时请关注报价时间和覆盖平台数。
4. **可选 AI。** 双击 `scripts/setup-deepseek.bat` 在本机录入标准按量密钥。选 2 对应百炼北京的 `deepseek-v4.1-flash-1214`，选 1 对应 DeepSeek 官方 `deepseek-flash`。在设置页手动启用。数据不足时保留规则判断。相同单品的模型和分析依据未变时，15 分钟内复用上次成功解读。

## 隐私和边界

- 单用户应用，默认仅监听本机。无登录保护，请勿暴露到公网。数据库、导入文件、备份和凭证请保存在自己设备上，提交问题时使用模拟数据。
- 在线读取会向 Steam 发送目标账号标识。行情刷新会把饰品名称发送给 SteamDT。目录和图片可能从 GitHub、Steam CDN 加载。启用并请求 AI 解读时，服务会向所选供应商发送分析摘要，可能产生费用。定时日报仅使用本地规则。
- 无交易、上架和下单功能。规则和 AI 可能判断错误，买卖价差及流动性会影响实际成交。

## 开发

后端使用 FastAPI 和 SQLite，前端使用 React、TypeScript 与 ECharts。安装完成后可在根目录执行以下验证。

~~~powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
npm.cmd --prefix web run build
~~~

[MIT 许可](LICENSE)适用于本项目原创代码与文档。目录源自 [ByMykel/CSGO-API](https://github.com/ByMykel/CSGO-API)。第三方商标、饰品图和行情数据归原权利人所有。本项目与 Valve、Steam、SteamDT 及交易平台无隶属关系。
