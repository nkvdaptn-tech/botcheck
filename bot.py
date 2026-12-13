import re
import os
import sys
import time
import json
import html
import signal
import calendar
import requests
import asyncio
from urllib.parse import quote_plus, urlparse
from facebook import inspect as inspect_facebook, format_result as format_facebook, allowed as allowed_facebook
from datetime import datetime, timezone, timedelta, date
from playwright.async_api import async_playwright

PID_FILE = "/tmp/telegram_bot_scraper.pid"
VN_TZ = timezone(timedelta(hours=7))


def enforce_single_instance():
    if os.path.exists(PID_FILE):
        try:
            with open(PID_FILE, "r") as f:
                old_pid = int(f.read().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


DEFAULT_SHEET_URL = os.getenv("SHEET_URL", "")
DEFAULT_TELEGRAM_TOKEN = os.getenv("BOT_TOKEN", "")
DEFAULT_FILTER_ENABLED = True


def get_vn_today():
    return datetime.now(VN_TZ).date()


def get_cutoff_date(today_dt=None):
    if today_dt is None:
        today_dt = get_vn_today()
    if today_dt.month == 1:
        prev_year = today_dt.year - 1
        prev_month = 12
    else:
        prev_year = today_dt.year
        prev_month = today_dt.month - 1

    max_day_in_prev = calendar.monthrange(prev_year, prev_month)[1]
    cutoff_day = min(today_dt.day, max_day_in_prev)
    return date(prev_year, prev_month, cutoff_day)


def check_date_filter(date_str, filter_enabled=True):
    if not filter_enabled:
        return True, "Không lọc"
    if not date_str or date_str == 'N/A':
        return False, "Không rõ ngày (N/A)"
    try:
        post_dt = datetime.strptime(date_str.strip(), "%d/%m/%Y").date()
        cutoff_dt = get_cutoff_date()
        cutoff_str = cutoff_dt.strftime("%d/%m/%Y")

        if post_dt >= cutoff_dt:
            return True, f"Hợp lệ ({date_str} >= {cutoff_str})"
        else:
            return False, f"Loại ({date_str} < mốc {cutoff_str})"
    except Exception:
        return False, f"Lỗi định dạng ngày ({date_str})"


def facebook_date_string(result):
    try:
        if result.get('timestamp') is not None:
            return datetime.fromtimestamp(float(result['timestamp']), VN_TZ).strftime('%d/%m/%Y')
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    try:
        return datetime.strptime(str(result.get('date')), '%Y%m%d').strftime('%d/%m/%Y')
    except (ValueError, TypeError):
        return 'N/A'


def decode_unicode_escapes(text):
    if not text:
        return ''
    s = str(text)
    if '\\u' in s:
        try:
            s = bytes(s, 'utf-8').decode('unicode_escape')
            s = s.encode('utf-16', 'surrogatepass').decode('utf-16')
        except Exception:
            try:
                s = json.loads(f'"{s}"')
            except Exception:
                pass
    return html.unescape(s)


def clean_display_name(raw_name):
    if not raw_name or raw_name == 'N/A':
        return 'N/A'
    name = decode_unicode_escapes(raw_name)
    name = re.sub(r'\s*\(@[a-zA-Z0-9_\.\-]+\)', '', name)
    name = re.sub(
        r'\s*(?:•|on Instagram|on Threads|\| Instagram|\| Facebook|Facebook|- Home|- Trang chủ|Instagram photos and videos).*$',
        '',
        name,
        flags=re.IGNORECASE
    )
    name = re.sub(r'^.*?from\s+', '', name, flags=re.IGNORECASE)
    name = re.sub(r'[\r\n\t]+', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip(' -•|:·"\'')

    bad_words = {
        'login', 'log in', 'sign up', 'đăng nhập', 'đăng ký', 'security check',
        'page not found', 'instagram', 'threads', 'facebook', 'video', 'videos',
        'reel', 'reels', 'post', 'posts', 'photo', 'photos', 'watch', 'home', ''
    }
    if name.lower() in bad_words or any(
        x in name.lower() for x in ['log in', 'sign up', 'đăng nhập', 'page not found', 'instagram photos']
    ):
        return 'N/A'
    return name


def is_valid_username(cand):
    if not cand or cand == 'N/A':
        return False
    c_low = str(cand).strip().lower()
    reserved = {
        'login', 'log_in', 'signin', 'signup', 'accounts', 'account',
        'explore', 'reels', 'reel', 'p', 'stories', 'direct', 'tv',
        'embed', 'graphql', 'api', 'static', 'about', 'legal', 'privacy',
        'terms', 'help', 'directory', 'developer', 'blog', 'jobs', 'web',
        'instagram', 'threads', 'facebook', 'watch', 'share', 'posts',
        'videos', 'story.php', 'profile.php', 'groups', 'pages', 'checkpoint', 'home.php'
    }
    return c_low not in reserved and len(c_low) >= 2 and bool(re.match(r'^[a-zA-Z0-9_\.\-]+$', str(cand).strip()))


def format_count_1dec(num):
    if num is None:
        return 'N/A'
    try:
        val = float(num)
        if val >= 1_000_000_000:
            formatted = f"{val / 1_000_000_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "B"
        elif val >= 1_000_000:
            formatted = f"{val / 1_000_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "M"
        elif val >= 1_000:
            formatted = f"{val / 1_000:.1f}"
            return (formatted[:-2] if formatted.endswith('.0') else formatted) + "K"
        return str(int(round(val)))
    except Exception:
        return 'N/A'


def parse_and_round_follower(raw_val):
    if not raw_val or raw_val == 'N/A':
        return 'N/A'
    s = str(raw_val).strip()

    m_unit = re.match(r'^([0-9]+(?:[\.,][0-9]+)?)\s*(tr|triệu|n|nghìn|ngàn|tỷ|b|m|k)$', s, re.IGNORECASE)
    if m_unit:
        num_f = float(m_unit.group(1).replace(',', '.'))
        unit = m_unit.group(2).lower()
        mult = 1
        if unit in ['k', 'n', 'nghìn', 'ngàn']:
            mult = 1_000
        elif unit in ['m', 'tr', 'triệu']:
            mult = 1_000_000
        elif unit in ['b', 'tỷ']:
            mult = 1_000_000_000
        return format_count_1dec(num_f * mult)

    digits_only = re.sub(r'[\.,\s]', '', s)
    if digits_only.isdigit():
        return format_count_1dec(int(digits_only))

    return s


def extract_profile_from_blob(blob_text, target_username):
    full_name = 'N/A'
    followers = 'N/A'
    if not blob_text:
        return full_name, followers

    text_dec = decode_unicode_escapes(blob_text)
    u_esc = re.escape(target_username)

    for m_pair in re.finditer(rf'([^\n\r\|\•\:\;\(\)\[\]\"\'<>]{{1,65}}?)\s*\(@{u_esc}\)', text_dec, re.IGNORECASE):
        cand = clean_display_name(m_pair.group(1))
        if cand != 'N/A':
            full_name = cand
            break

    for m_anchor in re.finditer(rf'(?:\(@{u_esc}\)|/{u_esc}/|"{u_esc}")', text_dec, re.IGNORECASE):
        win = text_dec[max(0, m_anchor.start() - 260):min(len(text_dec), m_anchor.end() + 260)]
        f_m = re.search(
            r'\b([0-9]{1,3}(?:[\.,][0-9]{3})+|[0-9]+(?:[\.,][0-9]+)?\s*(?:K|M|B|Tr|Triệu|N|Nghìn|Ngàn)?)\s*(?:Followers|Follower|người theo dõi)\b',
            win,
            re.IGNORECASE
        )
        if f_m:
            followers = parse_and_round_follower(f_m.group(1))
            break

    if full_name == 'N/A':
        for pat_fn in [
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,500}}?"full_name"\s*:\s*"([^"]+)"',
            rf'"full_name"\s*:\s*"([^"]+)"[\s\S]{{0,500}}?"username"\s*:\s*"{u_esc}"'
        ]:
            m_fn = re.search(pat_fn, text_dec, re.IGNORECASE)
            if m_fn:
                cand = clean_display_name(m_fn.group(1))
                if cand != 'N/A':
                    full_name = cand
                    break

    if followers == 'N/A':
        for pat_flw in [
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,1200}}?"edge_followed_by"\s*:\s*\{{\s*"count"\s*:\s*(\d+)',
            rf'"edge_followed_by"\s*:\s*\{{\s*"count"\s*:\s*(\d+)[\s\S]{{0,1200}}?"username"\s*:\s*"{u_esc}"',
            rf'"username"\s*:\s*"{u_esc}"[\s\S]{{0,1200}}?"follower_count"\s*:\s*(\d+)',
            rf'"follower_count"\s*:\s*(\d+)[\s\S]{{0,1200}}?"username"\s*:\s*"{u_esc}"'
        ]:
            m_flw = re.search(pat_flw, text_dec, re.IGNORECASE)
            if m_flw:
                followers = format_count_1dec(int(m_flw.group(1)))
                break

    return full_name, followers


def format_timestamp(ts_val):
    if not ts_val or ts_val == 'N/A':
        return 'N/A'
    try:
        s_val = str(ts_val).strip()
        if s_val.isdigit():
            num = int(s_val)
            if num > 10_000_000_000:
                num = num / 1000.0
            if 1_262_304_000 < num < 3_500_000_000:
                return datetime.fromtimestamp(num, VN_TZ).strftime("%d/%m/%Y")
        iso_match = re.search(r'(\d{4})-(\d{2})-(\d{2})', s_val)
        if iso_match:
            y, m, d = iso_match.groups()
            return f"{d}/{m}/{y}"
    except Exception:
        pass
    return 'N/A'


def parse_relative_date_text(text_content):
    if not text_content:
        return 'N/A'
    now_vn = datetime.now(VN_TZ)

    if re.search(r'\b(?:vừa xong|just now)\b', text_content, re.IGNORECASE):
        return now_vn.strftime("%d/%m/%Y")
    if re.search(r'\b(?:hôm qua|yesterday)\b', text_content, re.IGNORECASE):
        return (now_vn - timedelta(days=1)).strftime("%d/%m/%Y")

    rel_match = re.search(
        r'\b(\d+)\s*(giây|phút|giờ|ngày|tuần|tháng|năm|sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours|day|days|week|weeks|month|months|year|years|s|m|h|d|w|y)\b(?:\s*(?:trước|ago))?',
        text_content,
        re.IGNORECASE
    )
    if rel_match:
        val = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        if unit in ['giây', 'sec', 'secs', 'second', 'seconds', 's', 'phút', 'min', 'mins', 'minute', 'minutes', 'm', 'giờ', 'hr', 'hrs', 'hour', 'hours', 'h']:
            return now_vn.strftime("%d/%m/%Y")
        elif unit in ['ngày', 'day', 'days', 'd']:
            return (now_vn - timedelta(days=val)).strftime("%d/%m/%Y")
        elif unit in ['tuần', 'week', 'weeks', 'w']:
            return (now_vn - timedelta(weeks=val)).strftime("%d/%m/%Y")
        elif unit in ['tháng', 'month', 'months']:
            return (now_vn - timedelta(days=val * 30)).strftime("%d/%m/%Y")
        elif unit in ['năm', 'year', 'years', 'y']:
            return (now_vn - timedelta(days=val * 365)).strftime("%d/%m/%Y")

    months_map = {
        'jan': 1, 'january': 1, 'feb': 2, 'february': 2, 'mar': 3, 'march': 3,
        'apr': 4, 'april': 4, 'may': 5, 'jun': 6, 'june': 6,
        'jul': 7, 'july': 7, 'aug': 8, 'august': 8, 'sep': 9, 'september': 9,
        'oct': 10, 'october': 10, 'nov': 11, 'november': 11, 'dec': 12, 'december': 12
    }
    en_date_full = re.search(r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2}),?\s+(\d{4})\b', text_content, re.IGNORECASE)
    if en_date_full:
        m = months_map[en_date_full.group(1).lower()]
        d, y = int(en_date_full.group(2)), int(en_date_full.group(3))
        if 1 <= d <= 31:
            return f"{d:02d}/{m:02d}/{y}"

    en_date_short = re.search(r'\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})\b', text_content, re.IGNORECASE)
    if en_date_short:
        m = months_map[en_date_short.group(1).lower()]
        d = int(en_date_short.group(2))
        if 1 <= d <= 31:
            y = now_vn.year if m <= now_vn.month else now_vn.year - 1
            return f"{d:02d}/{m:02d}/{y}"

    return 'N/A'


