# -*- coding: utf-8 -*-
"""
每日金价推送（微信 Server酱）—— 支持本机与 GitHub Actions 运行
数据源：
  1. 品牌金店今日金价（周大福等）—— 金投网行情接口 api.jijinhao.com
  2. 上海黄金交易所 Au99.99 / 黄金T+D、伦敦金现、COMEX —— 新浪财经接口
  3. 走势与特别注释 —— 新浪 COMEX 黄金 / 沪金主力 AU0 日K线 + 本地历史记录
SendKey 优先读环境变量 GOLD_PUSH_SENDKEY（GitHub Actions 用 secrets），
否则读同目录 config.json 的 sendkey 字段。
运行：python gold_push.py [--dry-run]
"""
import csv
import json
import os
import re
import sys
import time
import datetime
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
HISTORY_PATH = os.path.join(BASE, "gold_history.csv")
LOG_PATH = os.path.join(BASE, "gold_push.log")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

CN_TZ = datetime.timezone(datetime.timedelta(hours=8))  # 北京时间：日期/标题/去重均以此为准

# 品牌金店 -> 金投网行情代码（足金饰品零售价，元/克）
BRANDS = [
    ("周大福", "JO_42660"),
    ("周生生", "JO_42625"),
    ("老凤祥", "JO_42657"),
    ("六福珠宝", "JO_42646"),
    ("周六福", "JO_42653"),
    ("老庙黄金", "JO_42634"),
    ("菜百首饰", "JO_42638"),
    ("周大生", "JO_52678"),
    ("潮宏基", "JO_52670"),
]

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = "[%s] %s" % (ts, msg)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line, flush=True)  # CI 下同时输出到控制台，Actions 日志可见


def http_get(url, referer=None, encoding="utf-8", timeout=25):
    req = urllib.request.Request(url)
    req.add_header("User-Agent", UA)
    if referer:
        req.add_header("Referer", referer)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode(encoding, errors="replace")


def retry(fn, times=2, wait=3):
    last = None
    for _ in range(times):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(wait)
    raise last


# ---------------------------------------------------------------- 数据抓取

def fetch_brands():
    """品牌金店今日金价。q63=最新价, q2=昨收, time=更新时间戳"""
    codes = ",".join(c for _, c in BRANDS)
    txt = http_get(
        "https://api.jijinhao.com/quoteCenter/realTime.htm?codes=" + codes,
        referer="https://quote.cngold.org/",
    )
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        raise RuntimeError("品牌金价响应无法解析")
    data = json.loads(m.group(0))
    now_ms = time.time() * 1000
    out = []
    for name, code in BRANDS:
        d = data.get(code)
        if not isinstance(d, dict):
            continue
        price = float(d.get("q63") or 0)
        prev = float(d.get("q2") or 0)
        ts = int(d.get("time") or 0)
        if price <= 0:
            continue
        out.append({
            "name": name,
            "price": price,
            "chg": (price - prev) if prev > 0 else 0.0,
            "ts": ts,
            "stale": (now_ms - ts) > 24 * 3600 * 1000 if ts else True,
        })
    if not out:
        raise RuntimeError("品牌金价数据为空")
    return out


def fetch_sina(codes):
    """新浪行情。f: 0最新 4最高 5最低 6时间 7昨收/昨结 12日期（GBK 编码）"""
    txt = http_get(
        "https://hq.sinajs.cn/list=" + ",".join(codes),
        referer="https://finance.sina.com.cn/",
        encoding="gbk",
    )
    out = {}
    for line in txt.strip().splitlines():
        m = re.match(r'var hq_str_(\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        f = m.group(2).split(",")
        if len(f) < 9 or not f[0]:
            continue
        try:
            out[m.group(1)] = {
                "last": float(f[0]),
                "high": float(f[4]),
                "low": float(f[5]),
                "prev": float(f[7]),
                "date": f[12] if len(f) > 12 else "",
            }
        except ValueError:
            continue
    return out


def fetch_kline(kind, symbol, days=31):
    """
    新盘日K线。kind="global" -> COMEX 等（字段 date/open/close…）
                kind="inner" -> 沪金 AU0 等（字段 d/o/c…）
    返回按时间升序的 [{date, close}...]，取最近 days 条。
    """
    if kind == "global":
        url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
               "var%20t=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=" + symbol)
        d_key, c_key = "date", "close"
    else:
        url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/"
               "var%20t=/InnerFuturesNewService.getDailyKLine?symbol=" + symbol)
        d_key, c_key = "d", "c"
    txt = http_get(url)
    m = re.search(r"\((\[.*\])\)", txt, re.S)
    if not m:
        raise RuntimeError("K线数据无法解析: %s" % symbol)
    arr = json.loads(m.group(1))
    out = []
    for k in arr[-days:]:
        try:
            out.append({"date": k[d_key], "close": float(k[c_key])})
        except (KeyError, ValueError, TypeError):
            continue
    if not out:
        raise RuntimeError("K线数据为空: %s" % symbol)
    return out


