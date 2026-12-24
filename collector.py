#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
永恒之塔2（台服）基纳金价监控采集器
数据源：https://www.dd373.com/s-r0f5te.html
监控范围：天族 18 个区 + 魔族 18 个区，共 36 个区
指标口径：
  - 最新金价 / 最低价 = 该区「比例最佳」排序下在售基纳商品中最低的「1万基纳=多少元」
    （由商品标题的 元/万基纳 精确计算，保留 8 位小数）
  - 每日金价 = 当日各小时采集到的最低价的算术平均
"""

import argparse
import gzip
import json
import os
import random
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVERS_FILE = os.path.join(BASE_DIR, "servers.json")
DB_FILE = os.path.join(BASE_DIR, "kinah.db")
DATA_JS = os.path.join(BASE_DIR, "data.js")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
}

TITLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*万基纳\s*=\s*(\d+(?:\.\d+)?)\s*元")
PER_YUAN_RE = re.compile(r"1元=([\d.]+)万基纳")
PAGE_UNIT_RE = re.compile(r"1万基纳=([\d.]+)元")
DETAIL_RE = re.compile(r'href="(/detail-([A-Za-z0-9-]+)\.html)"')
GOODS_TIME_RE = re.compile(r"^DB(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})")


CST = timezone(timedelta(hours=8))  # GitHub Actions runner 为 UTC，强制按北京时间记录


def now_str():
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def load_servers():
    with open(SERVERS_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    result = []
    for faction, finfo in cfg["factions"].items():
        for s in finfo["servers"]:
            result.append({
                "id": s["id"],
                "faction": faction,
                "num": s["num"],
                "name": s["name"],
                "short": s["short"],
                "area_code": finfo["code"],
                "code": s["code"],
                "url": "https://www.dd373.com/s-r0f5te-c-pccpee-%s-%s.html" % (finfo["code"], s["code"]),
                "faction_url": finfo["page"],
            })
    return result


def server_url(s):
    return "https://www.dd373.com/s-r0f5te-c-pccpee-%s-%s.html" % (s["area_code"], s["code"])


def fetch_html(session, url, referer, retries=3):
    last_err = None
    for attempt in range(retries):
        try:
            h = dict(HEADERS)
            h["Referer"] = referer
            r = session.get(url, headers=h, timeout=20)
            raw = r.content
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            text = raw.decode("utf-8", "ignore")
            blocked = ("aliyunCaptcha" in text or "waf_nc" in text or len(text) < 30000)
            if not blocked and "goods-list-item" in text:
                return text
            last_err = "WAF/空页面 len=%d" % len(text)
            if r.status_code != 200:
                last_err = "HTTP %d" % r.status_code
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
        if attempt < retries - 1:
            time.sleep(3 * (attempt + 1) + random.random())
            try:
                session.get("https://www.dd373.com/s-r0f5te.html",
                            headers=dict(HEADERS, Referer="https://www.dd373.com/"), timeout=15)
            except Exception:
                pass
    raise RuntimeError(last_err or "抓取失败")


def parse_items(html):
    """解析页面上的基纳商品条目，返回按精确单价升序排列的列表"""
    chunks = html.split('<div class="goods-list-item">')[1:]
    items = []
    for ch in chunks:
        # 每个商品块截止到下一个商品块或分页区域
        m_title = TITLE_RE.search(ch)
        if not m_title:
            continue
        wan, yuan = float(m_title.group(1)), float(m_title.group(2))
        if wan <= 0 or yuan <= 0:
            continue
        unit = yuan / wan  # 元 / 万基纳
        per_yuan = wan / yuan
        m_py = PER_YUAN_RE.search(ch)
        m_pu = PAGE_UNIT_RE.search(ch)
        m_det = DETAIL_RE.search(ch)
        detail_url = ("https://www.dd373.com" + m_det.group(1)) if m_det else ""
        goods_no = m_det.group(2) if m_det else ""
        posted_at = ""
        mt = GOODS_TIME_RE.match(goods_no)
        if mt:
            posted_at = "%s-%s-%s %s:%s:%s" % mt.groups()
        # 只保留基纳商品
        if "基纳" not in ch:
            continue
        items.append({
            "unit": round(unit, 8),
            "per_yuan": round(per_yuan, 4),
            "page_unit": float(m_pu.group(1)) if m_pu else round(unit, 4),
            "page_per_yuan": float(m_py.group(1)) if m_py else round(per_yuan, 4),
            "wan": wan,
            "yuan": yuan,
            "title": "%g万基纳=%.2f元" % (wan, yuan),
            "url": detail_url,
            "goods_no": goods_no,
            "posted_at": posted_at,
        })
    items.sort(key=lambda x: x["unit"])
    return items


def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS ticks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        day TEXT NOT NULL,
        hour TEXT NOT NULL,
        server_id TEXT NOT NULL,
        faction TEXT NOT NULL,
        server_name TEXT NOT NULL,
        min_price REAL NOT NULL,
        avg_price REAL NOT NULL,
        max_price REAL NOT NULL,
        best_per_yuan REAL NOT NULL,
        page_unit REAL NOT NULL,
        item_count INTEGER NOT NULL,
        best_title TEXT,
        best_url TEXT,
        best_goods_no TEXT,
        best_posted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_ticks_sid_ts ON ticks(server_id, ts);
    CREATE INDEX IF NOT EXISTS idx_ticks_day ON ticks(day);
    CREATE TABLE IF NOT EXISTS daily (
        day TEXT NOT NULL,
        server_id TEXT NOT NULL,
        faction TEXT NOT NULL,
        server_name TEXT NOT NULL,
        avg_min_price REAL NOT NULL,
        min_price REAL NOT NULL,
        max_price REAL NOT NULL,
        avg_item_price REAL NOT NULL,
        snapshots INTEGER NOT NULL,
        goods_samples INTEGER NOT NULL,
        PRIMARY KEY (day, server_id)
    );
    CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL,
        ok INTEGER NOT NULL,
        total INTEGER NOT NULL,
        failed INTEGER NOT NULL,
        note TEXT
    );
    """)
    conn.commit()
    return conn