def extract_date_from_html(html_content, shortcode=None):
    if not html_content:
        return 'N/A'
    if shortcode:
        for pat_sc in [
            rf'"code"\s*:\s*"{re.escape(shortcode)}"[\s\S]{{0,1500}}?"taken_at"\s*:\s*(\d{{10}})',
            rf'"taken_at"\s*:\s*(\d{{10}})[\s\S]{{0,1500}}?"code"\s*:\s*"{re.escape(shortcode)}"'
        ]:
            sc_m = re.search(pat_sc, html_content)
            if sc_m:
                dt = format_timestamp(sc_m.group(1))
                if dt != 'N/A':
                    return dt

    for pat in [
        r'<time[^>]*datetime=["\']([^"\']+)["\']',
        r'"(?:datePublished|uploadDate|dateCreated)"\s*:\s*"([^"]+)"',
        r'"taken_at_timestamp"\s*:\s*(\d{10})',
        r'"publish_time"\s*:\s*(\d{10})',
        r'"creation_time"\s*:\s*(\d{10})',
        r'data-utime=["\'](\d{10})["\']'
    ]:
        m = re.search(pat, html_content, re.IGNORECASE)
        if m:
            dt = format_timestamp(m.group(1))
            if dt != 'N/A':
                return dt

    meta_desc = re.search(r'<meta[^>]*property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']', html_content, re.IGNORECASE)
    if meta_desc:
        dt = parse_relative_date_text(meta_desc.group(1))
        if dt != 'N/A':
            return dt

    return 'N/A'