def load_history_rows():
    if not os.path.exists(HISTORY_PATH):
        return []
    with open(HISTORY_PATH, encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r.get("date")]


# ---------------------------------------------------------------- 特别注释

def series_tags(label, price, hist, unit):
    """
    基于历史收盘价（不含今日）生成特别注释：
    近7/30个交易日新高/新低、连续3日以上涨跌。
    """
    tags = []
    for n in (7, 30):
        w = hist[-n:]
        if len(w) != n:
            continue
        lo, hi = min(w), max(w)
        if price <= lo:
            tags.append("🔻 **%s** %g %s，为**近%d个交易日最低**" % (label, price, unit, n))
            break
        if price >= hi:
            tags.append("🔺 **%s** %g %s，为**近%d个交易日最高**" % (label, price, unit, n))
            break
    diffs = [b - a for a, b in zip(hist, hist[1:])]
    streak, direction = 0, 0
    for d in reversed(diffs):
        if d < 0 and direction in (0, -1):
            direction, streak = -1, streak + 1
        elif d > 0 and direction in (0, 1):
            direction, streak = 1, streak + 1
        else:
            break
    if streak >= 3:
        word = "下跌" if direction < 0 else "上涨"
        tags.append("📉 **%s** 已连续 %d 个交易日%s" % (label, streak, word))
    return tags


def range_pos(price, hist):
    """当前价在近30日区间的位置百分比（0=最低点，100=最高点）"""
    w = hist[-30:]
    if not w:
        return None
    lo, hi = min(w), max(w)
    if hi <= lo:
        return 50.0
    return (price - lo) / (hi - lo) * 100


def brand_tags(brands, hist_rows):
    """品牌侧注释：今日最低品牌 + 基于本地记录的新高/新低"""
    tags = []
    if brands:
        low = min(brands, key=lambda b: b["price"])
        tags.append("🏷 今日品牌最低价：**%s %g 元/克**" % (low["name"], low["price"]))
    days = len(hist_rows)
    if days >= 3:
        for b in brands:
            vals = []
            for r in hist_rows[-30:]:
                try:
                    vals.append(float(r.get(b["name"]) or ""))
                except ValueError:
                    pass
            if not vals:
                continue
            if b["price"] < min(vals):
                tags.append("🔻 **%s** %g 元/克，为记录 %d 天以来最低" % (b["name"], b["price"], days))
            elif b["price"] > max(vals):
                tags.append("🔺 **%s** %g 元/克，为记录 %d 天以来最高" % (b["name"], b["price"], days))
    return tags


# ---------------------------------------------------------------- 推送内容

def fmt_chg(chg):
    if chg > 0:
        return "+%g 🔺" % chg
    if chg < 0:
        return "-%g 🔻" % abs(chg)
    return "持平"


def spark(closes, width=24):
    if len(closes) < 2:
        return ""
    vals = closes[-width:]
    lo, hi = min(vals), max(vals)
    bars = "▁▂▃▄▅▆▇█"
    if hi == lo:
        return bars[3] * len(vals)
    return "".join(bars[int((v - lo) / (hi - lo) * 7)] for v in vals)


