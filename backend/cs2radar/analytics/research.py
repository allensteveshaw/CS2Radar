"""Descriptive, reproducible trade setups. Prices in charts are yuan; quotes in cents."""
from datetime import datetime, timedelta, timezone
from statistics import mean
from math import isfinite
import json

CN = timezone(timedelta(hours=8))


def date_cn(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(CN).date()


def series(rows):
    # The last broad candle is timestamped at every update, including intraday.
    # Keep just the latest OHLC per Shanghai date for a daily indicator.
    by_date = {}
    for r in rows:
        try:
            day = date_cn(r["time"])
            close = float(r["close"])
            if not isfinite(close) or close <= 0:
                continue
            if day not in by_date or r["time"] >= by_date[day]["time"]:
                by_date[day] = dict(r)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
    return [by_date[d] for d in sorted(by_date)]


def setup(bars, benchmark, valuation, now, *, held=False, locked=False, special=False):
    today = date_cn(now)
    closes = {date_cn(b['time']):float(b['close']) for b in series(bars) if date_cn(b['time']) < today}
    index = {date_cn(b['time']):float(b['close']) for b in series(benchmark) if date_cn(b['time']) < today}
    dates = []
    for i in range(1, 91):
        day = today - timedelta(days=i)
        if day not in closes:
            break
        dates.append(day)
    dates.reverse()
    values = [closes[d] for d in dates]
    blockers, reasons = [], []
    price = valuation.get("median_sell_price_cents")
    bid = valuation.get("quick_sale_gross_per_item_cents")
    quotes = valuation.get("platform_quotes", [])
    active = set()
    bids = []
    for quote in quotes:
        if not quote.get('included_in_median'):
            continue
        try:
            at = datetime.fromisoformat(quote['update_time'].replace("Z","+00:00"))
            if not 0 <= (datetime.fromisoformat(now.replace("Z","+00:00")) - at).total_seconds() <= 86400:
                continue
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        active.add(quote.get("platform"))
        if 0 < (quote.get('bid_price_cents') or 0) <= (quote.get('sell_price_cents') or 0) and (quote.get('bid_count') or 0) > 0:
            bids.append(quote['bid_price_cents'])
    if not price or valuation.get("stale") or len(active)<2:
        blockers.append("近 24 小时有效报价不足两个平台，或报价已过期")
    if len(values)<20:
        blockers.append("不足 20 个连续完整交易日，等待历史补齐")
    if not bid or not bids or not price or max(bids)>price or max(bids)<price*.88:
        blockers.append("求购深度不足、报价倒挂或买卖价差超过 12%")
    if special:
        blockers.append("特殊相位或款式需要单独核价")
    if locked:
        blockers.append("当前持仓尚未确认可交易")
    metrics = {"days":len(values),"fresh":len(active),"median_cents":price,"bid_cents":max(bids,default=None)}
    action, title = "wait", "暂观望"
    trigger = "等报价、求购深度与日线数据齐全后复核。"
    risk = "挂单价不代表成交价，未扣手续费，不含贴纸或特殊磨损溢价。"
    if len(values)>=20 and price:
        p = price/100
        sorted_prices = sorted(values)
        p20,p80 = (sorted_prices[round((len(values)-1)*x)] for x in (.2,.8))
        rank = sum((x<p)+.5*(x==p) for x in values)/len(values)
        ma5,ma20 = mean(values[-5:]),mean(values[-20:])
        change = values[-1]/values[-8]-1
        broad = index[dates[-1]]/index[dates[-8]]-1 if dates[-1] in index and dates[-8] in index else None
        metrics.update(rank=rank,ma5=round(ma5,2),ma20=round(ma20,2),week=change,broad=broad,
                       low=p20,high=p80,spread=(1-max(bids)/price) if bids else None)
        if broad is None:
            blockers.append("相同日期的大盘基准缺失")
        reasons.append(f"现价位于近 {len(values)} 日的 {rank:.0%} 分位，低位参考 ¥{p20:.2f}，高位参考 ¥{p80:.2f}。")
        reasons.append(f"最近完整 7 日涨跌 {change:+.1%}" + (f"，同期大盘 {broad:+.1%}。" if broad is not None else "。"))
        if abs(p/values[-1]-1)>.2:
            blockers.append("现价与最近收盘价相差超过 20%，先排查异动或报价口径")
        turning = values[-1]>values[-2]>=values[-3] and p>=ma5
        weakening = values[-1]<values[-2] and p<ma5
        trigger = f"低于 ¥{p20:.2f} 后观察连续两日止跌并收回五日均线；高于 ¥{p80:.2f} 后警惕跌破五日均线。"
        if not blockers:
            action, title = ("hold","继续持有") if held else ("wait","等待入场")
            if held and p<ma20 and change<-.08 and weakening and change<broad-.04:
                action, title = "reduce", "考虑降低仓位"
                trigger = f"周跌幅超过 8% 且跑输大盘超过 4 个百分点。若重新站上 20 日均线 ¥{ma20:.2f}，撤销减仓信号。"
            elif rank>=.8 and weakening and held:
                action, title = "trim","考虑分批止盈"
                trigger = f"高位回落，先核算扣费后是否盈利。若重新站上五日均线 ¥{ma5:.2f}，暂停减仓。"
            elif rank>=.8:
                action,title = ("hold","持有，谨防追高") if held else ("wait","高位不追")
            elif rank<=.2 and turning and broad>-.05 and change>=broad-.03:
                action,title = "buy","小仓分批低吸候选"
                trigger = f"低分位且出现止跌确认。若再跌破近三日最低收盘价 ¥{min(values[-3:]):.2f}，或大盘周跌超过 5%，放弃低吸。"
            elif rank<=.2:
                action,title="wait","低位未确认，暂不抄底"
                trigger = f"等待连续两日止跌、站回五日均线 ¥{ma5:.2f}，且大盘周跌幅小于 5%、相对落后不超过 3 个百分点。"
    if blockers:
        action,title="wait","仅观察 · 等待核实"
        trigger="先解决以下限制，再考虑买卖。"+trigger
    return {"action":action,"title":title,"metrics":metrics,"reasons":reasons,"blockers":blockers,
            "trigger":trigger,"risk":risk,"as_of":now}


def review_key(result):
    # Ignore collection time alone. Changes to inputs or restrictions invalidate a review.
    import hashlib
    snapshot = {key:value for key,value in result.items() if key != "as_of"}
    return hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()


def review_prompt(result):
    # No account, holdings list, notes, costs, identifiers or arbitrary input in the prompt.
    m = result["metrics"]
    facts = [f"量化判断为{result['title']}。",
             f"过去24小时内有{m['fresh']}个平台的有效报价。历史样本为{m['days']}个连续完整交易日。"]
    for key, label, divisor in (("median_cents","在售中位价",100),("bid_cents","有效最高求购价",100),
                                ("ma5","5日收盘均线",1),("ma20","20日收盘均线",1)):
        if m.get(key) is not None:
            facts.append(f"{label}为{m[key]/divisor:.2f}元。")
    if m.get("spread") is not None:
        facts.append(f"求购与在售中位价相差{m['spread']:.1%}。")
    facts.extend(result["reasons"])
    facts.extend(result["blockers"])
    facts.extend([result["trigger"], result["risk"]])
    return ("请用简体中文复核这一个 CS2 饰品的行情。只复用下文明确给出的数字和单位。"
            "只写结论、正反依据、等待的触发条件、失效风险。受限时只建议观察，禁止虚构指标、报价年龄、持仓成本或成交量。"
            "无需工具，不要读取文件。\n"+"\n".join(facts))


def valid_review(prompt, text):
    """Filter unsupported time spans, including platform count mistaken for days."""
    import re
    for number, unit in re.findall(r"(?<![.\d])(\d+)\s*(天|日|小时|个平台|家平台)", text):
        if unit == "天":
            unit = "日"
        if unit == "家平台":
            unit = "个平台"
        if not re.search(r"(?<![.\d])" + number + r"\s*" + unit, prompt):
            return False
    def amounts(source):
        from decimal import Decimal
        tokens = re.findall(r"(?:¥|￥)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*元", source)
        return {Decimal((a or b).replace(",","")) for a,b in tokens}
    if not amounts(text).issubset(amounts(prompt)):
        return False
    return True