def extract_stt_and_urls(raw_text):
    items = []
    if not raw_text:
        return items
    url_pattern = r'https?://(?:www\.|m\.)?(?:instagram\.com|threads\.net|threads\.com|facebook\.com|fb\.watch|fb\.com)/[^\s,]*'
    matches = list(re.finditer(url_pattern, raw_text, re.IGNORECASE))
    default_idx = 1
    for i, match in enumerate(matches):
        clean_url = match.group(0).rstrip(".,;!)]")
        if "instagram.com" == (urlparse(clean_url).hostname or "").removeprefix("www.").removeprefix("m."):
            clean_url = clean_url.split("?")[0].rstrip("/")
        start_pos = matches[i - 1].end() if i > 0 else 0
        prefix_text = raw_text[start_pos:match.start()]
        stt_candidates = re.findall(r'(?<![\d\.])\b(\d+)\b(?!\s*[kKmMbB\.\d])', prefix_text)
        stt_val = stt_candidates[-1] if stt_candidates else str(default_idx)
        items.append((stt_val, clean_url))
        default_idx += 1
    return items


def natural_sort_key(item_dict):
    stt_str = str(item_dict.get('stt', '')).strip()
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', stt_str)]


def format_account_display(full_name, username):
    u_clean = username.lstrip('@').strip() if username and username != 'N/A' else ''
    fn_clean = clean_display_name(full_name)
    if fn_clean != 'N/A' and u_clean:
        return f"@{u_clean}" if fn_clean.lower() == u_clean.lower() else f"{fn_clean} (@{u_clean})"
    return f"@{u_clean}" if u_clean else (fn_clean if fn_clean != 'N/A' else 'N/A')


