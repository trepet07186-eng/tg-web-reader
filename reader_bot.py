import os, re, json, hashlib, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

MSK = timezone(timedelta(hours=3))
CH_FILE = "channels.json"
FEED_FILE = "feed.json"
MEDIA_DIR = "media"
os.makedirs(MEDIA_DIR, exist_ok=True)

def clean_slug(raw):
    s = (raw or "").strip()
    s = re.sub(r'^https?://t\.me/(?:s/)?', '', s, flags=re.I)
    s = s.lstrip('@').split('/')[0].split('?')[0].strip()
    return s if re.match(r'^[A-Za-z0-9_]{4,40}$', s) else ""

def download_media(url):
    if not url:
        return ""
    ext = ".jpg"
    m_ext = re.search(r'\.(jpg|jpeg|png|webp|mp4)(?:\?|$)', url, re.I)
    if m_ext:
        ext = "." + m_ext.group(1).lower()
    fname = hashlib.md5(url.encode("utf-8")).hexdigest()[:16] + ext
    fpath = os.path.join(MEDIA_DIR, fname)
    if not os.path.exists(fpath):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                if len(data) <= 3 * 1024 * 1024:
                    with open(fpath, "wb") as f:
                        f.write(data)
        except Exception:
            return ""
    return f"media/{fname}" if os.path.exists(fpath) else ""

def cleanup_old_media(used_paths):
    for fn in os.listdir(MEDIA_DIR):
        rel = f"media/{fn}"
        if rel not in used_paths:
            try:
                os.remove(os.path.join(MEDIA_DIR, fn))
            except Exception:
                pass

def fetch_channel(slug, limit=20):
    url = "".join(["https://t.", "me/s/"]) + slug
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36"}
    now_msk = datetime.now(MSK)
    ch_title = slug
    av_raw = ""
    raw_posts = []
    media_queue = set()

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        t_m = re.search(r'tgme_channel_info_header_title[^>]*><span[^>]*>([\s\S]*?)</span>', html)
        if t_m:
            ch_title = re.sub(r'<[^>]+>', '', t_m.group(1)).strip() or slug
        av_m = re.search(r'tgme_page_photo_image[^>]*><img[^>]+src="([^"]+)"', html)
        if av_m:
            av_raw = av_m.group(1)
            media_queue.add(av_raw)

        for ch in html.split("tgme_widget_message_wrap")[-limit:]:
            id_m = re.search(rf'data-post="{re.escape(slug)}/(\d+)"', ch)
            if not id_m:
                continue
            post_id = int(id_m.group(1))
            tm_m = re.search(r'<time[^>]+datetime="([^"]+)"', ch)
            post_dt = now_msk
            if tm_m:
                try:
                    post_dt = datetime.fromisoformat(tm_m.group(1).replace("Z", "+00:00")).astimezone(MSK)
                except Exception:
                    pass
            if (now_msk - post_dt).total_seconds() > 604800:
                continue
            txt_html = ""
            txt_m = re.search(r'tgme_widget_message_text[^>]*>([\s\S]*?)</div>', ch)
            if txt_m:
                raw_t = txt_m.group(1)
                raw_t = re.sub(r'<i class="emoji"[^>]*><b>([^<]+)</b></i>', r'\1', raw_t)
                raw_t = re.sub(r'<(?!/?(?:b|strong|i|em|u|s|a|br)\b)[^>]+>', '', raw_t)
                txt_html = raw_t.strip()

            imgs_raw = [u for u in re.findall(r"background-image:url\('([^']+)'\)", ch) if "emoji" not in u][:4]
            for u in imgs_raw:
                media_queue.add(u)
            vid_m = re.search(r'<video[^>]+src="([^"]+)"', ch)
            vid_raw = vid_m.group(1) if vid_m else ""
            if vid_raw:
                media_queue.add(vid_raw)

            if not txt_html and not imgs_raw and not vid_raw:
                continue
            views_m = re.search(r'tgme_widget_message_views[^>]*>([^<]+)<', ch)
            raw_posts.append((post_id, post_dt, txt_html, imgs_raw, vid_raw, views_m.group(1).strip() if views_m else ""))
    except Exception as e:
        print(f"Error {slug}: {e}")

    # Параллельное скачивание всех медиафайлов канала в 10 потоков
    url_map = {}
    if media_queue:
        with ThreadPoolExecutor(max_workers=10) as ex:
            results = list(ex.map(download_media, list(media_queue)))
            url_map = dict(zip(list(media_queue), results))

    posts = []
    for post_id, post_dt, txt_html, imgs_raw, vid_raw, views in raw_posts:
        posts.append({
            "uid": f"{slug}_{post_id}",
            "channel": slug,
            "channel_title": ch_title,
            "ts": int(post_dt.timestamp()),
            "time_str": post_dt.strftime("%d.%m %H:%M"),
            "html": txt_html,
            "images": [url_map[u] for u in imgs_raw if url_map.get(u)],
            "video": url_map.get(vid_raw, ""),
            "views": views,
            "link": "".join(["https://t.", "me/"]) + f"{slug}/{post_id}"
        })
    return {"title": ch_title, "avatar": url_map.get(av_raw, "")}, posts

