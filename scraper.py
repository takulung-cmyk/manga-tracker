def extract_magapoke_episode_and_date(page, lines: list[str], work_title: str) -> tuple[str, str]:
    """マガポケ専用：古い第1話見出しを除外し、日付とエピソード番号を持つ最新話を抽出"""
    today_dt = datetime.now(JST).date()
    norm_title = normalize_digits(work_title or "").strip()

    ep_pattern = re.compile(
        r"^[【\[]?\s*(?:第\s*|#|Episode\s*|EP\.?\s*|満足度\s*|その)?([0-9一二三四五六七八九十百千]+(?:[\.\-－][0-9一二三四五六七八九十百千]+)?)\s*(?:話|幕|章|回)?\s*[】\]]?(?:\s+|$|[^\d])",
        re.IGNORECASE,
    )
    promo_pattern = re.compile(r"(発売中|予約|単行本宣伝|宣伝マンガ|キャンペーン|予告|PV|コミックス|オマケ)")

    candidates = []
    for idx, raw_line in enumerate(lines):
        norm_line = normalize_digits(raw_line).strip()
        if is_noise_line(norm_line, today_dt) or promo_pattern.search(norm_line) or is_top_banner_episode_line(norm_line):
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

        if not found_date:
            continue
        if ep_num == 1.0 and found_date < "2020/01/01":
            continue

        candidates.append((found_date, ep_num, -idx, raw_line))

    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        best_date, _, _, best_ep = candidates[0]
        return strip_trailing_work_title(best_ep, work_title), best_date

    return "", ""