PROFILE_CACHE = {}


async def fetch_url_text_fast(context, url, timeout_ms=3500):
    page = await context.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        await asyncio.sleep(0.35)
        html_txt = await page.content()
        try:
            body_txt = await page.inner_text("body")
        except Exception:
            body_txt = ""
        return html_txt + "\n" + body_txt
    except Exception:
        return ""
    finally:
        await page.close()


async def resolve_profile_fast(context, username, initial_fn='N/A', initial_followers='N/A'):
    c_key = username.lower()
    if c_key in PROFILE_CACHE:
        return PROFILE_CACHE[c_key]

    full_name = clean_display_name(initial_fn)
    followers = parse_and_round_follower(initial_followers)

    if full_name == 'N/A' or followers == 'N/A':
        q = quote_plus(f'"(@{username})" instagram')
        # Bắn đồng thời 3 cổng siêu nhẹ cùng 1 lúc (~2.5s xong tất cả)
        blobs = await asyncio.gather(
            fetch_url_text_fast(context, f"https://www.bing.com/search?q={q}", 3500),
            fetch_url_text_fast(context, f"https://search.brave.com/search?q={q}", 3500),
            fetch_url_text_fast(context, f"https://www.instagram.com/{username}/", 3500)
        )
        for blob in blobs:
            if not blob:
                continue
            fn_b, flw_b = extract_profile_from_blob(blob, username)
            if full_name == 'N/A' and fn_b != 'N/A':
                full_name = fn_b
            if followers == 'N/A' and flw_b != 'N/A':
                followers = flw_b
            if full_name != 'N/A' and followers != 'N/A':
                break

    res = {'full_name': full_name, 'followers': followers}
    if full_name != 'N/A' or followers != 'N/A':
        PROFILE_CACHE[c_key] = res
    return res