def run_catalog_search(query):
    q = (query or "").strip()
    results = []
    seen = set()
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9"
    }
    q_enc = urllib.parse.quote(q)
    candidates = []

    # 1. Прямой JSON-поиск по открытому API каталога Nicegram / Telegram Directory (без HTML-рендера и капчи)
    for api_u in (
        "".join(["https://api.nicegram.", "app/api/v1/channels/search?query="]) + q_enc + "&limit=20",
        "".join(["https://tlgrm.", "ru/api/channels?q="]) + q_enc,
        "".join(["https://yandex.", "ru/search/touch/?text="]) + urllib.parse.quote(f"site:t.me/s/ {q}")
    ):
        try:
            req = urllib.request.Request(api_u, headers=headers)
            body = urllib.request.urlopen(req, timeout=9).read().decode("utf-8", errors="ignore")
            for m in re.findall(r'(?:t\.me(?:/|%2F)(?:s(?:/|%2F))?|"username"\s*:\s*"|@)([A-Za-z0-9_]{5,35})', body, re.I):
                low = m.lower()
                if low not in seen and not low.endswith("bot") and low not in ("share", "joinchat", "addstickers", "proxy", "s", "nicegram"):
                    seen.add(low)
                    candidates.append(m)
        except Exception:
            pass

    # 2. Поиск по открытым спискам каналов на GitHub (с использованием встроенного токена Actions без лимитов)
    gh_tok = os.environ.get("GH_TOKEN", "")
    if gh_tok:
        try:
            gh_u = "".join(["https://api.", "github.", "com/search/code?q="]) + urllib.parse.quote(f"t.me {q}") + "&per_page=10"
            gh_hdr = {"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github.v3+json", "User-Agent": "TGR"}
            gh_data = json.loads(urllib.request.urlopen(urllib.request.Request(gh_u, headers=gh_hdr), timeout=8).read().decode("utf-8", errors="ignore"))
            for it in gh_data.get("items", []):
                raw_u = it.get("html_url", "").replace("github.com", "https://githubusercontent.com").replace("/blob/", "/")
                if raw_u:
                    txt = urllib.request.urlopen(urllib.request.Request(raw_u, headers=headers), timeout=6).read().decode("utf-8", errors="ignore")
                    for line in txt.splitlines():
                        if q.lower() in line.lower():
                            for m in re.findall(r'(?:t\.me/|@)([A-Za-z0-9_]{5,35})', line, re.I):
                                low = m.lower()
                                if low not in seen and not low.endswith("bot"):
                                    seen.add(low)
                                    candidates.append(m)
        except Exception:
            pass

    # 3. Проверяем найденные каналы напрямую в Telegram (забираем живое название, подписчиков и описание)
    for slug in candidates[:25]:
        try:
            t_req = urllib.request.Request("".join(["https://t.", "me/s/"]) + slug, headers=headers)
            t_html = urllib.request.urlopen(t_req, timeout=6).read().decode("utf-8", errors="ignore")
            tm = re.search(r'tgme_channel_info_header_title[^>]*><span[^>]*>([\s\S]*?)</span>', t_html)
            if not tm:
                continue
            title = re.sub(r'<[^>]+>', '', tm.group(1)).strip() or slug
            dm = re.search(r'tgme_channel_info_description[^>]*>([\s\S]*?)</div>', t_html)
            desc = re.sub(r'<[^>]+>', ' ', dm.group(1)).strip()[:100] if dm else ""
            sm = re.search(r'tgme_channel_info_counter[^>]*><span[^>]*>([^<]+)</span>', t_html)
            subs = sm.group(1).strip() if sm else ""
            results.append({"slug": slug, "title": title, "desc": desc, "subs": subs})
            if len(results) >= 15:
                break
        except Exception:
            continue

    with open("search_results.json", "w", encoding="utf-8") as f:
        json.dump({"query": q, "items": results}, f, ensure_ascii=False)
    print(f"Search '{q}' -> candidates={len(candidates)}, valid={len(results)}")

