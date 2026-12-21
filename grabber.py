#!/usr/bin/env python3

import argparse
import os
import re
import shutil
import sys
import time
from urllib.parse import unquote, urljoin, urlparse

try:
    import requests
    import yt_dlp
    from bs4 import BeautifulSoup
    from tqdm import tqdm
except ImportError as e:
    sys.exit(
        f"[!] can't find: '{e.name}, please run: pip3 install yt-dlp requests beautifulsoup4 tqdm"
    )

# conf
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

RETRIES = 3
MAX_REDIRECTS = 5
MIN_VIDEO_BYTES = 200_000
BROWSER_WAIT = 40
DEFAULT_CLICKS = 6        # bypass ads
CLICK_INTERVAL = 1.5
VERIFY_SSL = True
_ssl_hint_shown = False

AD_DOMAINS = {
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "google-analytics.com", "googletagmanager.com", "adservice.google.com",
    "popads.net", "popcash.net", "propellerads.com", "exoclick.com",
    "juicyads.com", "adsterra.com", "highperformanceformat.com",
    "onclickads.net", "onclasrv.com", "clickadu.com", "trafficjunky.com",
    "adcash.com", "hilltopads.net", "a-ads.com", "histats.com",
    "taboola.com", "outbrain.com", "mgid.com", "ad-maven.com",
    "admaven.com", "adnxs.com", "popunder.net", "pubadx.one",
    "adskeeper.com", "revcontent.com", "yllix.com", "ero-advertising.com",
}

MEDIA_RE = re.compile(
    r"https?://[^\s\"'<>\\]+?\.(?:m3u8|mp4)(?:\?[^\s\"'<>\\]*)?", re.IGNORECASE
)

PLAY_JS = (
    "document.querySelectorAll('video').forEach(v=>{v.muted=true;"
    "const p=v.play();if(p&&p.catch)p.catch(()=>{});})"
)


# utils
def info(msg):
    print(f"[*] {msg}", flush=True)


def ok(msg):
    print(f"[+] {msg}", flush=True)


def warn(msg):
    print(f"[!] {msg}", flush=True)


def ssl_hint():
    global _ssl_hint_shown
    if _ssl_hint_shown or not VERIFY_SSL:
        return

    _ssl_hint_shown = True
    warn("unable to verify the SSL certificate.")


def host_of(url):
    return (urlparse(url).hostname or "").lower()


def base_domain(host):
    # e.g: a.b.example.com -> example.com
    parts = host.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in {
        "co", "com", "net", "org", "ac", "or", "go", "web", "my"
    }:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def is_ad(url):
    h = host_of(url)
    return any(h == d or h.endswith("." + d) for d in AD_DOMAINS)


def is_media_url(url):
    return urlparse(url).path.lower().endswith((".m3u8", ".mp4"))


def make_headers(referer=None):
    headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
    }

    if referer:
        p = urlparse(referer)
        headers["Referer"] = referer
        headers["Origin"] = f"{p.scheme}://{p.netloc}"
    return headers


def safe_name(text, default="video"):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", text or "")
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:120] or default


def unique_path(outdir, base, ext):
    base = safe_name(base)
    if base.lower().endswith(ext):
        base = base[: -len(ext)]

    path = os.path.join(outdir, base + ext)
    i = 1
    while os.path.exists(path):
        path = os.path.join(outdir, f"{base}_{i}{ext}")
        i += 1
    return path


def filename_from_url(url):
    base = os.path.splitext(os.path.basename(unquote(urlparse(url).path)))[0]
    return base or f"video_{int(time.time())}"


# yt_dlp
def _progress_hook_factory():
    state = {"bar": None}

    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if state["bar"] is None:
                state["bar"] = tqdm(total=total, unit="B", unit_scale=True, desc="Downloading")

            bar = state["bar"]
            if total:
                bar.total = total

            bar.n = d.get("downloaded_bytes", 0)
            bar.refresh()
        elif d["status"] == "finished" and state["bar"] is not None:
            state["bar"].close()
            state["bar"] = None

    return hook