def build_message(brands, sge, intl, gc, au0, hist_rows, errors, session):
    now = datetime.datetime.now(CN_TZ)
    today = now.strftime("%Y-%m-%d")
    md = []

    # ---- 拆分历史与今日价（K线最后一根视为今日）
    def split(series):
        closes = [k["close"] for k in series]
        if closes and series[-1]["date"] == today:
            return closes[-1], closes[:-1]
        return (closes[-1] if closes else None), closes

    gc_price, gc_hist = split(gc)
    au_price, au_hist = split(au0)
    if "hf_GC" in intl and intl["hf_GC"]["last"] > 0:
        gc_price = intl["hf_GC"]["last"]  # 用实时价覆盖K线收盘

    # ---- 特别提示
    special = brand_tags(brands, hist_rows)
    if gc_price:
        special += series_tags("COMEX黄金", gc_price, gc_hist, "美元/盎司")
    if au_price:
        special += series_tags("沪金主力", au_price, au_hist, "元/克")
    if special:
        md.append("### 📌 特别提示\n" + "\n".join("- " + s for s in special))

    # ---- 标题附加信号
    flag = ""
    for s in special:
        if "个交易日最低" in s or "个交易日最高" in s:
            flag = "｜" + re.sub(r"\*\*", "", s.split("，")[-1])
            break

    # ---- 品牌金店
    if brands:
        rows = ["| 金店 | 今日金价(元/克) | 较昨日 |", "| --- | --- | --- |"]
        for b in brands:
            label = b["name"] + (
                "（%s价）" % datetime.datetime.fromtimestamp(b["ts"] / 1000).strftime("%m-%d")
                if b["stale"] else "")
            rows.append("| %s | %g | %s |" % (label, b["price"], fmt_chg(b["chg"])))
        md.append("### 💍 品牌金店今日金价\n" + "\n".join(rows))

    # ---- 上金所
    if "gds_AU9999" in sge:
        a = sge["gds_AU9999"]
        chg = a["last"] - a["prev"]
        pct = chg / a["prev"] * 100 if a["prev"] else 0
        lines = ["- **Au99.99：%.2f 元/克**（%s，%+.2f%%）" % (a["last"], fmt_chg(chg), pct)]
        if "gds_AUTD" in sge:
            lines.append("- 黄金T+D：%.2f 元/克" % sge["gds_AUTD"]["last"])
        md.append("### 🏦 上海黄金交易所\n" + "\n".join(lines))

    # ---- 国际金价
    if "hf_XAU" in intl:
        x = intl["hf_XAU"]
        chg = x["last"] - x["prev"]
        pct = chg / x["prev"] * 100 if x["prev"] else 0
        lines = ["- **伦敦金现：%.2f 美元/盎司**（%s，%+.2f%%）" % (x["last"], fmt_chg(chg), pct)]
        if "hf_GC" in intl:
            lines.append("- COMEX 黄金：%.2f 美元/盎司" % intl["hf_GC"]["last"])
        md.append("### 🌍 国际金价\n" + "\n".join(lines))

    # ---- 走势
    trend = []
    if gc_hist:
        closes_all = gc_hist + ([gc_price] if gc_price else [])
        n = len(closes_all)
        lo, hi = min(closes_all), max(closes_all)
        trend.append("```\n%s\n```" % spark(closes_all))
        trend.append("- 近30日：最高 %.0f / 最低 %.0f 美元/盎司" % (hi, lo))
        if n >= 7:
            trend.append("- 较一周前：%+.1f%%" % ((closes_all[-1] / closes_all[-7] - 1) * 100))
        if n >= 23:
            trend.append("- 较一月前：%+.1f%%" % ((closes_all[-1] / closes_all[-23] - 1) * 100))
    pos_bits = []
    for label, price, hist in (("伦敦金", gc_price, gc_hist), ("沪金", au_price, au_hist)):
        p = range_pos(price, hist) if price else None
        if p is not None:
            pos_bits.append("%s %.0f%%" % (label, p))
    if pos_bits:
        trend.append("- 处于近30日区间位置：" + "　".join(pos_bits) + "（0%=最低点，100%=最高点）")
    if trend:
        md.append("### 📈 近30日走势（COMEX）\n" + "\n".join(trend))
        md.append("> 品牌金价为足金饰品零售参考价（含品牌溢价，一般不含工费）；节假日金店可能不调价。"
                  "沪金主力（期货）用于辅助判断国内金价趋势。")

    if errors:
        md.append("⚠️ 部分数据源异常：" + "；".join(errors))

    title = "%s %s %s" % ("金价晚报" if session == "pm" else "金价日报",
                          now.strftime("%m-%d"), WEEKDAY_CN[now.weekday()])
    if brands:
        title += " | %s%g" % (brands[0]["name"], brands[0]["price"])
    title += flag
    return title[:100], "\n\n".join(md)


# ---------------------------------------------------------------- 落盘/发送

