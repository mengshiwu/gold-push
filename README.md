# 金价日报（每日早晚微信推送）

每天两条：**早报约 09:45、晚报约 20:00**（北京时间，含周末），通过 GitHub Actions 抓取金价并经 Server酱 推送到微信，不依赖本机开机。

> GitHub 定时任务在北京上午对应的时段拥堵严重（延迟可达 9~14 小时），因此早报采用「深夜排队 + 作业内睡眠到 09:45」策略绕开拥堵，详见 `.github/workflows/gold-push.yml` 内注释。

## 推送内容

- 💍 品牌金店今日足金零售价（周大福、周生生、老凤祥、六福、周六福、老庙、菜百、周大生、潮宏基）及较昨日涨跌
- 📌 特别提示：近 7/30 个交易日新高新低、连续 3 日以上涨跌、今日品牌最低价、品牌金价创记录以来新高/新低
- 🏦 上海黄金交易所 Au99.99 / 黄金T+D
- 🌍 伦敦金现 / COMEX 黄金
- 📈 近 30 日走势（Sparkline、区间位置）

## 配置

1. 微信扫码登录 [sct.ftqq.com](https://sct.ftqq.com) 获取 SendKey
2. 在仓库 **Settings → Secrets and variables → Actions → New repository secret** 添加 `SENDKEY`

## 本地手动运行

```bash
pip install -r /dev/null   # 无需第三方依赖，纯标准库
python gold_push.py --dry-run   # 只打印不发送
python gold_push.py             # 正式推送（读 config.json 的 sendkey 或环境变量 GOLD_PUSH_SENDKEY）
```

## 调整

- 推送时间 / 周末是否推送：改 `.github/workflows/gold-push.yml` 里的 `cron`（UTC 时间，北京 = UTC+8）
- 品牌、注释规则：改 `gold_push.py` 顶部的 `BRANDS` 与 `series_tags` / `brand_tags`
- 每日快照存于 `gold_history.csv`（由 Actions 自动提交回仓库），品牌新低/新高的特别提示依赖这份累积记录

## 数据来源

- 品牌金价：金投网行情接口（api.jijinhao.com）
- 上金所 / 国际实时行情、COMEX 与沪金日K线：新浪财经接口