class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def ytdlp_download(url, outdir, name, quality, referer=None):
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    if not has_ffmpeg:
        warn("FFmpeg not found. HLS downloads may not work as expected.")

    q = f"[height<={quality}]" if quality else ""
    fmt = f"bv*{q}+ba/b{q}/bv*+ba/b" if has_ffmpeg else f"b{q}/b"
    stem = name.replace("%", "%%") if name else "%(title).120B"

    opts = {
        "format": fmt,
        "outtmpl": os.path.join(outdir, stem + ".%(ext)s"),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentLogger(),
        "nocheckcertificate": not VERIFY_SSL,
        "retries": RETRIES,
        "fragment_retries": RETRIES,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [_progress_hook_factory()],
    }

    if referer:
        opts["http_headers"] = make_headers(referer)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(url, download=True)
            if not result:
                return None

            if result.get("entries"):
                result = next((e for e in result["entries"] if e), result)

            downloads = result.get("requested_downloads") or []
            if downloads and downloads[0].get("filepath"):
                return downloads[0]["filepath"]

            return ydl.prepare_filename(result)
    except Exception as e:
        msg = str(e).replace("\n", " ")
        warn(f"yt-dlp failed: {msg[:160]}")
        if "CERTIFICATE_VERIFY_FAILED" in msg or "SSL" in msg:
            ssl_hint()
        return None


# requests + bs4
def fetch_html(url, referer=None):
    session = requests.Session()
    session.verify = VERIFY_SSL
    session.max_redirects = MAX_REDIRECTS
    for attempt in range(1, RETRIES + 1):
        try:
            r = session.get(url, headers=make_headers(referer), timeout=20, verify=VERIFY_SSL)
            r.raise_for_status()
            if "html" not in r.headers.get("Content-Type", "").lower():
                return None
            return r.text, r.url
        except requests.TooManyRedirects:
            warn(f"too many redirects (>{MAX_REDIRECTS}). skipping: {url[:80]}")
            return None
        except requests.exceptions.SSLError:
            warn(f"SSL error while accessing: {url[:80]}")
            ssl_hint()
            return None
        except requests.RequestException as e:
            if attempt == RETRIES:
                warn(f"failed to fetch page ({url[:80]}): {e}")
                return None
            time.sleep(2 * attempt)
    return None


def extract_media_urls(html, base_url):
    text = html.replace("\\/", "/").replace("&amp;", "&")
    found = [m.group(0) for m in MEDIA_RE.finditer(text)]

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["video", "source"]):
        for attr in ("src", "data-src"):
            val = tag.get(attr)
            if val and not val.startswith(("blob:", "data:")):
                found.append(urljoin(base_url, val))

    result = []
    for u in found:
        u = u.rstrip("\\'\",;)")
        if u.startswith("http") and not is_ad(u) and u not in result:
            result.append(u)
    return result


def find_via_html(url):
    results, visited, title = [], set(), [None]

    def walk(page_url, referer, depth):
        if depth < 0 or page_url in visited or is_ad(page_url):
            return
        visited.add(page_url)

        fetched = fetch_html(page_url, referer)
        if not fetched:
            return

        html, final_url = fetched
        soup = BeautifulSoup(html, "html.parser")
        if title[0] is None and soup.title and soup.title.string:
            title[0] = soup.title.string.strip()

        for media in extract_media_urls(html, final_url):
            if media not in [r[0] for r in results]:
                results.append((media, final_url))

        for frame in soup.find_all("iframe"):
            src = frame.get("src") or frame.get("data-src")
            if src and not src.startswith(("about:", "javascript:", "data:")):
                walk(urljoin(final_url, src), final_url, depth - 1)

    walk(url, None, 2)
    results.sort(key=lambda r: 0 if ".m3u8" in r[0].lower() else 1)
    return title[0], results


# playwright (headless)
SRC_JS = (
    "Array.from(document.querySelectorAll('video'))"
    ".map(v => v.currentSrc || v.src).filter(s => s && s.startsWith('http'))"
)


