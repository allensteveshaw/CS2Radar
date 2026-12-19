# 饰品图鉴与库存核对

仓库默认显示图鉴，可切换列表。搜索同时匹配中文名、英文市场名、资产 ID 与备注。两套价格来自 SteamDT 的多平台在售中位数和 BUFF 有效在售价。两者均按当前筛选统计，忽略无有效报价的物品。特殊相位、贴纸、磨损等溢价未单独计价。

## 重建图鉴

在仓库根目录运行下面的命令。无参数即可构建公共目录。若要缓存持仓图片，可在命令末尾追加仓库外的库存 JSON 文件路径。

```powershell
.\.venv\Scripts\python.exe scripts\build_item_catalog.py
.\scripts\stop.bat
.\scripts\start.bat -NoBuild
```

可选的 extra 文件以英文市场名为键，值为相位名或空字符串。名称来自 [ByMykel CSGO-API](https://github.com/ByMykel/CSGO-API) 简体中文目录及少量本地补译，图片优先使用该份 Steam 文件中的物品图标。缓存保存在 data/catalog、data/item-catalog.json 与 data/item-images。图标按市场名展示，无法体现每件物品的全部个性化装饰。新物品可能需要重新构建缓存。缓存和个人数据不提交到 Git。

## 补录与核对

BUFF 截图补录使用增量 CSV，每件一行，asset_id 留空，备注以 [BUFF待匹配] 开头。未确认可交易前按受限处理。勿对临时项重复导入或使用全量 CSV 覆盖。Steam 预览显示拟关联的市场名和真实 ID，核对后确认。只关联新增 ID 和明确标记的同名本地项。候选成本存在歧义时停止。预览需要重新检查相同市场名的不同磨损、贴纸或相位，市场名本身无法保证身份一致。

## 验证

在 backend 运行 pytest。前端在 web 运行 npm run build 并在本机服务启动后执行 node tests/holdings.smoke.mjs。该只读测试在 jsdom 中检查构建产物的卡片、中文、搜索、筛选、列表与详情，不检查像素布局或图表绘制。