def save_history(brands, sge, intl, session):
    today = datetime.datetime.now(CN_TZ).date().isoformat()
    all_rows = load_history_rows()
    prev = next((r for r in all_rows if r.get("date") == today), {})
    rows = [r for r in all_rows if r.get("date") != today]
    row = dict(prev)  # 保留另一时段的已推标记
    row["date"] = today
    if "gds_AU9999" in sge:
        row["sge_au9999"] = sge["gds_AU9999"]["last"]
    if "hf_XAU" in intl:
        row["xau_usd"] = intl["hf_XAU"]["last"]
    if "hf_GC" in intl:
        row["comex_gc"] = intl["hf_GC"]["last"]
    for name, _ in BRANDS:
        match = next((b for b in brands if b["name"] == name), None)
        row[name] = match["price"] if match else ""
    row["push_" + session] = datetime.datetime.now(CN_TZ).strftime("%H:%M")
    rows.append(row)
    rows.sort(key=lambda r: r["date"])
    with open(HISTORY_PATH, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["date", "sge_au9999", "xau_usd", "comex_gc"]
                           + [n for n, _ in BRANDS] + ["push_am", "push_pm"], restval="")
        w.writeheader()
        w.writerows(rows)


def send_serverchan(sendkey, title, desp):
    url = "https://sctapi.ftqq.com/%s.send" % sendkey
    data = urllib.parse.urlencode({"title": title, "desp": desp}).encode("utf-8")
    req = urllib.request.Request(url, data=data)
    req.add_header("User-Agent", UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    dry_run = "--dry-run" in sys.argv
    results = {"brands": [], "quotes": {}, "gc": [], "au0": []}
    errors = []

    def collect(label, fn, key):
        try:
            results[key] = retry(fn)
        except Exception as e:  # noqa: BLE001
            errors.append("%s(%s)" % (label, e))
            log("ERROR %s: %s" % (label, e))

    collect("品牌金店", fetch_brands, "brands")
    collect("上金所/国际", lambda: fetch_sina(["gds_AU9999", "gds_AUTD", "hf_XAU", "hf_GC"]), "quotes")
    collect("COMEX日K", lambda: fetch_kline("global", "GC", 31), "gc")
    collect("沪金日K", lambda: fetch_kline("inner", "AU0", 31), "au0")

    quotes = results["quotes"]
    sge = {k: v for k, v in quotes.items() if k.startswith("gds_")}
    intl = {k: v for k, v in quotes.items() if k.startswith("hf_")}
    hist_rows = load_history_rows()

    # 分时段去重 + 凌晨免打扰（按北京时间判断；--force 可跳过，--dry-run 预览不受限）
    # 时段：hour<15 为上午班(push_am)，之后为晚间班(push_pm)，每天早晚各推一条、互不干扰
    force = "--force" in sys.argv
    now_cn = datetime.datetime.now(CN_TZ)
    today = now_cn.date().isoformat()
    session = "am" if now_cn.hour < 15 else "pm"
    if not dry_run and not force:
        if now_cn.hour < 7:
            log("北京时间 %s 处于凌晨免打扰时段(0-7点)，本次不推送" % now_cn.strftime("%H:%M"))
            return
        today_row = next((r for r in hist_rows if r.get("date") == today), {})
        if today_row.get("push_" + session):
            log("今日(%s)%s时段已推送过，跳过" % (today, session))
            return

    if not (results["brands"] or sge or intl):
        log("所有数据源均失败，本次不推送")
        sys.exit(1)

    title, desp = build_message(results["brands"], sge, intl, results["gc"], results["au0"], hist_rows, errors, session)

    if dry_run:
        print("==== TITLE ====")
        print(title)
        print("==== DESP ====")
        print(desp)
        return

    sendkey = (os.environ.get("GOLD_PUSH_SENDKEY") or "").strip().strip("﻿")
    if not sendkey:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                sendkey = (json.load(f).get("sendkey") or "").strip().strip("﻿")
        except Exception as e:  # noqa: BLE001
            log("读取 config.json 失败: %s" % e)
            sys.exit(1)
    if not sendkey:
        log("未配置 SendKey，跳过推送")
        sys.exit(1)

    try:
        resp = send_serverchan(sendkey, title, desp)
        ok = isinstance(resp, dict) and resp.get("code") == 0
        log("推送%s: %s" % ("成功" if ok else "返回异常", json.dumps(resp, ensure_ascii=False)[:300]))
        if ok:
            save_history(results["brands"], sge, intl, session)
        else:
            sys.exit(1)
    except Exception as e:  # noqa: BLE001
        log("推送失败: %s" % e)
        sys.exit(1)


if __name__ == "__main__":
    main()
