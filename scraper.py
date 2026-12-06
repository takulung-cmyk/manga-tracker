import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlparse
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


def normalize_digits(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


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


def parse_valid_date_line(line: str, today_dt) -> str:
    m = re.match(
        r"^(20\d{2})[/\.\-年](\d{1,2})[/\.\-月](\d{1,2})日?$",
        normalize_digits(line).strip(),
    )
    if not m:
        return ""
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        dt = datetime(y, mo, d).date()
        if dt <= today_dt:
            return f"{y:04d}/{mo:02d}/{d:02d}"
    except ValueError:
        pass
    return ""


def extract_episode_number_score(norm_line: str) -> float:
    m = re.match(
        r"^(?:第\s*|#|Episode\s*|その)?(\d+(?:[\.\-－]\d+)?)",
        norm_line.strip(),
        re.IGNORECASE,
    )
    if not m:
        return 0.0
    num_str = re.split(r"[\-－]", m.group(1))[0]
    try:
        return float(num_str)
    except ValueError:
        return 0.0


def is_relative_time_or_points(norm_line: str) -> bool:
    """「623日前」「あと3日」「12時間前」「90P」などの期間・日数・ポイント表記を除外"""
    if re.match(r"^(あと\s*)?\d+\s*(日|時間|分|秒|週間|ヶ月|か月|カ月|年)\s*(前|後|以内)?$", norm_line):
        return True
    if re.match(r"^P?\s*\d+(\s*→\s*無料)?$", norm_line):
        return True
    return False


def normalize_magapoke_url(url: str) -> str:
    """エピソードURL（.../title/01379/episode/446360）が渡された場合は作品ページ（.../title/01379）に寄せる"""
    m = re.match(r"^(https?://pocket\.shonenmagazine\.com/title/[^/?#]+)/episode/[^/?#]+", url)
    if m:
        return m.group(1)
    return url


def extract_magapoke_episode_and_date(lines: list[str], work_title: str) -> tuple[str, str]:
    """マガポケ専用：話数一覧から最新話（最大話数・直近公開日）を抽出し、「〜日前」などを除外"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    noise_exact = {
        "無料", "初回無料", "更新", "新着順", "最初から",
        "もっと見る", "もっと見る∨", "チャージ完了", "試し読み", "レンタル", "購入",
    }
    vol_pattern = re.compile(r"第?\s*\d+\s*巻")
    promo_pattern = re.compile(r"(発売中|予約|単行本宣伝|宣伝マンガ|キャンペーン|予告|PV|コミックス)")
    # 「第12話」「#12」「Episode 12」「その12」など話数として明示されたもの、または「数字-数字」形式を対象
    explicit_ep_pattern = re.compile(
        r"^(?:第\s*|#|Episode\s*|その)(\d+(?:[\.\-－]\d+)?)\s*(?:話|幕|章|回)?(?:\s+|$|[^\d])",
        re.IGNORECASE,
    )
    split_ep_pattern = re.compile(r"^(\d+[\.\-－]\d+)\s*(?:\s+|$|[^\d])")

    candidates = []
    for idx, raw_line in enumerate(lines):
        if not raw_line or len(raw_line) > 90:
            continue
        norm_line = normalize_digits(raw_line).strip()
        if norm_line in noise_exact or parse_valid_date_line(norm_line, today_dt):
            continue
        if is_relative_time_or_points(norm_line):
            continue
        if vol_pattern.search(norm_line) and "話" not in norm_line:
            continue
        if promo_pattern.search(norm_line):
            continue

        m = explicit_ep_pattern.match(norm_line) or split_ep_pattern.match(norm_line)
        if not m:
            continue

        ep_num = extract_episode_number_score(norm_line)
        if ep_num <= 0:
            continue
        if ep_num == 1.0 and norm_title and norm_title in norm_line:
            continue

        found_date = ""
        for offset in (-2, -1, 1, 2):
            pos = idx + offset
            if 0 <= pos < len(lines):
                d_str = parse_valid_date_line(lines[pos], today_dt)
                if d_str:
                    found_date = d_str
                    break

        candidates.append((ep_num, 1 if found_date else 0, found_date, -idx, raw_line))

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
        _, _, best_date, _, best_ep = candidates[0]
        return best_ep, best_date

    return "", ""


def extract_kadocomi_episode_and_date(lines: list[str], work_title: str) -> tuple[str, str]:
    """カドコミ専用：話数表記（【第〇話】・第〇話・#〇・Episode〇など）と公開日を抽出"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    noise_exact = {
        "無料", "初回無料", "更新", "新着順", "最初から", "最新話を読む", "1話から読む",
        "もっと見る", "フォロー", "お気に入り", "試し読み", "話", "コミックス", "最新話から",
    }
    vol_pattern = re.compile(r"第?\s*\d+\s*巻")
    promo_pattern = re.compile(r"(発売中|予約|単行本宣伝|宣伝マンガ|キャンペーン|予告|PV|コミックス情報|公開終了)")
    ep_pattern = re.compile(
        r"^[【\[]?\s*(?:第\s*|#|Episode\s*|EP\.?\s*|その)?(\d+(?:[\.\-－]\d+)?)\s*(?:話|幕|章|回)?\s*[】\]]?(?:\s+|$|[^\d])",
        re.IGNORECASE,
    )

    dated_candidates = []
    undated_candidates = []

    for idx, raw_line in enumerate(lines):
        if not raw_line or len(raw_line) > 90:
            continue
        norm_line = normalize_digits(raw_line).strip()
        if norm_line in noise_exact or parse_valid_date_line(norm_line, today_dt):
            continue
        if is_relative_time_or_points(norm_line):
            continue
        if vol_pattern.search(norm_line) and "話" not in norm_line:
            continue
        if promo_pattern.search(norm_line):
            continue

        m = ep_pattern.match(norm_line)
        if not m:
            continue

        ep_num = extract_episode_number_score(norm_line.lstrip("【["))
        if ep_num <= 0:
            continue
        if ep_num == 1.0 and norm_title and norm_title in norm_line:
            continue

        found_date = ""
        for offset in (-2, -1, 1, 2):
            pos = idx + offset
            if 0 <= pos < len(lines):
                d_str = parse_valid_date_line(lines[pos], today_dt)
                if d_str:
                    found_date = d_str
                    break

        if found_date:
            dated_candidates.append((found_date, ep_num, -idx, raw_line))
        else:
            undated_candidates.append((ep_num, -idx, raw_line))

    if dated_candidates:
        dated_candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        best_date, _, _, best_ep = dated_candidates[0]
        return best_ep, best_date

    if undated_candidates:
        undated_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return undated_candidates[0][2], ""

    return "", ""