def _player_point(page):
    best, best_area = None, 0
    for fr in page.frames:
        selector = "video, iframe" if fr == page.main_frame else "video"
        try:
            handles = fr.query_selector_all(selector)
        except Exception:
            continue

        for h in handles:
            try:
                box = h.bounding_box()
            except Exception:
                continue
            if box and box["width"] >= 200 and box["height"] >= 120:
                area = box["width"] * box["height"]
                if area > best_area:
                    best, best_area = h, area

    if best is None:
        return None

    try:
        best.scroll_into_view_if_needed(timeout=1500)
        box = best.bounding_box()
    except Exception:
        return None

    if not box:
        return None

    vp = page.viewport_size or {"width": 1280, "height": 720}
    x = min(max(box["x"] + box["width"] / 2, 5), vp["width"] - 5)
    y = min(max(box["y"] + box["height"] / 2, 5), vp["height"] - 5)
    return x, y


def find_via_browser(url, clicks=DEFAULT_CLICKS, wait=BROWSER_WAIT, headed=False):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        warn("Playwright is not installed, browser fallback is unavailable. "
             "install it with: pip3 install playwright && playwright install chromium")
        return None, []

    found, title, popups = [], None, [0]
    origin = base_domain(host_of(url))

    def add_found(u, ref):
        if not u.startswith("http") or is_ad(u) or u in [f[0] for f in found]:
            return
        found.append((u, ref if (ref or "").startswith("http") else url))

    def has_hls():
        return any(".m3u8" in urlparse(f[0]).path.lower() for f in found)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=not headed,
                args=["--disable-blink-features=AutomationControlled"],
            )
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 720},
                                      ignore_https_errors=not VERIFY_SSL)
            page = ctx.new_page()

            # popup langsung ditutup
            def on_new_page(pg):
                if pg != page:
                    popups[0] += 1
                    try:
                        pg.close()
                    except Exception:
                        pass

            ctx.on("page", on_new_page)
            page.on("dialog", lambda d: d.dismiss())

            # prevent new tab (popup), jadi tetap stay di domain utama.
            def route_handler(route, request):
                try:
                    u = request.url
                    if is_ad(u) or request.resource_type in ("image", "font"):
                        return route.abort()

                    if request.is_navigation_request():
                        try:
                            frame = request.frame
                        except Exception:
                            return route.abort()  # frame tak tersedia = popup

                        if frame.page != page:
                            return route.abort()

                        if (frame == page.main_frame
                                and base_domain(host_of(u)) != origin):
                            return route.abort()
                except Exception:
                    pass
                return route.continue_()

            ctx.route("**/*", route_handler)

            def on_response(resp):
                u = resp.url
                ctype = (resp.headers.get("content-type") or "").lower()
                if is_media_url(u) or "mpegurl" in ctype:
                    try:
                        ref = resp.frame.url
                    except Exception:
                        ref = url
                    add_found(u, ref)
            ctx.on("response", on_response)

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                warn(f"failed to load page: {str(e)[:100]}")

            start, n_clicks, last_click = time.time(), 0, 0.0
            while time.time() - start < wait:
                if found and (has_hls() or n_clicks >= clicks):
                    break

                for fr in page.frames:
                    try:
                        fr.evaluate(PLAY_JS)
                    except Exception:
                        pass

                if n_clicks < clicks and time.time() - last_click >= CLICK_INTERVAL:
                    point = _player_point(page)
                    if point is None and time.time() - start >= 8:
                        vp = page.viewport_size or {"width": 1280, "height": 720}
                        point = (vp["width"] / 2, vp["height"] / 2)

                    if point:
                        try:
                            page.mouse.click(*point)
                        except Exception:
                            pass

                        n_clicks += 1
                        last_click = time.time()
                        info(f"Player click {n_clicks}/{clicks} "
                             f"(popups closed: {popups[0]}, video links found: {len(found)})")

                for fr in page.frames:
                    try:
                        for s in fr.evaluate(SRC_JS):
                            add_found(s, fr.url)
                    except Exception:
                        pass

                page.wait_for_timeout(700)

            if found:
                page.wait_for_timeout(1500)
            try:
                title = page.title()
            except Exception:
                pass

            ok(f"Browser finished: {n_clicks} clicks, {popups[0]} popups closed, "
               f"{len(found)} video links found.")
            browser.close()
    except Exception as e:
        warn(f"Playwright error: {str(e)[:150]}")
        if "Executable doesn't exist" in str(e):
            warn("Run: playwright install chromium")
    return title, found