def recompute_daily(conn):
    """幂等重算每日金价（按当日所有采集快照的最低均价）"""
    c = conn.cursor()
    c.execute("DELETE FROM daily")
    c.execute("""
        INSERT INTO daily
        (day, server_id, faction, server_name, avg_min_price, min_price,
         max_price, avg_item_price, snapshots, goods_samples)
        SELECT day, server_id, faction, server_name,
               ROUND(AVG(min_price), 8),
               ROUND(MIN(min_price), 8),
               ROUND(MAX(min_price), 8),
               ROUND(SUM(avg_price * item_count) * 1.0 / SUM(item_count), 8),
               COUNT(*),
               SUM(item_count)
        FROM ticks
        GROUP BY day, server_id
    """)
    conn.commit()


def export_data_js(conn, servers):
    c = conn.cursor()
    smap = {s["id"]: s for s in servers}

    # 每个自然小时取该小时最后一次采集作为小时值
    c.execute("""
        SELECT t.hour, t.server_id, t.min_price, t.avg_price, t.item_count,
               t.best_per_yuan, t.best_title, t.best_url, t.ts
        FROM ticks t
        JOIN (
            SELECT hour, server_id, MAX(ts) AS mts FROM ticks GROUP BY hour, server_id
        ) x ON t.hour = x.hour AND t.server_id = x.server_id AND t.ts = x.mts
        ORDER BY t.hour, t.server_id
    """)
    hourly = [
        [r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]]
        for r in c.fetchall()
    ]

    c.execute("""
        SELECT day, server_id, avg_min_price, min_price, max_price,
               avg_item_price, snapshots, goods_samples
        FROM daily ORDER BY day, server_id
    """)
    daily = [list(r) for r in c.fetchall()]

    # 每个区最新与上一次（不同时间戳）快照
    latest, prev = {}, {}
    for s in servers:
        c.execute("""
            SELECT ts, day, min_price, avg_price, max_price, best_per_yuan,
                   page_unit, item_count, best_title, best_url, best_goods_no,
                   best_posted_at FROM ticks WHERE server_id=?
            ORDER BY ts DESC, id DESC LIMIT 2
        """, (s["id"],))
        rows = c.fetchall()
        if rows:
            r = rows[0]
            latest[s["id"]] = {
                "ts": r[0], "day": r[1], "min": r[2], "avg": r[3], "max": r[4],
                "per_yuan": r[5], "page_unit": r[6], "count": r[7],
                "title": r[8], "url": r[9], "goods_no": r[10], "posted_at": r[11],
                "faction": s["faction"], "name": s["name"], "short": s["short"],
            }
        if len(rows) > 1:
            prev[s["id"]] = {"ts": rows[1][0], "min": rows[1][2], "avg": rows[1][3]}

    # 每个区当日均价
    c.execute("""
        SELECT server_id, day, avg_min_price, min_price, snapshots
        FROM daily WHERE day = (SELECT MAX(day) FROM daily)
    """)
    today_avg = {r[0]: {"day": r[1], "avg": r[2], "min": r[3], "snaps": r[4]} for r in c.fetchall()}

    c.execute("SELECT ts, ok, total, failed, note FROM runs ORDER BY id DESC LIMIT 40")
    runs = [{"ts": r[0], "ok": r[1], "total": r[2], "failed": r[3], "note": r[4]}
            for r in c.fetchall()]

    payload = {
        "meta": {
            "generated_at": now_str(),
            "source": "https://www.dd373.com/s-r0f5te.html",
            "game": "永恒之塔2（台服）",
            "currency": "基纳",
            "unit": "元 / 万基纳",
            "server_count": len(servers),
            "factions": ["天族", "魔族"],
        },
        "servers": [
            {"id": s["id"], "faction": s["faction"], "num": s["num"],
             "name": s["name"], "short": s["short"], "url": server_url(s)}
            for s in servers
        ],
        "latest": latest,
        "prev": prev,
        "today_avg": today_avg,
        "hourly": hourly,
        "daily": daily,
        "runs": runs,
    }
    js = "window.KINAH_DATA=" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + ";\n"
    tmp = DATA_JS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(js)
    os.replace(tmp, DATA_JS)
    return len(hourly), len(daily)