def main():
    sq = os.environ.get("SEARCH_QUERY", "").strip()
    if sq:
        run_catalog_search(sq)
        return
    channels = []
    if os.path.exists(CH_FILE):
        try:
            channels = [clean_slug(x) for x in json.load(open(CH_FILE, "r", encoding="utf-8"))]
            channels = [c for c in dict.fromkeys(channels) if c]
        except Exception:
            channels = []

    add_list = [clean_slug(x) for x in os.environ.get("ADD_CHANNEL", "").split(",") if clean_slug(x)]
    del_low = {clean_slug(x).lower() for x in os.environ.get("DEL_CHANNEL", "").split(",") if clean_slug(x)}

    changed_list = False
    if del_low:
        channels = [c for c in channels if c.lower() not in del_low]
        changed_list = True
    for s in add_list:
        if not any(c.lower() == s.lower() for c in channels):
            channels.append(s)
            changed_list = True
    if changed_list:
        with open(CH_FILE, "w", encoding="utf-8") as f:
            json.dump(channels, f, ensure_ascii=False)

    prev_feed = json.load(open(FEED_FILE, "r", encoding="utf-8")) if os.path.exists(FEED_FILE) else {"channels": {}, "posts": []}
    is_fast = bool(add_list or del_low)
    ch_meta = {k: v for k, v in prev_feed.get("channels", {}).items() if k.lower() not in del_low} if is_fast else {}
    by_ch = {}
    if is_fast:
        add_low = {s.lower() for s in add_list}
        for p in prev_feed.get("posts", []):
            ck = p.get("channel", "")
            if ck and ck.lower() not in del_low and ck.lower() not in add_low:
                by_ch.setdefault(ck, []).append(p)

    target_slugs = add_list if add_list else ([] if del_low else channels)
    lim = 12 if add_list else 20
    for slug in target_slugs:
        meta, posts = fetch_channel(slug, limit=lim)
        ch_meta[slug] = meta
        by_ch[slug] = posts[:25]

    valid_low = {c.lower() for c in channels}
    ch_meta = {k: v for k, v in ch_meta.items() if k.lower() in valid_low}
    all_posts = []
    for ck, plist in by_ch.items():
        if ck.lower() in valid_low:
            all_posts.extend(plist[:25])
    all_posts.sort(key=lambda x: x["ts"], reverse=True)

    used_media = set()
    for m in ch_meta.values():
        if m.get("avatar"):
            used_media.add(m["avatar"])
    for p in all_posts:
        for im in p.get("images", []):
            used_media.add(im)
        if p.get("video"):
            used_media.add(p["video"])
    if not is_fast:
        cleanup_old_media(used_media)

    out = {
        "updated_at": datetime.now(MSK).strftime("%H:%M:%S"),
        "channels": ch_meta,
        "posts": all_posts
    }
    with open(FEED_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Done: channels={len(channels)}, posts={len(all_posts)}")

if __name__ == "__main__":
    main()