async def scan_post_step1(context, stt, original_url):
    target_username = None
    post_date = 'N/A'
    found_fn = 'N/A'
    found_flw = 'N/A'

    media_match = re.search(r'instagram\.com/(?:reel|reels|p)/([a-zA-Z0-9_\-]+)', original_url, re.IGNORECASE)
    profile_match = re.search(r'instagram\.com/([a-zA-Z0-9_\.\-]+)', original_url, re.IGNORECASE)

    if media_match:
        shortcode = media_match.group(1)
        # Ưu tiên /embed/ trước vì tải cực nhanh (~0.6s) và luôn có sẵn username + ngày
        emb_html = await fetch_url_text_fast(context, f"https://www.instagram.com/p/{shortcode}/embed/", 3500)
        if emb_html:
            post_date = extract_date_from_html(emb_html, shortcode)
            u_m = re.search(r'"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', emb_html) or \
                  re.search(r'class=["\']UsernameText["\'][^>]*>([^<]+)<', emb_html, re.IGNORECASE)
            if u_m and is_valid_username(u_m.group(1).replace('@', '').strip()):
                target_username = u_m.group(1).replace('@', '').strip()
                found_fn, found_flw = extract_profile_from_blob(emb_html, target_username)

        # Chỉ mở trang gốc nếu /embed/ chưa có đủ ngày hoặc username
        if post_date == 'N/A' or not target_username:
            orig_html = await fetch_url_text_fast(context, original_url, 4500)
            if orig_html:
                if post_date == 'N/A':
                    post_date = extract_date_from_html(orig_html, shortcode)
                if not target_username:
                    u_m = re.search(r'"owner"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', orig_html) or \
                          re.search(r'"user"\s*:\s*\{[^}]*?"username"\s*:\s*"([a-zA-Z0-9_\.\-]+)"', orig_html)
                    if u_m and is_valid_username(u_m.group(1)):
                        target_username = u_m.group(1)
                if target_username:
                    fn2, flw2 = extract_profile_from_blob(orig_html, target_username)
                    if found_fn == 'N/A':
                        found_fn = fn2
                    if found_flw == 'N/A':
                        found_flw = flw2

    elif profile_match and is_valid_username(profile_match.group(1)):
        target_username = profile_match.group(1)

    return {
        'stt': stt,
        'url_goc': original_url,
        'username': target_username or 'N/A',
        'ten_hien_thi': found_fn,
        'followers': found_flw,
        'ngay_dang': post_date
    }


def threads_parts(url):
    parsed = urlparse(url)
    if parsed.hostname not in ('threads.net', 'www.threads.net', 'm.threads.net', 'threads.com', 'www.threads.com', 'm.threads.com'):
        return None
    return re.fullmatch(r'/@([A-Za-z0-9_.]+)/post/([A-Za-z0-9_-]+)/?', parsed.path)


