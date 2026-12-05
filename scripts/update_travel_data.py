#!/usr/bin/env python3
"""
每日抓取疾管署「國際旅遊疫情建議等級表」，整理成網頁用的 data/travel-alerts.json。

資料來源（政府資料開放授權條款 第1版）：
  https://data.gov.tw/dataset/10567
  CSV（近2年發布）：https://www.cdc.gov.tw/CountryEpidLevel/ExportCSV?type=1&fileName=TCDCTravelAlert.csv

用法：
  python scripts/update_travel_data.py                 # 正式：連線抓取
  python scripts/update_travel_data.py --input x.csv   # 測試：改讀本機檔案（不連網）

只使用 Python 內建模組，不需要 pip install。
"""
import argparse, csv, io, json, re, sys, urllib.request
from collections import defaultdict
from datetime import datetime, timezone, timedelta

CSV_URL = "https://www.cdc.gov.tw/CountryEpidLevel/ExportCSV?type=1&fileName=TCDCTravelAlert.csv"
OUT_PATH = "data/travel-alerts.json"
KEEP_DAYS = 730          # 只採用近 2 年內發布的通報

# 欄位別名（官方欄位名稱；保留別名以防欄位名稱大小寫或用字微調）
ALIASES = {
    "effective": ["effective", "published", "pubdate", "sent"],
    "title":     ["alert_title", "title", "headline"],
    "level":     ["severity_level", "severity", "level"],
    "disease":   ["alert_disease", "disease"],
    "zh":        ["areadesc", "area_desc", "area"],
    "en":        ["areadesc_en", "area_desc_en"],
    "iso":       ["iso3166", "iso_3166"],
    "detail":    ["areadetail", "area_detail"],
    "web":       ["web", "url", "link"],
}
LIFT_WORDS = ("解除", "取消", "lifted", "cancel", "withdrawn")


def fetch_text(url):
    req = urllib.request.Request(url, headers={"User-Agent": "INSIGHT-travel-data-bot/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8-sig", errors="replace")


def pick(row, key):
    for name in ALIASES[key]:
        for k, v in row.items():
            if k and k.strip().lower() == name:
                return (v or "").strip()
    return ""


def parse_level(text):
    """從 'Level 2: Alert'、'第二級：警示'、'2'、'Warning' 等各種寫法取出 1~3；無法判讀回傳 None。"""
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"[123]", s)
    if m:
        return int(m.group())
    low = s.lower()
    if "warning" in low or "警告" in s or "三" in s:
        return 3
    if "alert" in low or "警示" in s or "二" in s:
        return 2
    if "watch" in low or "注意" in s or "一" in s:
        return 1
    return None


def parse_date(text):
    s = (text or "").strip().replace("/", "-").replace("T", " ")
    s = re.sub(r"(Z|[+-]\d{2}:?\d{2})$", "", s).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19] if "%S" in fmt else s[:len(fmt) + 2], fmt)
        except ValueError:
            continue
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def build(rows):
    now = datetime.now()
    cutoff = now - timedelta(days=KEEP_DAYS)
    latest = {}            # (地區, 疾病) -> 最新一筆
    skipped = 0
    seen_levels = defaultdict(int)

    for row in rows:
        seen_levels[pick(row, "level")] += 1
        eff = parse_date(pick(row, "effective"))
        zh, en, iso = pick(row, "zh"), pick(row, "en"), pick(row, "iso").upper()
        disease = pick(row, "disease") or pick(row, "title")
        if not (zh or en or iso) or eff is None or eff < cutoff:
            skipped += 1
            continue
        title = pick(row, "title")
        lvl = parse_level(pick(row, "level"))
        if any(w in title.lower() for w in LIFT_WORDS):
            lvl = 0                          # 通報標題含「解除」→ 視為已解除
        if lvl is None:
            skipped += 1
            continue
        key = (iso or zh or en, disease)
        rec = {"iso": iso, "zh": zh, "en": en, "disease": disease, "level": lvl,
               "effective": eff.strftime("%Y-%m-%d"), "title": title,
               "detail": pick(row, "detail"), "web": pick(row, "web"), "_dt": eff}
        if key not in latest or eff >= latest[key]["_dt"]:
            latest[key] = rec

    by_area = {}
    for rec in latest.values():
        if rec["level"] <= 0:
            continue
        k = rec["iso"] or rec["zh"] or rec["en"]
        a = by_area.setdefault(k, {"iso": rec["iso"], "zh": rec["zh"], "en": rec["en"],
                                   "level": 0, "diseases": []})
        a["level"] = max(a["level"], rec["level"])
        a["diseases"].append({"name": rec["disease"], "level": rec["level"],
                              "effective": rec["effective"], "web": rec["web"]})
    alerts = sorted(by_area.values(), key=lambda a: (-a["level"], a["zh"]))
    for a in alerts:
        a["diseases"].sort(key=lambda d: (-d["level"], d["name"]))
    return alerts, skipped, dict(seen_levels)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", help="改讀本機 CSV 檔（測試用）")
    ap.add_argument("--out", default=OUT_PATH)
    args = ap.parse_args()

    text = open(args.input, encoding="utf-8-sig").read() if args.input else fetch_text(CSV_URL)
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        print("ERROR: CSV 沒有任何資料列，保留舊檔不更新。", file=sys.stderr)
        sys.exit(1)

    # ---- 診斷輸出：第一次執行請把這段貼回來確認格式 ----
    print("欄位：", list(rows[0].keys()))
    print("資料列數：", len(rows))
    for r in rows[:3]:
        print("樣本：", {k: (v or "")[:60] for k, v in r.items()})

    alerts, skipped, seen_levels = build(rows)
    print("severity_level 出現的值：", seen_levels)
    print(f"整理後地區數：{len(alerts)}（略過 {skipped} 筆）")
    if not alerts:
        print("ERROR: 解析後沒有任何有效通報，保留舊檔不更新（可能是欄位格式變了）。", file=sys.stderr)
        sys.exit(1)

    out = {
        "source": "衛生福利部疾病管制署－國際旅遊疫情建議等級表",
        "sourceUrl": "https://data.gov.tw/dataset/10567",
        "updatedAt": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        "count": len(alerts),
        "alerts": alerts,
    }
    import os
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("已寫入", args.out)


if __name__ == "__main__":
    main()
