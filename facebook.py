import re
import os
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, urljoin, parse_qs
import requests
import yt_dlp

TZ = timezone(timedelta(hours=7))

def allowed(url):
    p = urlparse(url)
    return p.scheme == 'https' and (p.hostname == 'facebook.com' or (p.hostname or '').endswith('.facebook.com') or p.hostname == 'fb.watch') and not p.username and not p.password and p.port in (None, 443)

def profile_url(url):
    if not url or not allowed(url): return False
    p = urlparse(url)
    path = p.path.strip('/')
    if path == 'profile.php': return bool(parse_qs(p.query).get('id'))
    return bool(re.fullmatch(r'[A-Za-z0-9.]+', path)) and path.lower() not in {'watch','reel','reels','video','videos','share','login','login.php','home.php','groups','pages','help','search','marketplace','photo.php','story.php','permalink.php','index.php','privacy','policies','checkpoint','recover','settings'}

def close_prompt(page):
    for label in ('Close','Dismiss','Not now','Đóng','Lúc khác'):
        try:
            btn = page.get_by_role('dialog').get_by_role('button', name=label, exact=True).first
            if btn.is_visible(): btn.click(timeout=1000)
        except Exception: pass

def author_link(page, name):
    if not name: return None
    candidates = page.locator('a[href]').evaluate_all(r"""(links, name) => links.filter(a => {
        const norm = s => (s || '').trim().replace(/\s+/g, ' ').toLowerCase();
        const labels = [a.innerText, a.getAttribute('aria-label'), ...Array.from(a.querySelectorAll('img')).map(i => i.alt)];
        return labels.some(x => norm(x) === norm(name));
    }).map(a => a.href)""", name)
    valid = list(dict.fromkeys(u for u in candidates if profile_url(u)))
    return valid[0] if len(valid) == 1 else None

def read_followers(text):
    pattern = r'(?<![\w.,])([0-9]+(?:[.,][0-9]+)*(?:\s*(?:K|M|B|triệu|nghìn|ngàn))?)\s+(?:người theo dõi|followers?)\b'
    values = list(dict.fromkeys(m.group(1).strip() for m in re.finditer(pattern, text, re.I)))
    return values[0] + ' (hiển thị)' if len(values) == 1 else None

def inspect(url):
    if not allowed(url):
        raise ValueError('Link Facebook không hợp lệ')
    original = url
    try:
        for _ in range(6):
            with requests.get(url, timeout=12, allow_redirects=False, stream=True) as r:
                if not r.is_redirect: break
                from urllib.parse import urljoin
                target = urljoin(url, r.headers['Location'])
                if not allowed(target): break
                url = target
    except requests.RequestException:
        url = original
    info = {}
    try:
        with yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True, 'skip_download': True, 'no_playlist': True, 'socket_timeout': 15, 'retries': 0, 'extractor_retries': 0, 'allowed_extractors': ['facebook.*']}) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception:
        pass
    data = {'name': info.get('uploader') or info.get('channel'), 'username': None, 'followers': info.get('channel_follower_count'), 'views': info.get('view_count'), 'timestamp': info.get('timestamp'), 'date': info.get('upload_date')}
    profile = info.get('uploader_url') or info.get('channel_url')
    if profile and allowed(profile):
        path = urlparse(profile).path.strip('/')
        if re.fullmatch(r'[A-Za-z0-9.]+', path) and not path.isdigit() and path not in ('profile.php','watch','reel','video','share','login.php'):
            data['username'] = path
    if os.getenv('USE_BROWSER') == '1' and any(data[k] is None for k in ('name','views','followers','username')):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page(locale='en-US')
                    page.goto(url, wait_until='domcontentloaded', timeout=20000)
                    close_prompt(page)
                    try: page.wait_for_timeout(2500)
                    except Exception: pass
                    # Only use explicit video metadata, not arbitrary page-wide counts.
                    for key, selector in [('views','meta[itemprop="interactionCount"]')]:
                        if data[key] is None:
                            # interactionCount alone is ambiguous; do not treat as views.
                            pass
                    if data['timestamp'] is None and data['date'] is None:
                        el = page.locator('meta[itemprop="uploadDate"]').first
                        if el.count():
                            value = el.get_attribute('content')
                            if value:
                                dt = datetime.fromisoformat(value.replace('Z','+00:00'))
                                if dt.tzinfo: data['timestamp'] = dt.timestamp()
                    # Resolve the author's named link or avatar, not a random profile.
                    if not profile_url(profile):
                        profile = author_link(page, data['name'])
                    if profile_url(profile):
                        print('[Facebook] Author profile:', profile, flush=True)
                        page.goto(profile, wait_until='domcontentloaded', timeout=20000)
                        close_prompt(page)
                        page.wait_for_timeout(2500)
                        if profile_url(page.url):
                            path = urlparse(page.url).path.strip('/')
                            if path != 'profile.php' and not path.isdigit():
                                data['username'] = path
                            if data['followers'] is None:
                                main = page.get_by_role('main').first
                                if main.count():
                                    text = main.inner_text(timeout=5000)
                                else:
                                    text = page.locator('body').inner_text(timeout=5000)
                                # Limit to the header and require the known author name.
                                header = '\n'.join(text.splitlines()[:25])
                                if data['name'] and data['name'].casefold() in header.casefold():
                                    data['followers'] = read_followers(header)
                    else:
                        print('[Facebook] No unambiguous author profile link', flush=True)
                finally: browser.close()
        except Exception as e:
            print("[Facebook] Browser error:", type(e).__name__, str(e)[:300], flush=True)
    return data

def format_result(data):
    def show(v):
        if v is None or v == '': return 'Không truy xuất được'
        return f'{v:,}'.replace(',', '.') if isinstance(v,int) else str(v)
    date = 'Không truy xuất được'; age = 'Không xác định'; status = '⚠️ Chưa xác định điều kiện 30 ngày'
    now = datetime.now(TZ)
    try:
        if data['timestamp'] is not None:
            dt = datetime.fromtimestamp(data['timestamp'], TZ)
            delta = now - dt
            date = dt.strftime('%d/%m/%Y %H:%M:%S (GMT+7)')
            age = f'{delta.days} ngày trước' if delta.total_seconds() >= 0 else 'Ngày trong tương lai'
            status = '✅ Trong vòng 30 ngày' if timedelta(0) <= delta <= timedelta(days=30) else '❌ Ngoài điều kiện 30 ngày'
        elif data['date']:
            dt = datetime.strptime(data['date'], '%Y%m%d')
            date = dt.strftime('%d/%m/%Y') + ' (chưa rõ giờ/múi giờ)'
    except (ValueError, TypeError, OverflowError): pass
    return '\n'.join(['FACEBOOK', '👤 Tên: '+show(data['name']), '🔗 Username: '+show(data['username']), '👥 Followers: '+show(data['followers']), '👁 Views: '+show(data['views']), '📅 Ngày đăng: '+date, '⏳ Thời gian: '+age, status])