def discover_servers():
    """从阵营页面动态刷新区服清单（防止官方新增/调整区服）"""
    with open(SERVERS_FILE, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    sess = requests.Session()
    changed = False
    for faction, finfo in cfg["factions"].items():
        html = fetch_html(sess, finfo["page"], "https://www.dd373.com/s-r0f5te.html")
        i = html.find("routeFuArea")
        seg = html[i:i + 12000]
        links = re.findall(r'href="(/s-r0f5te-c-pccpee-%s-([a-z0-9]+)\.html)"[^>]*>([^<]+)</a>'
                           % finfo["code"], seg)
        found = []
        for _, code, name in links:
            name = name.strip()
            m = re.search(r"(天|魔)\s*(\d+)\s*$", name)
            if not m:
                continue
            num = int(m.group(2))
            found.append({
                "id": ("T" if faction == "天族" else "M") + "%02d" % num,
                "num": num,
                "name": name,
                "short": "%s%d" % (m.group(1), num),
                "code": code,
            })
        found.sort(key=lambda x: x["num"])
        if found and found != finfo["servers"]:
            finfo["servers"] = found
            changed = True
            print("[discover] %s: %d 个区已更新" % (faction, len(found)))
        else:
            print("[discover] %s: %d 个区，无变化" % (faction, len(found)))
    if changed:
        with open(SERVERS_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    return changed


def run_collect(delay=0.45, discover=False):
    if discover:
        discover_servers()
    servers = load_servers()
    conn = init_db()
    c = conn.cursor()
    ts = now_str()
    day, hour = ts[:10], ts[:13] + ":00:00"
    sess = requests.Session()
    ok, failed = 0, []
    t0 = time.time()

    for idx, s in enumerate(servers, 1):
        url = server_url(s)
        try:
            html = fetch_html(sess, url, s["faction_url"])
            items = parse_items(html)
            if not items:
                raise RuntimeError("未解析到基纳商品")
            best = items[0]
            prices = [it["unit"] for it in items]
            c.execute("""
                INSERT INTO ticks
                (ts, day, hour, server_id, faction, server_name,
                 min_price, avg_price, max_price, best_per_yuan, page_unit,
                 item_count, best_title, best_url, best_goods_no, best_posted_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                ts, day, hour, s["id"], s["faction"], s["name"],
                best["unit"], round(sum(prices) / len(prices), 8), max(prices),
                best["per_yuan"], best["page_unit"], len(items),
                best["title"], best["url"], best["goods_no"], best["posted_at"],
            ))
            conn.commit()
            ok += 1
            print("[%02d/%02d] %-4s %-14s 最低 %.6f 元/万基纳  1元=%.2f万  在售%d条"
                  % (idx, len(servers), s["short"], s["name"], best["unit"],
                     best["per_yuan"], len(items)))
        except Exception as e:
            failed.append((s["short"], str(e)))
            print("[%02d/%02d] %-4s 失败: %s" % (idx, len(servers), s["short"], e), file=sys.stderr)
        if idx < len(servers):
            time.sleep(delay + random.random() * 0.25)

    note = "; ".join("%s:%s" % (a, b) for a, b in failed[:8]) if failed else "ok"
    c.execute("INSERT INTO runs (ts, ok, total, failed, note) VALUES (?,?,?,?,?)",
              (ts, ok, len(servers), len(failed), note))
    conn.commit()
    recompute_daily(conn)
    nh, nd = export_data_js(conn, servers)
    conn.close()
    print("完成：%d/%d 成功，耗时 %.1fs，小时点 %d，每日记录 %d，已导出 data.js"
          % (ok, len(servers), time.time() - t0, nh, nd))
    return 0 if ok == len(servers) else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="采集一轮（默认）")
    ap.add_argument("--discover", action="store_true", help="先刷新区服清单")
    ap.add_argument("--export-only", action="store_true", help="仅重算并导出 data.js")
    ap.add_argument("--delay", type=float, default=0.45, help="每个请求间隔秒数")
    args = ap.parse_args()
    if args.export_only:
        conn = init_db()
        recompute_daily(conn)
        nh, nd = export_data_js(conn, load_servers())
        conn.close()
        print("已重算并导出：小时点 %d，每日记录 %d" % (nh, nd))
        return 0
    return run_collect(delay=args.delay, discover=args.discover)


if __name__ == "__main__":
    sys.exit(main())
