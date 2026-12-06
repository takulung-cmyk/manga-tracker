import json
import os
import re
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright
from supabase import create_client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_SERVICE_KEY = os.environ["SUPABASE_SERVICE_KEY"]
supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# サイト名・説明文としてそのまま入りやすい文字列を除外/整形するパターン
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
    # 作品ページの h1 など、ページ内見出しから作品名らしきものを優先取得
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

    # 見出しが取れれば優先し、ダメなら og:title -> page.title() の順で整形
    title = (
        heading_title
        or clean_title(og_title)
        or clean_title(page_title)
    )

    thumbnail_url = page.locator('meta[property="og:image"]').get_attribute("content") or ""

    body_text = page.inner_text("body")
    lines = [line.strip() for line in body_text.splitlines() if line.strip()]

    latest_episode = ""
    updated_at = ""

    ep_pattern = re.compile(r"^(第\s*\d+[\d\.\-話幕章]*|#\d+|Episode\s*\d+|その\d+)", re.IGNORECASE)
    date_pattern = re.compile(r"(20\d{2}[./\-年]\d{1,2}[./\-月]\d{1,2}日?)")

    for i, line in enumerate(lines):
        if not latest_episode and ep_pattern.search(line) and len(line) < 60:
            latest_episode = line
            nearby = " ".join(lines[max(0, i - 2): min(len(lines), i + 4)])
            m_date = date_pattern.search(nearby)
            if m_date:
                updated_at = m_date.group(1)
        if latest_episode and updated_at:
            break

    if not updated_at:
        m_any_date = date_pattern.search(body_text)
        if m_any_date:
            updated_at = m_any_date.group(1)

    return title, thumbnail_url, latest_episode, updated_at


def main():
    with open("sources.json", "r", encoding="utf-8") as f:
        sources = json.load(f)

    existing_res = supabase.table("manga_items").select("*").execute()
    existing_map = {row["id"]: row for row in (existing_res.data or [])}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            locale="ja-JP",
        )
        page = context.new_page()

        for src in sources:
            item_id = src["id"]
            url = src["url"]
            print(f"Checking: {item_id} -> {url}")

            try:
                fetched_title, thumb, latest_ep, updated_at = extract_metadata(page, url)
            except Exception as e:
                print(f"  Error fetching {item_id}: {e}")
                continue

            prev = existing_map.get(item_id)
            # 以前保存されたサイト名そのものが入っている場合は src["title"] をフォールバックに使う
            prev_title = prev["title"] if (prev and clean_title(prev.get("title", ""))) else ""
            final_title = fetched_title or prev_title or src["title"]
            final_thumb = thumb or (prev["thumbnail_url"] if prev else "")
            final_ep = latest_ep or (prev["latest_episode"] if prev else "")
            final_date = updated_at or (prev["updated_at"] if prev else "")

            if prev is None:
                is_read = False
            else:
                has_new_ep = bool(final_ep and final_ep != prev.get("latest_episode"))
                has_new_date = bool(final_date and final_date != prev.get("updated_at"))
                is_read = False if (has_new_ep or has_new_date) else prev.get("is_read", False)

            record = {
                "id": item_id,
                "category": src.get("category", "manga"),
                "site": src["site"],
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
