#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
電子楽器ニュースフィード 静的サイトビルダー

9媒体のRSS/Atomを巡回し、見出し・リンク・画像・日時を集めて
単一ファイルの静的ページ dist/index.html を生成する。
海外記事の見出しと抜粋は Google Translate の無料エンドポイント (gtx) で
簡易日本語訳し、translations.json にURLキーでキャッシュする
（定期実行時は新しい記事だけ翻訳する）。

Python 3 標準ライブラリのみで動作する。
"""

import email.utils
import gzip
import html
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
DIST_DIR = BASE / "dist"
OUT_FILE = DIST_DIR / "index.html"
CACHE_FILE = BASE / "translations.json"
IMAGE_CACHE_FILE = BASE / "images.json"

MAX_ITEMS = 120
PER_SOURCE_MAX = 30  # 1媒体がフィード全体を占有しないための上限
MAX_NEW_TRANSLATIONS = 80  # 1回の実行で新規翻訳する上限（残りは次回に回す）
TRANSLATE_FAIL_LIMIT = 5  # 連続失敗が続いたらこの実行では翻訳を打ち切る
EXCERPT_LEN = 220
UA = "Mozilla/5.0 (compatible; SynthNewsBot/1.0; static-site-build)"

# ---------------------------------------------------------------------------
# 収集ソース定義
#   filter: "synth" のものはシンセ関連キーワードに合う記事だけ残す
#   strip_suffix: タイトル末尾から取り除く文字列（Google News経由の媒体名など）
# ---------------------------------------------------------------------------
GOOGLE_NEWS_SONICSTATE = (
    "https://news.google.com/rss/search?q="
    + urllib.parse.quote("site:sonicstate.com")
    + "&hl=en-US&gl=US&ceid=US:en"
)

FEEDS = [
    {
        "id": "synthanatomy",
        "name": "Synth Anatomy",
        "url": "https://synthanatomy.com/feed/",
        "site": "https://synthanatomy.com/",
        "region": "world",
    },
    {
        "id": "synthtopia",
        "name": "Synthtopia",
        "url": "https://www.synthtopia.com/feed/",
        "site": "https://www.synthtopia.com/",
        "region": "world",
    },
    {
        "id": "sonicstate",
        "name": "Sonicstate",
        "url": GOOGLE_NEWS_SONICSTATE,
        "site": "https://www.sonicstate.com/",
        "region": "world",
        "strip_suffix": " - Sonicstate",
        "note": "公開RSSがないため Google News 経由で収集（画像なし）",
    },
    {
        "id": "cdm",
        "name": "CDM",
        "url": "https://cdm.link/feed/",
        "site": "https://cdm.link/",
        "region": "world",
    },
    {
        "id": "matrixsynth",
        "name": "Matrixsynth",
        "url": "https://www.matrixsynth.com/feeds/posts/default",
        "site": "https://www.matrixsynth.com/",
        "region": "world",
    },
    {
        "id": "gearnews",
        "name": "Gearnews",
        "url": "https://www.gearnews.com/feed/",
        "site": "https://www.gearnews.com/",
        "region": "world",
        "filter": "synth",
    },
    {
        "id": "dtmstation",
        "name": "DTMステーション",
        "url": "https://www.dtmstation.com/feed",
        "site": "https://www.dtmstation.com/",
        "region": "jp",
    },
    {
        "id": "icon",
        "name": "ICON",
        "url": "https://icon.jp/feed",
        "site": "https://icon.jp/",
        "region": "jp",
        "filter": "synth",
    },
    {
        "id": "sanreco",
        "name": "サンレコ",
        "url": "https://www.snrec.jp/feed",
        "site": "https://www.snrec.jp/",
        "region": "jp",
        "filter": "synth",
    },
]

# シンセ／電子楽器関連キーワード（小文字化したタイトル＋抜粋＋カテゴリに対して照合）
SYNTH_KEYWORDS = [
    # 英語
    "synth", "modular", "eurorack", "drum machine", "sampler", "sequencer",
    "groovebox", "keyboard", "midi", "oscillator", "analog synth",
    "plugin", "vst", "daw", "effect pedal", "stompbox",
    # 日本語
    "シンセ", "モジュラー", "ユーロラック", "ドラムマシン", "サンプラー",
    "シーケンサー", "グルーブボックス", "キーボード", "プラグイン",
    "エフェクター", "音源", "オシレーター", "アナログシンセ",
    # メーカー・ブランド（電子楽器系）
    "roland", "korg", "yamaha", "moog", "elektron", "teenage engineering",
    "arturia", "novation", "sequential", "behringer", "ableton",
    "native instruments", "ik multimedia", "universal audio",
    "ローランド", "コルグ", "ヤマハ", "モーグ",
]

# リンク集タブ：メーカー公式サイト
MAKERS = [
    ("Roland", "https://www.roland.com/jp/"),
    ("KORG", "https://www.korg.com/jp/"),
    ("Yamaha", "https://jp.yamaha.com/"),
    ("Teenage Engineering", "https://teenage.engineering/"),
    ("Elektron", "https://www.elektron.se/"),
    ("Moog", "https://www.moogmusic.com/"),
    ("Sequential", "https://www.sequential.com/"),
    ("Arturia", "https://www.arturia.com/"),
    ("Novation", "https://novationmusic.com/"),
    ("Behringer", "https://www.behringer.com/"),
    ("Ableton", "https://www.ableton.com/"),
]

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "rss1": "http://purl.org/rss/1.0/",
}


# ---------------------------------------------------------------------------
# 取得・パース用ヘルパー
# ---------------------------------------------------------------------------
def fetch(url, timeout=25):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            data = gzip.GzipFile(fileobj=io.BytesIO(data)).read()
    return data


def clean_text(raw, limit=None):
    if not raw:
        return ""
    t = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = html.unescape(t)
    t = re.sub(r"\s+", " ", t).strip()
    if limit and len(t) > limit:
        t = t[:limit].rstrip() + "…"
    return t


def parse_date(s):
    if not s:
        return 0
    s = s.strip()
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return 0


def elem_text(el):
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def extract_image(item):
    """media:content / media:thumbnail / enclosure / 本文中の <img> の順に探す"""
    for mc in item.findall("media:content", NS):
        url = mc.get("url") or ""
        typ = mc.get("type") or ""
        medium = mc.get("medium") or ""
        if url and (medium == "image" or typ.startswith("image") or not typ):
            return url
    mt = item.find("media:thumbnail", NS)
    if mt is not None and mt.get("url"):
        return mt.get("url")
    enc = item.find("enclosure")
    if enc is not None and (enc.get("type") or "").startswith("image"):
        if enc.get("url"):
            return enc.get("url")
    for lnk in item.findall("atom:link", NS):
        if lnk.get("rel") == "enclosure" and (lnk.get("type") or "").startswith("image"):
            if lnk.get("href"):
                return lnk.get("href")
    blobs = []
    ce = item.find("content:encoded", NS)
    if ce is not None and ce.text:
        blobs.append(ce.text)
    desc = item.findtext("description") or item.findtext("atom:summary", default="", namespaces=NS)
    if desc:
        blobs.append(desc)
    content = item.find("atom:content", NS)
    if content is not None:
        blobs.append("".join(content.itertext()))
        raw = ET.tostring(content, encoding="unicode")
        blobs.append(raw)
    for blob in blobs:
        if not blob:
            continue
        for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)', blob):
            url = html.unescape(m.group(1))
            low = url.lower()
            if "pixel" in low or "spacer" in low or "1x1" in low:
                continue
            return url
    return ""


def parse_feed(data):
    """RSS 2.0 / RSS 1.0(RDF) / Atom を共通の辞書リストに変換する"""
    root = ET.fromstring(data)
    tag = root.tag.lower()
    items = []
    if tag.endswith("feed"):  # Atom
        for e in root.findall("atom:entry", NS):
            link = ""
            fallback = ""
            for lnk in e.findall("atom:link", NS):
                href = lnk.get("href") or ""
                if lnk.get("rel") in ("alternate", None):
                    link = href
                    break
                if not fallback:
                    fallback = href
            link = link or fallback
            date = (
                elem_text(e.find("atom:published", NS))
                or elem_text(e.find("atom:updated", NS))
            )
            summary = elem_text(e.find("atom:summary", NS))
            if not summary:
                c = e.find("atom:content", NS)
                summary = "".join(c.itertext()) if c is not None else ""
            items.append(
                {
                    "title": clean_text(elem_text(e.find("atom:title", NS))),
                    "link": link,
                    "ts": parse_date(date),
                    "desc": clean_text(summary, EXCERPT_LEN),
                    "img": extract_image(e),
                    "cats": [elem_text(c) for c in e.findall("atom:category", NS)],
                    "guid": elem_text(e.find("atom:id", NS)),
                }
            )
    else:  # RSS 2.0 / RDF
        nodes = root.findall(".//item")
        if not nodes:
            nodes = root.findall(".//rss1:item", NS)
        for it in nodes:
            title = clean_text(
                it.findtext("title")
                or it.findtext("rss1:title", default="", namespaces=NS)
            )
            link = (
                it.findtext("link")
                or it.findtext("rss1:link", default="", namespaces=NS)
                or ""
            ).strip()
            date = (
                it.findtext("pubDate")
                or it.findtext("dc:date", default="", namespaces=NS)
                or it.findtext("rss1:date", default="", namespaces=NS)
                or ""
            )
            raw_desc = (
                it.findtext("description")
                or it.findtext("rss1:description", default="", namespaces=NS)
                or ""
            )
            cats = [clean_text(c.text or "") for c in it.findall("category")]
            items.append(
                {
                    "title": title,
                    "link": link,
                    "ts": parse_date(date),
                    "desc": clean_text(raw_desc, EXCERPT_LEN),
                    "img": extract_image(it),
                    "cats": cats,
                    "guid": (it.findtext("guid") or "").strip(),
                }
            )
    return items


def synth_match(item):
    hay = (item["title"] + " " + item["desc"] + " " + " ".join(item.get("cats", []))).lower()
    return any(kw in hay for kw in SYNTH_KEYWORDS)


# ---------------------------------------------------------------------------
# 簡易日本語訳（Google Translate gtx エンドポイント、失敗時は原文のまま）
# ---------------------------------------------------------------------------
def looks_english(s):
    if not s:
        return False
    jp = sum(
        1
        for c in s
        if "\u3040" <= c <= "\u30ff" or "\u3400" <= c <= "\u9fff"
    )
    return jp < max(2, len(s) * 0.1)


def gtx_translate(text):
    q = urllib.parse.quote(text)
    url = (
        "https://translate.googleapis.com/translate_a/single"
        f"?client=gtx&sl=en&tl=ja&dt=t&q={q}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8"))
    return "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()


def translate_item(title, excerpt):
    """タイトルと抜粋を1リクエストで訳す（改行で区切って戻す）"""
    if excerpt:
        out = gtx_translate(title + "\n" + excerpt[:280])
        if "\n" in out:
            t_ja, d_ja = out.split("\n", 1)
            return t_ja.strip(), d_ja.strip()
        return out.strip(), ""
    return gtx_translate(title), ""


def fetch_og_image(url):
    """記事ページの og:image / twitter:image を取得する（<head> だけ読む）"""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=15) as r:
        head = r.read(65536).decode("utf-8", "ignore")
    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
    ]
    for p in patterns:
        m = re.search(p, head, re.I)
        if m:
            return html.unescape(m.group(1))
    return ""


def load_json_file(path):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def load_cache():
    return load_json_file(CACHE_FILE)


def save_cache(cache):
    # 肥大化防止：直近に見たもの優先で最大800件に間引く
    if len(cache) > 800:
        keys = list(cache.keys())[-800:]
        cache = {k: cache[k] for k in keys}
    CACHE_FILE.write_text(
        json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# メイン処理
# ---------------------------------------------------------------------------
def main():
    all_items = []
    seen = set()
    per_source = {}
    failed = []

    for feed in FEEDS:
        try:
            data = fetch(feed["url"])
            raw = parse_feed(data)
        except Exception as e:
            failed.append((feed["name"], str(e)))
            per_source[feed["name"]] = 0
            print(f"[FAIL] {feed['name']}: {e}", file=sys.stderr)
            continue
        feed_items = []
        for it in raw:
            if not it["title"] or not it["link"]:
                continue
            title = it["title"]
            suffix = feed.get("strip_suffix")
            if suffix and title.endswith(suffix):
                title = title[: -len(suffix)].strip()
            if feed.get("filter") == "synth" and not synth_match(it):
                continue
            key = it["link"]
            if key in seen:
                continue
            seen.add(key)
            feed_items.append(
                {
                    "source": feed["name"],
                    "source_id": feed["id"],
                    "region": feed["region"],
                    "title": title,
                    "title_ja": "",
                    "excerpt": it["desc"],
                    "excerpt_ja": "",
                    "link": it["link"],
                    "image": it["img"],
                    "ts": it["ts"],
                }
            )
        # 媒体ごとに新しい順で上限まで（Google News等が大量に返す媒体の占有を防ぐ）
        feed_items.sort(key=lambda x: -x["ts"])
        feed_items = feed_items[:PER_SOURCE_MAX]
        all_items.extend(feed_items)
        per_source[feed["name"]] = len(feed_items)
        print(f"[OK] {feed['name']}: {len(feed_items)} items")

    all_items.sort(key=lambda x: -x["ts"])
    all_items = all_items[:MAX_ITEMS]

    # 翻訳（海外記事のみ、キャッシュ優先）
    cache = load_cache()
    translated = 0
    new_translations = 0
    consecutive_fails = 0
    for it in all_items:
        if it["region"] != "world":
            continue
        if not looks_english(it["title"]):
            continue
        hit = cache.get(it["link"])
        if hit:
            it["title_ja"] = hit.get("t", "")
            it["excerpt_ja"] = hit.get("d", "")
        elif new_translations < MAX_NEW_TRANSLATIONS and consecutive_fails < TRANSLATE_FAIL_LIMIT:
            try:
                t_ja, d_ja = translate_item(it["title"], it["excerpt"])
                it["title_ja"] = t_ja
                it["excerpt_ja"] = d_ja
                cache[it["link"]] = {"t": t_ja, "d": d_ja}
                new_translations += 1
                consecutive_fails = 0
                time.sleep(0.6)
            except Exception as e:
                consecutive_fails += 1
                print(f"[TRANSLATE FAIL] {it['link']}: {e}", file=sys.stderr)
        if it["title_ja"] and it["title_ja"] != it["title"]:
            translated += 1
    if consecutive_fails >= TRANSLATE_FAIL_LIMIT:
        print(
            "[TRANSLATE] 打ち切り: 連続失敗が続いたため残りは原文表示（次回実行で再試行）",
            file=sys.stderr,
        )
    save_cache(cache)

    # 画像フォールバック：フィードに画像がない記事は og:image を補う（キャッシュあり）
    img_cache = load_json_file(IMAGE_CACHE_FILE)
    og_fetched = 0
    for it in all_items:
        if it["image"] or "news.google.com" in it["link"]:
            continue
        if it["link"] in img_cache:
            it["image"] = img_cache[it["link"]]
            continue
        try:
            og = fetch_og_image(it["link"])
            img_cache[it["link"]] = og
            it["image"] = og
            og_fetched += 1
            time.sleep(0.2)
        except Exception as e:
            img_cache[it["link"]] = ""
            print(f"[OG IMAGE FAIL] {it['link']}: {e}", file=sys.stderr)
    if len(img_cache) > 800:
        keys = list(img_cache.keys())[-800:]
        img_cache = {k: img_cache[k] for k in keys}
    IMAGE_CACHE_FILE.write_text(
        json.dumps(img_cache, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    with_image = sum(1 for i in all_items if i["image"])
    print(f"Images: {with_image}/{len(all_items)} (og:image fetched this run: {og_fetched})")

    generated = int(time.time())
    page = render_page(all_items, generated)
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(page, encoding="utf-8")

    print("=" * 50)
    print(f"Total items: {len(all_items)}")
    for name, n in per_source.items():
        print(f"  {name}: {n}")
    print(f"Translated (title_ja present): {translated} (new this run: {new_translations})")
    if failed:
        print("Failed feeds:")
        for name, err in failed:
            print(f"  {name}: {err}")
    else:
        print("Failed feeds: none")
    print(f"Wrote {OUT_FILE} ({OUT_FILE.stat().st_size} bytes)")


# ---------------------------------------------------------------------------
# HTML生成
# ---------------------------------------------------------------------------
def render_links_html():
    parts = ['<h2 class="links-h">収集メディア</h2><div class="link-list">']
    for f in FEEDS:
        note = f'<span class="link-note">{html.escape(f["note"])}</span>' if f.get("note") else ""
        region = "海外" if f["region"] == "world" else "国内"
        parts.append(
            f'<a class="link-row" href="{html.escape(f["site"])}" target="_blank" rel="noopener">'
            f'<span class="link-name">{html.escape(f["name"])}</span>'
            f'<span class="link-region">{region}</span>{note}</a>'
        )
    parts.append('</div><h2 class="links-h">メーカー公式サイト</h2><div class="link-list">')
    for name, url in MAKERS:
        parts.append(
            f'<a class="link-row" href="{html.escape(url)}" target="_blank" rel="noopener">'
            f'<span class="link-name">{html.escape(name)}</span></a>'
        )
    parts.append("</div>")
    return "".join(parts)


def render_page(items, generated_epoch):
    jst = datetime.fromtimestamp(generated_epoch, timezone.utc).astimezone(
        timezone(timedelta(hours=9))
    )
    gen_str = jst.strftime("%Y/%m/%d %H:%M")
    data_json = json.dumps(
        {"generated": generated_epoch, "items": items}, ensure_ascii=False
    ).replace("</", "<\\/")
    page = TEMPLATE.replace("__DATA_JSON__", data_json)
    page = page.replace("__GENERATED_STR__", gen_str)
    page = page.replace("__LINKS_HTML__", render_links_html())
    return page


TEMPLATE = r"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>電子楽器ニュースフィード</title>
<meta name="description" content="シンセサイザーなど電子楽器の専門ニュースを国内外のメディアから集めたリンク集フィード">
<style>
:root{
  --bg:#f4f4f6; --card:#ffffff; --text:#1c1c1e; --sub:#6e6e73;
  --line:#e3e3e8; --accent:#6c3fd4; --chip:#ececf1;
}
@media (prefers-color-scheme: dark){
  :root{ --bg:#161618; --card:#232326; --text:#f2f2f4; --sub:#a1a1a8; --line:#343438; --accent:#b79cff; --chip:#2e2e33; }
}
*{box-sizing:border-box; margin:0; padding:0;}
body{background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"Hiragino Kaku Gothic ProN","Hiragino Sans","Noto Sans JP",sans-serif; -webkit-font-smoothing:antialiased;}
header{position:sticky; top:0; z-index:10; background:var(--bg); border-bottom:1px solid var(--line); padding:14px 16px 10px;}
h1{font-size:21px; letter-spacing:.02em;}
h1 .logo{color:var(--accent);}
.updated{font-size:12px; color:var(--sub); margin-top:2px;}
.tabs{display:flex; gap:8px; margin-top:10px;}
.tab{border:1px solid var(--line); background:var(--card); color:var(--text); border-radius:999px; padding:6px 16px; font-size:14px; cursor:pointer;}
.tab.active{background:var(--accent); border-color:var(--accent); color:#fff;}
.controls{padding:10px 16px 4px; display:flex; flex-direction:column; gap:8px;}
.chip-row{display:flex; gap:6px; overflow-x:auto; padding-bottom:4px; scrollbar-width:none;}
.chip-row::-webkit-scrollbar{display:none;}
.chip{flex:0 0 auto; border:1px solid var(--line); background:var(--chip); color:var(--text); border-radius:999px; padding:5px 12px; font-size:13px; cursor:pointer; white-space:nowrap;}
.chip.active{background:var(--text); color:var(--bg); border-color:var(--text);}
.search-row{display:flex; gap:8px; align-items:center;}
#search{flex:1; border:1px solid var(--line); background:var(--card); color:var(--text); border-radius:10px; padding:9px 12px; font-size:15px;}
.toggle{display:flex; align-items:center; gap:6px; font-size:13px; color:var(--sub); white-space:nowrap; cursor:pointer; user-select:none;}
.toggle input{accent-color:var(--accent); width:18px; height:18px;}
main{padding:10px 12px 40px; max-width:1400px; margin:0 auto;}
.feed{column-count:2; column-gap:12px;}
@media (min-width:760px){ .feed{column-count:3;} }
@media (min-width:1180px){ .feed{column-count:4;} }
.card{display:block; break-inside:avoid; background:var(--card); border-radius:16px; overflow:hidden; margin-bottom:12px; text-decoration:none; color:var(--text); box-shadow:0 1px 3px rgba(0,0,0,.08);}
.card img{width:100%; display:block; aspect-ratio:16/10; object-fit:cover; background:var(--chip);}
.card-body{padding:10px 12px 12px;}
.card-meta{display:flex; align-items:center; gap:6px; font-size:12px; color:var(--sub); margin-bottom:5px;}
.src-badge{background:var(--chip); border-radius:6px; padding:2px 7px; font-weight:600; color:var(--text);}
.card h3{font-size:16px; line-height:1.45; font-weight:700;}
.card .orig{font-size:12px; color:var(--sub); line-height:1.4; margin-top:3px;}
.card .excerpt{font-size:13px; color:var(--sub); line-height:1.55; margin-top:6px; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden;}
.empty{padding:40px 0; text-align:center; color:var(--sub); font-size:14px;}
.links-h{font-size:17px; margin:18px 4px 10px;}
.link-list{display:flex; flex-direction:column; gap:8px;}
.link-row{display:flex; align-items:center; gap:8px; background:var(--card); border-radius:12px; padding:12px 14px; text-decoration:none; color:var(--text); box-shadow:0 1px 3px rgba(0,0,0,.06);}
.link-name{font-weight:600; font-size:15px;}
.link-region{font-size:11px; color:var(--sub); border:1px solid var(--line); border-radius:6px; padding:1px 6px;}
.link-note{font-size:11px; color:var(--sub); margin-left:auto; text-align:right;}
footer{padding:20px 16px 40px; text-align:center; font-size:12px; color:var(--sub); line-height:1.7;}
.hidden{display:none !important;}
</style>
</head>
<body>
<header>
  <h1><span class="logo">🎹</span> 電子楽器ニュースフィード</h1>
  <div class="updated">シンセなど電子楽器の専門ニュースを自動収集 ／ 最終更新: __GENERATED_STR__</div>
  <div class="tabs">
    <button class="tab active" id="tab-feed" type="button">ニュース</button>
    <button class="tab" id="tab-links" type="button">リンク集</button>
  </div>
</header>

<section id="view-feed">
  <div class="controls">
    <div class="chip-row" id="region-chips">
      <button class="chip active" data-region="all" type="button">すべて</button>
      <button class="chip" data-region="world" type="button">海外</button>
      <button class="chip" data-region="jp" type="button">国内</button>
    </div>
    <div class="chip-row" id="source-chips"></div>
    <div class="search-row">
      <input id="search" type="search" placeholder="キーワード検索（例: Moog、モジュラー）">
      <label class="toggle"><input type="checkbox" id="ja-toggle" checked>日本語訳</label>
    </div>
  </div>
  <main><div class="feed" id="feed"></div><div class="empty hidden" id="empty">条件に合う記事がありません。</div></main>
</section>

<section id="view-links" class="hidden">
  <main>__LINKS_HTML__</main>
</section>

<footer>
  各記事の見出し・画像の著作権は配信元のメディアに帰属します。カードをタップすると元記事が開きます。<br>
  海外記事の日本語訳は機械翻訳による簡易訳です。製品名・型番は原文のまま表示される場合があります。
</footer>

<script type="application/json" id="data">__DATA_JSON__</script>
<script>
(function(){
  var DATA = JSON.parse(document.getElementById('data').textContent);
  var items = DATA.items || [];
  var state = { region:'all', source:'all', q:'', ja:true };

  var feedEl = document.getElementById('feed');
  var emptyEl = document.getElementById('empty');
  var sourceChipsEl = document.getElementById('source-chips');

  function esc(s){
    return String(s == null ? '' : s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }

  function relTime(ts){
    if(!ts) return '';
    var diff = Math.floor(Date.now()/1000) - ts;
    if(diff < 0) diff = 0;
    if(diff < 3600) return Math.max(1, Math.floor(diff/60)) + '分前';
    if(diff < 86400) return Math.floor(diff/3600) + '時間前';
    if(diff < 86400*30) return Math.floor(diff/86400) + '日前';
    var d = new Date(ts*1000);
    return d.getFullYear() + '/' + (d.getMonth()+1) + '/' + d.getDate();
  }

  // 媒体チップをデータから生成
  var counts = {};
  items.forEach(function(it){ counts[it.source] = (counts[it.source]||0)+1; });
  var chipHtml = '<button class="chip active" data-source="all" type="button">全メディア</button>';
  Object.keys(counts).forEach(function(name){
    chipHtml += '<button class="chip" data-source="' + esc(name) + '" type="button">' + esc(name) + ' (' + counts[name] + ')</button>';
  });
  sourceChipsEl.innerHTML = chipHtml;

  function matches(it){
    if(state.region !== 'all' && it.region !== state.region) return false;
    if(state.source !== 'all' && it.source !== state.source) return false;
    if(state.q){
      var hay = (it.title + ' ' + (it.title_ja||'') + ' ' + (it.excerpt||'') + ' ' + (it.excerpt_ja||'') + ' ' + it.source).toLowerCase();
      if(hay.indexOf(state.q.toLowerCase()) === -1) return false;
    }
    return true;
  }

  function render(){
    var html = '';
    var shown = 0;
    items.forEach(function(it){
      if(!matches(it)) return;
      shown++;
      var useJa = state.ja && it.title_ja;
      var title = useJa ? it.title_ja : it.title;
      var excerpt = useJa && it.excerpt_ja ? it.excerpt_ja : it.excerpt;
      html += '<a class="card" href="' + esc(it.link) + '" target="_blank" rel="noopener">';
      if(it.image){
        html += '<img src="' + esc(it.image) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">';
      }
      html += '<div class="card-body">';
      html += '<div class="card-meta"><span class="src-badge">' + esc(it.source) + '</span><span>' + esc(relTime(it.ts)) + '</span></div>';
      html += '<h3>' + esc(title) + '</h3>';
      if(useJa && it.title_ja !== it.title){
        html += '<div class="orig">' + esc(it.title) + '</div>';
      }
      if(excerpt){
        html += '<div class="excerpt">' + esc(excerpt) + '</div>';
      }
      html += '</div></a>';
    });
    feedEl.innerHTML = html;
    emptyEl.classList.toggle('hidden', shown > 0);
  }

  document.getElementById('region-chips').addEventListener('click', function(e){
    var b = e.target.closest('[data-region]'); if(!b) return;
    state.region = b.getAttribute('data-region');
    this.querySelectorAll('.chip').forEach(function(c){ c.classList.toggle('active', c === b); });
    render();
  });
  sourceChipsEl.addEventListener('click', function(e){
    var b = e.target.closest('[data-source]'); if(!b) return;
    state.source = b.getAttribute('data-source');
    this.querySelectorAll('.chip').forEach(function(c){ c.classList.toggle('active', c === b); });
    render();
  });
  document.getElementById('search').addEventListener('input', function(){
    state.q = this.value.trim(); render();
  });
  document.getElementById('ja-toggle').addEventListener('change', function(){
    state.ja = this.checked; render();
  });

  var tabFeed = document.getElementById('tab-feed');
  var tabLinks = document.getElementById('tab-links');
  var viewFeed = document.getElementById('view-feed');
  var viewLinks = document.getElementById('view-links');
  tabFeed.addEventListener('click', function(){
    tabFeed.classList.add('active'); tabLinks.classList.remove('active');
    viewFeed.classList.remove('hidden'); viewLinks.classList.add('hidden');
  });
  tabLinks.addEventListener('click', function(){
    tabLinks.classList.add('active'); tabFeed.classList.remove('active');
    viewLinks.classList.remove('hidden'); viewFeed.classList.add('hidden');
  });

  render();
  setInterval(render, 60000); // 相対時刻の表示を1分ごとに更新
})();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
