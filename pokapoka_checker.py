#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
南筑波ゴルフ場「ぽかぽか日和」自動判定ツール（冬季集客企画「冬こそ南筑波」）
==========================================================================

【配信条件】
  前日11:59時点で、翌日 8:00〜14:00（8時台〜13時台）の間に、
  「天気が“晴れ”（快晴を含む／薄曇りは含まない）」かつ「気温が10℃以上」
  の予報が1時間以上ある場合に「ぽかぽか日和」として配信する。

【データ取得元】
  ウェザーニュース「南筑波ゴルフ場の天気」
  https://weathernews.jp/golf/kanto/ibaraki/113/

【メモ】
  ・天気は文字ではなくアイコン画像で表示されているため、アイコンの
    alt / title / src などから「晴れ」かどうかを判定する。
    判定に使った生の情報は、実行ログに必ず出力する（確認・調整用）。
  ・冬は気温が氷点下（-1 など）になるため、マイナス表記も読み取る。
"""

import json
import re
import sys
import time
from dataclasses import dataclass, asdict, field
from datetime import datetime, timedelta, timezone, date
from typing import List, Optional

from bs4 import BeautifulSoup, NavigableString

try:
    from playwright.sync_api import sync_playwright
    _PLAYWRIGHT_AVAILABLE = True
except ImportError:
    _PLAYWRIGHT_AVAILABLE = False

# ============ 設定項目 ============
TARGET_URL = "https://weathernews.jp/golf/kanto/ibaraki/113/"

# 8時台〜13時台（＝8:00〜14:00）
TARGET_HOURS = [8, 9, 10, 11, 12, 13]

# 気温の下限（℃・この値以上）
TEMP_THRESHOLD_C = 10.0

# 「晴れ」として扱う天気ラベル（薄曇り・晴れ時々曇りなどは含めない）
SUNNY_LABELS = {"晴れ", "晴", "快晴"}

# 何時間以上、条件を満たしていれば配信とするか
MIN_HIT_HOURS = 1

JST = timezone(timedelta(hours=9))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
# =================================


@dataclass
class HourlyForecast:
    target_date: date
    hour: int
    rain_mm: float
    temp_c: float
    weather: Optional[str] = None            # 判定した天気ラベル（不明ならNone）
    icon_raw: List[str] = field(default_factory=list)  # 判定に使った生の情報（ログ用）


# ---------------------------------------------------------------- 取得
def fetch_page_html(url: str = TARGET_URL, timeout: int = 60, retries: int = 4) -> str:
    last_error: Optional[Exception] = None
    for attempt in range(1, retries + 2):
        try:
            if not _PLAYWRIGHT_AVAILABLE:
                raise RuntimeError("Playwrightが導入されていません。")
            return _fetch_rendered(url, timeout)
        except Exception as e:
            last_error = e
            print(f"[WARN] ページ取得に失敗しました（{attempt}回目）: {e}", file=sys.stderr)
            if attempt <= retries:
                print("[INFO] 15秒待ってから再試行します...", file=sys.stderr)
                time.sleep(15)
    assert last_error is not None
    raise last_error


def _fetch_rendered(url: str, timeout: int) -> str:
    timeout_ms = timeout * 1000
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(user_agent=USER_AGENT)
            page.goto(url, timeout=timeout_ms, wait_until="load")
            try:
                page.wait_for_selector("text=/\\d+mm/", timeout=timeout_ms)
            except Exception:
                pass
            page.wait_for_timeout(2000)
            return page.content()
        finally:
            browser.close()


# ---------------------------------------------------------------- 解析
def _resolve_date(day_of_month: int, base_dt: datetime) -> date:
    year, month = base_dt.year, base_dt.month
    if day_of_month < base_dt.day - 3:
        month += 1
        if month > 12:
            month, year = 1, year + 1
    try:
        return date(year, month, day_of_month)
    except ValueError:
        month += 1
        if month > 12:
            month, year = 1, year + 1
        return date(year, month, day_of_month)


# ウェザーニュースの天気コード（アイコンのファイル名の数字）
WX_CODE_LABELS = {
    "100": "晴れ", "500": "快晴", "200": "くもり", "600": "うすぐもり",
    "300": "雨", "650": "小雨", "400": "雪", "430": "みぞれ",
    "550": "猛暑", "850": "大雨・嵐", "950": "大雪",
}

_WEATHER_WORD = re.compile(r"(快晴|薄曇|うす曇|晴|曇|くもり|雨|雪|霧|みぞれ|雷|あられ|ひょう)")


def _attr_texts(el) -> List[str]:
    """要素1つから、天気判定に使えそうな属性値を集める。"""
    out = []
    for key in ("alt", "title", "aria-label", "data-wx", "data-weather", "data-icon",
                "src", "data-src", "class", "id"):
        v = el.attrs.get(key) if hasattr(el, "attrs") else None
        if not v:
            continue
        if isinstance(v, list):
            v = " ".join(v)
        out.append(f"{el.name}[{key}]={v}")
    return out


def _find_row(hour_node, temp_unit_node):
    """時刻のテキストと「℃」のテキストの共通の祖先 = その1時間分の行。"""
    anc = set()
    p = temp_unit_node.parent
    while p is not None:
        anc.add(id(p))
        p = p.parent
    p = hour_node.parent
    while p is not None:
        if id(p) in anc:
            return p
        p = p.parent
    return None


def _extract_weather(row) -> (Optional[str], List[str]):
    """行の中のアイコン類から天気ラベルを推定する。"""
    raw: List[str] = []
    label: Optional[str] = None
    if row is None:
        return None, raw
    for el in row.find_all(True):
        # 数値テキストだけの要素（時刻・降水・気温・風）は天気ではない
        if el.name in ("img", "svg", "use", "image", "source", "picture", "i") or \
           any(k in el.attrs for k in ("alt", "title", "aria-label", "data-wx", "data-weather")) or \
           re.search(r"(wx|weather|icon|tenki)", " ".join(el.attrs.get("class", [])) if isinstance(el.attrs.get("class"), list) else str(el.attrs.get("class", "")), re.I):
            texts = _attr_texts(el)
            raw.extend(texts)
            if label is None:
                for key in ("alt", "title", "aria-label", "data-wx", "data-weather"):
                    v = el.attrs.get(key)
                    if v and _WEATHER_WORD.search(str(v)):
                        label = str(v).strip()
                        break
    if label is None:
        # 属性に文字が無い場合、アイコンのファイル名（天気コード）から判定する。
        # ウェザーニュース公式の天気コード表に基づく。
        for t in raw:
            m = re.search(r"/wxicon/(?:\d+/)?(\d{3})\.(?:png|svg|gif|webp)", t)
            if m:
                label = WX_CODE_LABELS.get(m.group(1), f"不明(code {m.group(1)})")
                break
    return label, raw[:8]


_TEMP_PAT = re.compile(r"^[-−‐–ー]?\d+(?:\.\d+)?$")


def _to_float(s: str) -> float:
    return float(s.replace("−", "-").replace("‐", "-").replace("–", "-").replace("ー", "-"))


def parse_hourly_forecast(html: str, base_dt: datetime) -> List[HourlyForecast]:
    soup = BeautifulSoup(html, "html.parser")
    items = []  # (text, node)
    for d in soup.descendants:
        if type(d) is NavigableString:
            t = str(d).strip()
            if t:
                items.append((t, d))
    lines = [t for t, _ in items]

    date_pat = re.compile(r"^(\d{1,2})日\([日月火水木金土]\)$")
    hour_pat = re.compile(r"^(\d{1,2})$")
    rain_pat = re.compile(r"^\d+(?:\.\d+)?$")

    results: List[HourlyForecast] = []
    current_date: Optional[date] = None
    try:
        i = lines.index("南筑波ゴルフ場の天気予報") + 1
    except ValueError:
        i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        m_date = date_pat.match(line)
        if m_date:
            current_date = _resolve_date(int(m_date.group(1)), base_dt)
            i += 1
            continue
        if line in ("5分毎", "1時間毎", "今日明日", "2週間天気", "凡例", "実況天気・観測値"):
            break
        if hour_pat.match(line) and current_date is not None and 0 <= int(line) <= 23:
            if (i + 4 < n and rain_pat.match(lines[i + 1]) and lines[i + 2] == "mm"
                    and _TEMP_PAT.match(lines[i + 3]) and lines[i + 4] == "℃"):
                row = _find_row(items[i][1], items[i + 4][1])
                weather, raw = _extract_weather(row)
                results.append(HourlyForecast(
                    current_date, int(line), float(lines[i + 1]),
                    _to_float(lines[i + 3]), weather, raw))
                if i + 6 < n and rain_pat.match(lines[i + 5]) and lines[i + 6] == "m":
                    i += 7
                else:
                    i += 5
                continue
        i += 1
    return results


# ---------------------------------------------------------------- 判定
def is_sunny(label: Optional[str]) -> bool:
    return label is not None and label.replace(" ", "").replace("　", "") in SUNNY_LABELS


def judge_pokapoka(forecasts: List[HourlyForecast], target_date: date,
                   target_hours: List[int] = TARGET_HOURS):
    checked = [f for f in forecasts if f.target_date == target_date and f.hour in target_hours]
    if not checked:
        return None, [], []
    matched = [f for f in checked if is_sunny(f.weather) and f.temp_c >= TEMP_THRESHOLD_C]
    return len(matched) >= MIN_HIT_HOURS, matched, checked


def build_message(target_date: date) -> str:
    wd = ["月", "火", "水", "木", "金", "土", "日"][target_date.weekday()]
    d = f"{target_date.month}/{target_date.day}({wd})"
    return (
        "★冬こそ南筑波★\n"
        f"明日{d}は「ぽかぽか日和」の予報です。\n"
        "日中は晴れて気温も10℃以上。冬でも日差しを浴びながら、\n"
        "気持ちよくラウンドしていただけそうです。\n"
        "防寒をしっかりして、ぜひ南筑波へお越しください。\n"
        "ご予約お待ちしております。\n"
        "\n"
        "予約・お問い合わせ：営業課予約係 TEL 029-847-7521"
    )


def run(save_json_path: str = "pokapoka_result.json") -> dict:
    now = datetime.now(JST)
    target_date = (now + timedelta(days=1)).date()
    print(f"[INFO] 実行日時(JST): {now:%Y-%m-%d %H:%M:%S}")
    print(f"[INFO] 判定対象日（翌日）: {target_date}")
    print(f"[INFO] 判定対象時間帯: {TARGET_HOURS} 時台（8:00〜14:00）")
    print(f"[INFO] 条件: 天気が晴れ/快晴 かつ 気温{TEMP_THRESHOLD_C}℃以上 が{MIN_HIT_HOURS}時間以上")

    try:
        html = fetch_page_html()
    except Exception as e:
        print(f"[ERROR] ページ取得に失敗しました: {e}")
        return _save({"status": "error", "message": f"fetch failed: {e}",
                      "target_date": str(target_date)}, save_json_path)

    forecasts = parse_hourly_forecast(html, now)
    applicable, matched, checked = judge_pokapoka(forecasts, target_date)

    if applicable is None:
        print("[WARN] 対象日・対象時間帯のデータが取得できませんでした。")
        return _save({"status": "no_data", "target_date": str(target_date)}, save_json_path)

    print("[INFO] 対象時間帯の予報値:")
    for f in checked:
        hit = " ← 該当" if (is_sunny(f.weather) and f.temp_c >= TEMP_THRESHOLD_C) else ""
        print(f"    {f.hour}時台: 天気={f.weather} 気温={f.temp_c}℃ 降水={f.rain_mm}mm{hit}")
        for r in f.icon_raw:
            print(f"        icon: {r}")

    if all(f.weather is None for f in checked):
        print("[WARN] 天気アイコンから天気を判別できませんでした。判定不可。")
        return _save({"status": "weather_unknown", "target_date": str(target_date),
                      "checked": [_dump(f) for f in checked]}, save_json_path)

    print("\n=== 判定結果: " + ("【ぽかぽか日和 配信】 ===" if applicable else "【該当なし】 ==="))
    return _save({
        "status": "ok",
        "target_date": str(target_date),
        "target_hours": TARGET_HOURS,
        "temp_threshold_c": TEMP_THRESHOLD_C,
        "applicable": applicable,
        "checked": [_dump(f) for f in checked],
        "matched_hours": [f.hour for f in matched],
        "generated_at": now.isoformat(),
        "message": build_message(target_date),
    }, save_json_path)


def _dump(f: HourlyForecast) -> dict:
    d = asdict(f)
    d["target_date"] = str(f.target_date)
    return d


def _save(result: dict, path: str) -> dict:
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    print(f"\n[INFO] 判定結果を {path} に保存しました。")
    return result


if __name__ == "__main__":
    res = run()
    sys.exit(0 if res.get("status") == "ok" else 1)