class NotVideo(Exception):
    """ads or redirect link."""


def download_direct(url, outdir, name, referer):
    session = requests.Session()
    session.verify = VERIFY_SSL
    session.max_redirects = MAX_REDIRECTS
    part = None

    for attempt in range(1, RETRIES + 1):
        try:
            with session.get(url, headers=make_headers(referer), stream=True,
                             timeout=(10, 30), verify=VERIFY_SSL) as r:
                r.raise_for_status()

                ctype = r.headers.get("Content-Type", "").lower()
                if any(x in ctype for x in ("text/", "html", "json", "image/")):
                    raise NotVideo(f"Not a video file (Content-Type: {ctype or 'unknown'})")

                total = int(r.headers.get("Content-Length") or 0)
                if 0 < total < MIN_VIDEO_BYTES:
                    raise NotVideo(f"file is too small ({total} bytes)")

                target = unique_path(outdir, name or filename_from_url(url), ".mp4")
                part = target + ".part"
                with open(part, "wb") as f, tqdm(
                    total=total or None, unit="B", unit_scale=True, desc="Downloading"
                ) as bar:
                    for chunk in r.iter_content(256 * 1024):
                        if chunk:
                            f.write(chunk)
                            bar.update(len(chunk))

                if os.path.getsize(part) < MIN_VIDEO_BYTES:
                    raise NotVideo("downloaded file is too small")
                os.replace(part, target)
                return target

        except NotVideo:
            if part and os.path.exists(part):
                os.remove(part)
            raise
        except requests.TooManyRedirects:
            raise NotVideo(f"too many redirects (>{MAX_REDIRECTS}), possibly an ad link.")
        except requests.exceptions.SSLError:
            if part and os.path.exists(part):
                os.remove(part)
            warn(f"SSL error while downloading: {url[:80]}")
            ssl_hint()
            return None
        except (requests.RequestException, OSError) as e:
            if part and os.path.exists(part):
                os.remove(part)
            warn(f"attempt {attempt}/{RETRIES} failed: {e}")
            time.sleep(2 * attempt)
    return None


def download_media(media_url, referer, outdir, name, quality):
    if urlparse(media_url).path.lower().endswith(".m3u8"):
        return ytdlp_download(media_url, outdir, name, quality, referer)
    try:
        return download_direct(media_url, outdir, name, referer)
    except NotVideo as e:
        warn(f"skipping: {e}")
        return None