async def scan_threads(context, stt, url):
    item = dict(stt=stt, url_goc=url, username='N/A', ten_hien_thi='N/A', followers='N/A', ngay_dang='N/A', platform='Threads')
    match = threads_parts(url)
    parsed = urlparse(url)
    share = parsed.hostname in ('threads.net', 'www.threads.net', 'm.threads.net', 'threads.com', 'www.threads.com', 'm.threads.com') and re.fullmatch(r'/share/[A-Za-z0-9_-]+/?', parsed.path)
    if not match and not share:
        item['threads_error'] = 'Link bài viết không hợp lệ'
        return item
    page = await context.new_page()
    try:
        if share:
            item['threads_error'] = 'Không xác định được bài viết từ link chia sẻ'
            await page.goto(url, wait_until='domcontentloaded', timeout=15000)
            if not threads_parts(page.url):
                await page.wait_for_url(lambda u: bool(threads_parts(u)), timeout=8000)
            match = threads_parts(page.url)
            if not match:
                return item
        else:
            username, code = match.groups()
            await page.goto(f'https://www.threads.com/@{username}/post/{code}', wait_until='domcontentloaded', timeout=15000)
        username, code = match.groups()
        item['username'] = username
        item.pop('threads_error', None)
        try:
            await page.locator('time').first.wait_for(timeout=5000)
        except Exception:
            pass
        # Only accept timestamps linked to the requested post.
        dates = await page.locator('time[datetime]').evaluate_all("""els => els.map(e => ({date:e.getAttribute('datetime'), href:e.closest('a')?.href || ''}))""")
        for entry in dates:
            linked = threads_parts(entry['href'])
            if linked and linked.group(1).lower() == username.lower() and linked.group(2) == code:
                try:
                    dt = datetime.fromisoformat(entry['date'].replace('Z', '+00:00'))
                    if dt.tzinfo is not None and dt.astimezone(VN_TZ).date() <= get_vn_today():
                        item['ngay_dang'] = dt.astimezone(VN_TZ).strftime('%d/%m/%Y')
                        break
                except (ValueError, TypeError):
                    pass
    except Exception:
        pass
    finally:
        await page.close()
    return item


async def threads_profile(context, item):
    username = item['username']
    if username == 'N/A':
        return item
    page = await context.new_page()
    try:
        await page.goto(f'https://www.threads.com/@{username}', wait_until='domcontentloaded', timeout=15000)
        await asyncio.sleep(1)
        if urlparse(page.url).path.rstrip('/').lower() != ('/@' + username).lower():
            return item
        # Use profile metadata only when it identifies the requested username.
        title = await page.locator('meta[property="og:title"]').get_attribute('content', timeout=2500)
        if title and re.search(r'\(@' + re.escape(username) + r'\)', title, re.I):
            item['ten_hien_thi'] = clean_display_name(title.split('(@', 1)[0])
            desc = await page.locator('meta[property="og:description"]').get_attribute('content', timeout=2500)
            if desc:
                m = re.match(r'\s*([0-9]+(?:[.,][0-9]+)*\s*(?:K|M|B)?)\s+followers\b', desc, re.I)
                if m:
                    item['followers'] = parse_and_round_follower(m.group(1))
    except Exception:
        pass
    finally:
        await page.close()
    return item


async def process_threads(context, items, filter_enabled):
    kept, skipped = [], []
    for stt, url in items:
        item = await scan_threads(context, stt, url)
        ok, reason = check_date_filter(item['ngay_dang'], filter_enabled)
        if item.get('threads_error') or not ok:
            skipped.append(dict(stt=stt, url=url, reason='Threads – ' + (item.get('threads_error') or reason)))
            continue
        item = await threads_profile(context, item)
        item['account_display'] = format_account_display(item['ten_hien_thi'], item['username'])
        kept.append(item)
    return kept, skipped


async def process_batch_items(context, items_with_stt, filter_enabled=True):
    valid_results = []
    skipped_results = []

    sem1 = asyncio.Semaphore(10)

    async def worker_step1(stt, url):
        async with sem1:
            return await scan_post_step1(context, stt, url)

    raw_posts = await asyncio.gather(*[worker_step1(stt, url) for stt, url in items_with_stt])
    raw_posts.sort(key=natural_sort_key)

    passed_posts = []
    for item in raw_posts:
        is_ok, reason = check_date_filter(item['ngay_dang'], filter_enabled)
        if is_ok:
            passed_posts.append(item)
        else:
            skipped_results.append({'stt': item['stt'], 'url': item['url_goc'], 'reason': reason})

    sem2 = asyncio.Semaphore(8)

    async def worker_step2(item):
        async with sem2:
            uname = item['username']
            fn = clean_display_name(item['ten_hien_thi'])
            flw = item['followers']
            if uname != 'N/A':
                prof = await resolve_profile_fast(context, uname, fn, flw)
                fn = prof['full_name']
                flw = prof['followers']
            item['ten_hien_thi'] = fn
            item['followers'] = flw
            item['account_display'] = format_account_display(fn, uname)
            print(f"   -> [STT {item['stt']}] {item['account_display']} | Follow: {flw} | Ngày: {item['ngay_dang']}")
            return item

    valid_results = await asyncio.gather(*[worker_step2(it) for it in passed_posts])
    valid_results.sort(key=natural_sort_key)
    return valid_results, skipped_results


