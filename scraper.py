def extract_magapoke_episode_and_date(page, lines: list[str], work_title: str) -> tuple[str, str]:
    """マガポケ専用：左上の1話見出しを除外し、一覧の最新エピソードと日付を抽出"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    ep_pattern = re.compile(
        r"^[【\[]?\s*(?:第\s*|#|Episode\s*|EP\.?\s*|満足度\s*|その)?([0-9一二三四五六七八九十百千]+(?:[\.\-－][0-9一二三四五六七八九十百千]+)?)\s*(?:話|幕|章|回)?\s*[】\]]?",
        re.IGNORECASE,
    )
    promo_pattern = re.compile(r"(発売中|予約|単行本宣伝|宣伝マンガ|キャンペーン|予告|PV|コミックス|オマケ)")

    candidates = []
    for idx, raw_line in enumerate(lines):
        norm_line = normalize_digits(raw_line).strip()
        if is_noise_line(norm_line, today_dt) or promo_pattern.search(norm_line):
            continue
        if is_top_banner_episode_line(norm_line):
            continue
        if norm_title and norm_line == norm_title:
            continue
        if not ep_pattern.match(norm_line):
            continue

        ep_num = extract_episode_number_score(norm_line)
        if ep_num <= 0:
            continue

        found_date = ""
        for offset in (-2, -1, 1, 2):
            pos = idx + offset
            if 0 <= pos < len(lines):
                d_str = parse_valid_date_line(lines[pos], today_dt)
                if d_str:
                    found_date = d_str
                    break

        if found_date == "2017/08/06" and ep_num <= 1.0:
            continue
        if not found_date and ep_num <= 1.0:
            continue

        candidates.append((found_date, ep_num, -idx, raw_line))

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        best_date, _, _, best_ep = candidates[0]
        return strip_trailing_work_title(best_ep, work_title), best_date

    return "", ""


def extract_metadata(page, url: str, site: str, fallback_title: str):
    if is_magapoke_site(site, url):
        target_url = normalize_magapoke_url(url)
    else:
        target_url = url

    page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)

    if is_magapoke_site(site, target_url):
        try:
            page.wait_for_selector("text=/20\\d{2}\\/\\d{1,2}\\/\\d{1,2}/", timeout=8000)
            page.wait_for_timeout(1500)
        except Exception:
            pass

    heading_title = extract_heading_title(page, site, target_url)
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
        latest_episode, published_date = extract_magapoke_episode_and_date(page, lines, title)
    elif is_kadocomi_site(site, target_url):
        latest_episode, published_date = extract_kadocomi_episode_and_date(lines, title)
    else:
        latest_episode, published_date = extract_generic_episode_and_date(lines, title)

    return title, thumbnail_url, latest_episode, published_date