def extract_yanmaga_episode_and_date(lines: list[str], work_title: str) -> tuple[str, str]:
    """ヤンマガWeb専用：公開日(YYYY/MM/DD)の直後に続くエピソード行を抽出し、同日なら話数最大を優先"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    noise_exact = {
        "無料", "初回無料", "更新", "新着順", "最初から",
        "もっと見る", "もっと見る∨", "チャージ完了",
    }
    vol_pattern = re.compile(r"第?\s*\d+\s*巻")
    promo_pattern = re.compile(r"(発売中|予約|単行本宣伝|宣伝マンガ|キャンペーン|予告|PV)")

    dated_episodes = []
    for idx, raw_line in enumerate(lines):
        d_str = parse_valid_date_line(raw_line, today_dt)
        if not d_str:
            continue

        for offset in (1, 2):
            if idx + offset >= len(lines):
                break
            cand = lines[idx + offset].strip()
            norm_cand = normalize_digits(cand)

            if not cand or len(cand) > 80:
                continue
            if norm_cand in noise_exact or parse_valid_date_line(cand, today_dt):
                continue
            if is_relative_time_or_points(norm_cand):
                continue
            if vol_pattern.search(norm_cand) and "話" not in norm_cand:
                continue
            if promo_pattern.search(norm_cand):
                continue

            ep_score = extract_episode_number_score(norm_cand)
            dated_episodes.append((d_str, ep_score, -idx, cand))
            break

    if dated_episodes:
        dated_episodes.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        best_date, _, _, best_ep = dated_episodes[0]
        return best_ep, best_date

    ep_pattern = re.compile(
        r"^(?:第\s*|#|Episode\s*|その)?(\d+(?:[\.\-－]\d+)?)\s*(?:話|幕|章|回)?(?:\s+|$|[^\d])",
        re.IGNORECASE,
    )
    fallback_candidates = []
    for idx, raw_line in enumerate(lines):
        if len(raw_line) > 80:
            continue
        norm_line = normalize_digits(raw_line).strip()
        if is_relative_time_or_points(norm_line):
            continue
        if vol_pattern.search(norm_line) and "話" not in norm_line:
            continue
        if promo_pattern.search(norm_line):
            continue
        m = ep_pattern.match(norm_line)
        if not m:
            continue
        ep_num = extract_episode_number_score(norm_line)
        if ep_num == 1.0 and norm_title and norm_title in norm_line:
            continue
        fallback_candidates.append((ep_num, -idx, raw_line))

    if fallback_candidates:
        fallback_candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return fallback_candidates[0][2], ""

    return "", ""


def extract_generic_episode_and_date(lines: list[str], work_title: str) -> tuple[str, str]:
    """他サイト向け汎用抽出"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    ep_num_pattern = re.compile(
        r"^(?:第\s*|#|Episode\s*|その)(\d+(?:\.\d+)?)\s*(?:話|幕|章|回)?",
        re.IGNORECASE,
    )
    vol_sale_pattern = re.compile(r"巻\s*(?:発売|予約|配信)")
    candidates = []

    for idx, raw_line in enumerate(lines):
        if len(raw_line) >= 70 or vol_sale_pattern.search(raw_line):
            continue

        norm_line = normalize_digits(raw_line)
        if is_relative_time_or_points(norm_line.strip()):
            continue

        m = ep_num_pattern.search(norm_line)
        if not m:
            continue

        ep_num = float(m.group(1))
        is_promo_first = (
            ep_num == 1.0
            and norm_title
            and norm_title in norm_line
        )

        found_date = ""
        for back in (1, 2):
            if idx - back >= 0:
                d_str = parse_valid_date_line(lines[idx - back], today_dt)
                if d_str:
                    found_date = d_str
                    break

        score = (-1 if is_promo_first else 0, ep_num, -idx)
        candidates.append((score, raw_line, found_date))

    if not candidates:
        return "", ""

    candidates.sort(key=lambda x: x[0], reverse=True)
    _, best_ep, best_date = candidates[0]
    return best_ep, best_date