def push_to_google_sheet(sheet_url, data_row):
    if not sheet_url:
        return
    try:
        payload = {
            "stt": data_row.get("stt", ""),
            "url_goc": data_row.get("url_goc", ""),
            "username": data_row.get("username", ""),
            "ten_hien_thi": data_row.get("ten_hien_thi", ""),
            "followers": data_row.get("followers", ""),
            "following": "N/A",
            "bai_viet": "N/A",
            "ngay_dang": data_row.get("ngay_dang", "N/A")
        }
        requests.post(sheet_url, json=payload, timeout=10)
    except Exception:
        pass


def send_telegram_message(token, chat_id, text):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in [text[i:i + 3800] for i in range(0, len(text), 3800)]:
        try:
            requests.post(url, json={"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}, timeout=15)
        except Exception:
            pass


def format_telegram_results_messages(valid_results):
    messages = []
    current_msg = ""
    for item in valid_results:
        block = (
            f"✅ [STT {item['stt']}]" + (" – THREADS" if item.get("platform") == "Threads" else "") + "\n"
            + f"1. Tên tài khoản: {item['account_display']}\n"
            f"2. Số follow: {item['followers']}\n"
            f"3. URL bài viết: {item['url_goc']}\n"
            f"4. Ngày đăng: {item['ngay_dang']}\n"
            f"────────────────────\n"
        )
        if len(current_msg) + len(block) > 3500:
            messages.append(current_msg.strip())
            current_msg = block
        else:
            current_msg += block
    if current_msg.strip():
        messages.append(current_msg.strip())
    return messages


async def run_telegram_bot(token, sheet_url, initial_filter_enabled=True):
    base_url = f"https://api.telegram.org/bot{token}"
    offset = None
    filter_enabled = initial_filter_enabled

    me = requests.get(f"{base_url}/getMe", timeout=10).json()
    if not me.get("ok"):
        print("❌ Token Telegram không hợp lệ!")
        return

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--disable-blink-features=AutomationControlled"]
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            viewport={'width': 1366, 'height': 768},
            locale="en-US"
        )
        await context.route(
            "**/*",
            lambda route: route.abort() if route.request.resource_type in ["image", "media", "font", "stylesheet"] else route.continue_()
        )

        print(f"⚡ BOT @{me['result']['username']} SIÊU TỐC ĐÃ SẴN SÀNG (V8)! Hôm nay: {get_vn_today().strftime('%d/%m/%Y')} | Mốc giữ bài: từ {get_cutoff_date().strftime('%d/%m/%Y')} trở lên")

        while True:
            try:
                params = {"timeout": 30, "allowed_updates": ["message"]}
                if offset:
                    params["offset"] = offset
                resp = await asyncio.to_thread(requests.get, f"{base_url}/getUpdates", params=params, timeout=35)
                data = resp.json()
                if not data.get("ok"):
                    await asyncio.sleep(2)
                    continue

                for update in data.get("result", []):
                    offset = update["update_id"] + 1
                    msg = update.get("message")
                    if not msg:
                        continue

                    chat_id = msg["chat"]["id"]
                    text = msg.get("text") or msg.get("caption") or ""
                    cmd = text.strip().lower()
                    today_str = get_vn_today().strftime('%d/%m/%Y')
                    cutoff_str = get_cutoff_date().strftime('%d/%m/%Y')

                    if cmd in ["/start", "/help"]:
                        send_telegram_message(token, chat_id,
                            f"⚡ SocialCheck Instagram + Facebook + Threads (Hôm nay: {today_str})\n"
                            f"📌 Mốc lọc tự động: Giữ bài từ {cutoff_str} trở lên (dưới {cutoff_str} loại bỏ)\n"
                            f"• /loc_on : Bật lọc theo mốc ngày tháng trước\n"
                            f"• /loc_off : Tắt lọc (Lấy tất cả)\n"
                            f"• /status : Kiểm tra trạng thái & mốc ngày hiện tại\n"
                            f"Bộ lọc áp dụng cho Instagram, Facebook và Threads."
                        )
                        continue
                    elif cmd == "/loc_on":
                        filter_enabled = True
                        send_telegram_message(token, chat_id, f"✅ Đã bật lọc: Giữ bài từ {cutoff_str} trở lên (dưới {cutoff_str} bỏ).")
                        continue
                    elif cmd == "/loc_off":
                        filter_enabled = False
                        send_telegram_message(token, chat_id, "🔓 Đã tắt bộ lọc ngày (Lấy tất cả).")
                        continue
                    elif cmd == "/status":
                        st = f"BẬT (Giữ từ {cutoff_str} trở lên)" if filter_enabled else "TẮT"
                        send_telegram_message(token, chat_id, f"🟢 SocialCheck đang chạy!\n📅 Hôm nay: {today_str}\n⚙️ Bộ lọc: {st}")
                        continue

                    items = extract_stt_and_urls(text)
                    if not items:
                        continue

                    filter_label = f"Mốc giữ bài: từ {cutoff_str} trở lên" if filter_enabled else "Không lọc ngày"
                    send_telegram_message(token, chat_id, f"⚡ Đang quét nhanh {len(items)} link ({filter_label})...")
                    t0 = time.time()
                    ig_items = [(stt, url) for stt, url in items if (urlparse(url).hostname or "").removeprefix("www.").removeprefix("m.") == "instagram.com"]
                    fb_items = [(stt, url) for stt, url in items if allowed_facebook(url)]
                    valid_results, skipped_results = await process_batch_items(context, ig_items, filter_enabled)
                    th_items = [(stt, url) for stt, url in items if (urlparse(url).hostname or "").removeprefix("www.").removeprefix("m.") in ("threads.net", "threads.com")]
                    th_results, th_skipped = await process_threads(context, th_items, filter_enabled)
                    skipped_results.extend(th_skipped)
                    fb_messages = []
                    fb_kept = 0
                    for stt, url in fb_items:
                        try:
                            result = await asyncio.to_thread(inspect_facebook, url)
                            post_date = facebook_date_string(result)
                            keep, reason = check_date_filter(post_date, filter_enabled)
                            if not keep:
                                skipped_results.append({'stt': stt, 'url': url, 'reason': f"Facebook – {result.get('name') or 'Không rõ tên'} – {reason}"})
                                continue
                            fb_kept += 1
                            fb_messages.append(f"[STT {stt}]\n{format_facebook(result)}\nURL: {url}")
                        except Exception as exc:
                            if filter_enabled:
                                skipped_results.append({'stt': stt, 'url': url, 'reason': f'Facebook – Không rõ ngày (N/A; {type(exc).__name__})'})
                            else:
                                fb_messages.append(f"[STT {stt}] Facebook: Không truy xuất được ({type(exc).__name__})")
                    for stt, url in items:
                        if (stt, url) not in ig_items and (stt, url) not in fb_items and (stt, url) not in th_items:
                            skipped_results.append({'stt': stt, 'url': url, 'reason': 'Nền tảng hoặc link chưa hỗ trợ'})
                    elapsed = round(time.time() - t0, 1)

                    for item in valid_results:
                        await asyncio.to_thread(push_to_google_sheet, sheet_url, item)

                    send_telegram_message(token, chat_id,
                        f"🎉 XONG TRONG {elapsed}s!\n"
                        f"• Nhận: {len(items)} | Instagram giữ: {len(valid_results)} | Facebook giữ: {fb_kept} | Threads giữ: {len(th_results)} | Loại: {len(skipped_results)}"
                    )

                    for r_msg in format_telegram_results_messages(sorted(valid_results + th_results, key=natural_sort_key)):
                        send_telegram_message(token, chat_id, r_msg)

                    for fb_msg in fb_messages:
                        send_telegram_message(token, chat_id, fb_msg)

                    if skipped_results:
                        skip_lines = ["🚫 Link bị loại:"] + [f"- [STT {s['stt']}] {s['reason']}" for s in skipped_results[:25]]
                        send_telegram_message(token, chat_id, "\n".join(skip_lines))

            except Exception as e:
                print(f"[Lỗi]: {str(e).replace(token, '[REDACTED]')}")
                await asyncio.sleep(2)


def main():
    if not DEFAULT_TELEGRAM_TOKEN:
        raise SystemExit("Thiếu BOT_TOKEN")
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(run_telegram_bot(DEFAULT_TELEGRAM_TOKEN, DEFAULT_SHEET_URL, DEFAULT_FILTER_ENABLED))


if __name__ == "__main__":
    main()