def probe_size(url, referer):
    # filesize (byte) dari header Content-Length; 0 jika tidak diketahui/bukan video.
    session = requests.Session()
    session.verify = VERIFY_SSL
    session.max_redirects = MAX_REDIRECTS
    try:
        with session.get(url, headers=make_headers(referer), stream=True, timeout=10,
                         verify=VERIFY_SSL) as r:
            ctype = r.headers.get("Content-Type", "").lower()
            if r.status_code >= 400 or any(x in ctype for x in ("text/", "html", "json")):
                return 0
            return int(r.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def rank_candidates(candidates, args):
    # HLS dulu, jika tidak ada, maka mp4 diurutkan dari yang terbesar.
    hls = [c for c in candidates if urlparse(c[0]).path.lower().endswith(".m3u8")]
    mp4 = [c for c in candidates if c not in hls]
    if len(mp4) > 1:
        mp4.sort(key=lambda c: probe_size(c[0], args.referer or c[1]), reverse=True)
    return hls + mp4


def try_candidates(candidates, title, args, name):
    final_name = name or (safe_name(title) if title else None)
    for media_url, ref in rank_candidates(candidates, args):
        info(f"Trying: {media_url[:110]}")
        path = download_media(media_url, args.referer or ref, args.output,
                              final_name, args.quality)
        if path:
            return path
    return None


# flow per-URL
def process_url(url, args, name):
    os.makedirs(args.output, exist_ok=True)

    if is_media_url(url):
        info("direct video link detected!")
        return download_media(url, args.referer, args.output, name, args.quality)

    title = None
    if not args.browser:
        info("trying yt-dlp...")
        path = ytdlp_download(url, args.output, name, args.quality, args.referer)
        if path:
            return path

        info("scanning HTML and iframes...")
        title, candidates = find_via_html(url)
        if candidates:
            path = try_candidates(candidates, title, args, name)
            if path:
                return path
        else:
            warn("no video links found, unable to download this page.")

        if args.no_browser:
            return None

    # 3) Playwright
    info("using Headless browser ...)
    title2, candidates = find_via_browser(url, args.clicks, args.wait, args.show)
    if candidates:
        return try_candidates(candidates, title2 or title, args, name)
    warn("no video links were detected in the browser. "
         "Try increasing --clicks or --wait, or use --show to watch what's happening.")
    return None


def load_urls(args):
    urls = list(args.urls)
    if args.file:
        try:
            with open(args.file, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        urls.append(line)
        except OSError as e:
            sys.exit(f"[!] Unable to read file '{args.file}': {e}")
    return urls


def main():
    parser = argparse.ArgumentParser(
        description="Ad- and redirect-resistant video downloader (yt-dlp + fallback).")
    parser.add_argument("urls", nargs="*", help="Episode page URLs or direct video links")
    parser.add_argument("-r", "--read", "-f", "--file", dest="file",
                        help="Text file containing a list of URLs (one per line)")
    parser.add_argument("-o", "--output", default="downloads", help="Output folder (default: downloads)")
    parser.add_argument("-q", "--quality", type=int, help="Maximum video height, e.g. 720")
    parser.add_argument("-n", "--name", help="Output filename (without extension)")
    parser.add_argument("--referer", help="Manually specify a Referer if the site blocks downloads")
    parser.add_argument("--no-browser", action="store_true", help="Skip the Playwright fallback")
    parser.add_argument("--browser", action="store_true",
                        help="Use browser mode immediately (skip yt-dlp and HTML scanning)")
    parser.add_argument("--clicks", type=int, default=DEFAULT_CLICKS,
                        help=f"Maximum number of player clicks in browser mode (default: {DEFAULT_CLICKS})")
    parser.add_argument("--wait", type=int, default=BROWSER_WAIT,
                        help=f"Maximum wait time in browser mode, in seconds (default: {BROWSER_WAIT})")
    parser.add_argument("--insecure", action="store_true",
                        help="Skip SSL certificate verification (only use with sites you trust)")
    parser.add_argument("--show", action="store_true",
                        help="Show the browser window (useful for debugging)")
    args = parser.parse_args()

    global VERIFY_SSL
    if args.insecure:
        VERIFY_SSL = False
        warn("you're in Insecure mode, SSL certificates will NOT be verified.")
        try:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        except Exception:
            pass

    urls = load_urls(args)
    if not urls:
        parser.print_help()
        return 1

    success, failed = 0, []
    for i, url in enumerate(urls, 1):
        print(f"\n=== [{i}/{len(urls)}] {url}")
        name = args.name
        if name and len(urls) > 1:
            name = f"{name}_{i}"

        try:
            path = process_url(url, args, name)
        except KeyboardInterrupt:
            warn("download cancelled by user.")
            return 130
        except Exception as e:
            warn(f"unexpected error: {e}")
            path = None

        if path:
            ok(f"done: {path}")
            success += 1
        else:
            warn("failed to download this URL.")
            failed.append(url)

    print(f"\n[>] {success} successful, {len(failed)} failed.")
    for u in failed:
        print(f"  - {u}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