def is_yanmaga_site(site: str, url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "yanmaga.jp" in host or "ヤンマガ" in (site or "")


def is_magapoke_site(site: str, url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "pocket.shonenmagazine.com" in host or "マガポケ" in (site or "")


def is_kadocomi_site(site: str, url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return "comic-walker.com" in host or "カドコミ" in (site or "") or "comicwalker" in (site or "").lower()


def extract_metadata(page, url: str, site: str, fallback_title: str):
    # カドコミは登録URL（?episodeType=latest）をそのまま使用し、マガポケのみ作品ページに寄せる
    if is_magapoke_site(site, url):
        target_url = normalize_magapoke_url(url)
    else:
        target_url = url

    page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)

    heading_title = extract_heading_title(page)
    og_title = page.locator('meta[property="og:title"]').get_attribute("content") or ""
    page_title = page.title() or ""

    title = (
        heading_title
        or clean_title(og_title)
        or clean_title(page_title)
        or fallback_title
    )

    thumbnail_url = page.locator('meta[property="og:image"]').get_attribute("content") or ""

    body_text = page.inner_text("body")
    lines = [re.sub(r"\s+", " ", line).strip() for line in body_text.splitlines() if line.strip()]

    if is_yanmaga_site(site, target_url):
        latest_episode, published_date = extract_yanmaga_episode_and_date(lines, title)
    elif is_magapoke_site(site, target_url):
        latest_episode, published_date = extract_magapoke_episode_and_date(lines, title)
    elif is_kadocomi_site(site, target_url):
        latest_episode, published_date = extract_kadocomi_episode_and_date(lines, title)
    else:
        latest_episode, published_date = extract_generic_episode_and_date(lines, title)

    return title, thumbnail_url, latest_episode, published_date


def main():
    with open("sources.json", "r", encoding="utf-8") as f:
        sources = json.load(f)

    existing_res = supabase.table("manga_items").select("*").execute()
    existing_map = {row["id"]: row for row in (existing_res.data or [])}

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
            prev = existing_map.get(item_id)
            site_name = (prev.get("site") if prev else None) or src.get("site", "")
            print(f"Checking: {item_id} ({site_name}) -> {url}")

            prev_title = prev["title"] if (prev and clean_title(prev.get("title", ""))) else ""
            base_title = prev_title or src["title"]

            try:
                fetched_title, thumb, latest_ep, pub_date = extract_metadata(
                    page, url, site_name, base_title
                )
            except Exception as e:
                print(f"  Error fetching {item_id}: {e}")
                continue

            final_title = fetched_title or base_title
            final_thumb = thumb or (prev["thumbnail_url"] if prev else "")
            final_ep = latest_ep or (prev["latest_episode"] if prev else "")

            if prev is None:
                final_date = pub_date or now_str
                is_read = False
            else:
                prev_ep = (prev.get("latest_episode") or "").strip()
                has_new_ep = bool(final_ep and final_ep != prev_ep)
                if has_new_ep:
                    final_date = pub_date or now_str
                    is_read = False
                else:
                    final_date = pub_date or prev.get("updated_at") or now_str
                    is_read = prev.get("is_read", False)

            record = {
                "id": item_id,
                "category": (prev.get("category") if prev else None) or src.get("category", "manga"),
                "site": site_name,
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
