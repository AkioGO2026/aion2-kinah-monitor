# 永恒之塔2（台服）基纳金价监控

数据源：<https://www.dd373.com/s-r0f5te.html>。覆盖天族 18 区 + 魔族 18 区，共 36 个区。

## 是什么

- `index.html`：监控看板（每分钟/每次打开读取 `data.js`）
- `collector.py`：采集脚本，抓每个区「比例最佳」排序下最低的「1万基纳=多少元」
- `.github/workflows/kinah-monitor.yml`：GitHub Actions，每小时（UTC 第 7 分 ≈ 北京时间每小时 xx:07）自动采集并提交数据
- `kinah.db`：SQLite，存小时快照 `ticks`、每日均价 `daily`、运行记录 `runs`
- `seed/kinah.db.b64`：初始数据库种子（仅当 `kinah.db` 缺失时由 workflow 还原）
- `data.js`：看板数据（由 `collector.py` 导出）

## 指标口径

- 最新金价（最低价）：该区在售基纳商品中最低的「1万基纳=多少元」，按商品标题 `X万基纳=Y元` 精确计算，保留 8 位小数
- 每日金价：当日各小时采到的最低价（每日均价取各快照最低价算术平均）
- 颜色：涨红、跌绿

## 手动跑一轮

```bash
pip install -r requirements.txt
python collector.py
```

刷新区服清单：`python collector.py --discover`

## 启用 Pages

仓库 Settings → Pages → Source 选 `Deploy from a branch`，分支 `main`、目录 `/ (root)` 保存，
稍等 1 分钟即可访问 `https://<用户名>.github.io/<仓库名>/`。
