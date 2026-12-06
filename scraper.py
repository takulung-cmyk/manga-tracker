import json
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

JST = ZoneInfo("Asia/Tokyo")

JUNK_PATTERNS = [
    r"\s*[|｜\-－/／]\s*ヤンマガWeb.*$",
    r"\s*[|｜\-－/／]\s*マガポケ.*$",
    r"\s*[|｜\-－/／]\s*カドコミ.*$",
    r"\s*[|｜\-－/／]\s*ComicWalker.*$",
    r"\s*[|｜\-－/／]\s*チャンピオンクロス.*$",
    r"\s*[|｜\-－/／]\s*ヤングチャンピオン.*$",
    r"\s*[|｜\-－/／]\s*ヤングアニマル.*$",
    r"\s*[|｜\-－/／]\s*キミコミ.*$",
    r"\s*[|｜\-－/／]\s*少年マガジン公式.*$",
    r"\s*[|｜\-－/／]\s*KADOKAWAの無料漫画.*$",
    r"^マガポケ\s*[|｜\-－]?\s*少年マガジン公式無料漫画アプリ.*$",
    r"^ヤンマガWeb\s*[-－|｜]?\s*マンガ・グラビアが毎日無料！?.*$",
    r"^カドコミ\s*\(コミックウォーカー\)\s*[|｜\-－]?\s*KADOKAWAの無料漫画が読める！?.*$",
]

SITE_ONLY_TITLES = {
    "マガポケ",
    "マガポケ | 少年マガジン公式無料漫画アプリ",
    "マガポケ｜少年マガジン公式無料漫画アプリ",
    "ヤンマガWeb",
    "ヤンマガWeb - マンガ・グラビアが毎日無料！",
    "カドコミ",
    "カドコミ (コミックウォーカー) | KADOKAWAの無料漫画が読める！",
    "カドコミ（コミックウォーカー）｜KADOKAWAの無料漫画が読める！",
    "ComicWalker",
    "チャンピオンクロス",
}


def today_jst_str() -> str:
    return datetime.now(JST).strftime("%Y/%m/%d")


def clean_title(raw_title: str) -> str:
    if not raw_title:
        return ""
    title = re.sub(r"\s+", " ", raw_title).strip()
    for p in JUNK_PATTERNS:
        title = re.sub(p, "", title, flags=re.IGNORECASE).strip()
    title = title.strip(" |｜-－/／")
    if title in SITE_ONLY_TITLES or len(title) <= 1:
        return ""
    return title


def extract_heading_title(page) -> str:
    for selector in ["h1", "[class*='title'] h1", "[class*='manga-title']", "[class*='work-title']"]:
        loc = page.locator(selector)
        count = loc.count()
        for idx in range(min(count, 5)):
            txt = loc.nth(idx).inner_text().strip()
            cleaned = clean_title(txt)
            if cleaned and len(cleaned) < 80:
                return cleaned
    return ""


def extract_metadata(page, url: str):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)

    heading_title = extract_heading_title(page)
    og_title = page.locator('meta[property="og:title"]').get_attribute("content") or ""
    page_title = page.title() or ""

    title = (
        heading_title
        or clean_title(og_title)
        or clean_title(page_title)
    )

    thumbnail_url = page.locator('meta[property="og:image"]').get_attribute("content") or ""

    body_text = page.inner_text("body")
    lines = [re.sub(r"\s+", " ", line).strip() for line in body_text.splitlines() if line.strip()]

    latest_episode = ""
    # 単行本「第〇巻 発売中！」を除外しつつ、話数（第〇話 / #〇 / Episode 〇 / その〇）を優先
    ep_pattern = re.compile(r"^(第\s*\d+[\d\.\-話幕章]*|#\d+|Episode\s*\d+|その\d+)", re.IGNORECASE)
    vol_sale_pattern = re.compile(r"巻\s*(発売|予約|配信)")

    for line in lines:
        if len(line) < 60 and ep_pattern.search(line) and not vol_sale_pattern.search(line):
            latest_episode = line
            break

    return title, thumbnail_url, latest_episode


def main():
    with open("sources.json", "r", encoding="utf-8") as f:
        sources = json.load(f)

    existing_res = supabase.table("manga_items").select("*").execute()
    existing_map = {row["id"]: row for row in (existing_res.data or [])}

    # 既存DBにあるユーザー追加アイテムも巡回対象に含める
    source_ids = {s["id"] for s in sources}
    extra_sources = [
        {
            "id": row["id"],
            "category": row.get("category", "manga"),
            "site": row.get("site", ""),
            "title": row.get("title", ""),
            "url": row.get("url", ""),
        }
        for row in (existing_res.data or [])
        if row["id"] not in source_ids and row.get("url")
    ]
    targets = sources + extra_sources

    now_str = today_jst_str()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            locale="ja-JP",
        )
        page = context.new_page()

        for src in targets:
            item_id = src["id"]
            url = src["url"]
            print(f"Checking: {item_id} -> {url}")

            try:
                fetched_title, thumb, latest_ep = extract_metadata(page, url)
            except Exception as e:
                print(f"  Error fetching {item_id}: {e}")
                continue

            prev = existing_map.get(item_id)
            prev_title = prev["title"] if (prev and clean_title(prev.get("title", ""))) else ""
            final_title = fetched_title or prev_title or src["title"]
            final_thumb = thumb or (prev["thumbnail_url"] if prev else "")
            final_ep = latest_ep or (prev["latest_episode"] if prev else "")

            if prev is None:
                # 新規登録時は今日の日付を基準日として記録（未読）
                final_date = now_str
                is_read = False
            else:
                prev_ep = (prev.get("latest_episode") or "").strip()
                has_new_ep = bool(final_ep and final_ep != prev_ep)
                if has_new_ep:
                    # 最新話が変わった日（＝最新話が追加された日）に更新
                    final_date = now_str
                    is_read = False
                else:
                    # 最新話が変わっていなければ、以前記録した「最後に最新話が追加された日」を維持
                    final_date = prev.get("updated_at") or now_str
                    is_read = prev.get("is_read", False)

            record = {
                "id": item_id,
                "category": (prev.get("category") if prev else None) or src.get("category", "manga"),
                "site": (prev.get("site") if prev else None) or src["site"],
                "title": final_title,
                "thumbnail_url": final_thumb,
                "latest_episode": final_ep,
                "updated_at": final_date,
                "url": url,
                "is_read": is_read,
                "last_checked_at": datetime.now(timezone.utc).isoformat(),
            }

            supabase.table("manga_items").upsert(record).execute()
            print(f"  Saved: {final_title} | {final_ep} | {final_date} | NEW={not is_read}")

        browser.close()


if __name__ == "__main__":
    main()
