#!/usr/bin/env python3
"""Sanity-check a deployed copy of framecontrol.fun (docs/releasing.md, "Website").

Usage: scripts/check-site.py BASE_URL [--local site/public] [--skip-downloads]

Fetches the key pages from BASE_URL (a preview deployment or production) and
fails unless every one:
  - answers 200 without leaving BASE_URL's host;
  - matches the checkout in --local: same <title>, visible text, element ids
    and links, external ones included (so a stale deployment fails, not just a
    broken one);
  - has working internal links: each same-site href, src, poster or meta URL
    (og:image) answers 200, and each #fragment exists on its target page.
The home page must also link the Discord invite and every desktop download,
and each download link must resolve on GitHub. GET /api/feedback must answer
the Pages Function's 405, which proves Functions deployed without sending a
report. Production's Cloudflare email obfuscation is decoded back to the
addresses before comparing; the scripts Cloudflare injects are ignored.
"""
import argparse
import html.parser
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAGES = [
    "/",
    "/guides/",
    "/guides/obs-headset-source/",
    "/guides/tailscale/",
    "/guides/vr-apks/",
    "/guides/webxr-chromium/",
    "/feedback/",
    "/privacy/",
]
DISCORD_PREFIX = "https://discord.gg/"
DOWNLOADS = [
    "Frame-Control-mac-arm64.dmg",
    "Frame-Control-mac-x64.dmg",
    "Frame-Control-Setup-x64.exe",
    "Frame-Control-win-x64.zip",
    "Frame-Control-linux-x86_64.AppImage",
    "Frame-Control-linux-arm64.AppImage",
    "Frame-Control-linux-amd64.deb",
    "Frame-Control-linux-arm64.deb",
]
DOWNLOAD_BASE = "https://github.com/saphid/frame-control/releases/latest/download/"
UA = "frame-control-site-check/1"
# Tags that separate words as a browser renders them; inline tags don't.
BREAKS = {
    "address", "article", "aside", "blockquote", "br", "dd", "details", "div",
    "dl", "dt", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "summary", "table", "td", "th", "tr", "ul",
}
CF_EMAIL_LINK = "/cdn-cgi/l/email-protection#"
# Scripts Cloudflare injects in production: the email decoder and the
# Web Analytics beacon.
CF_INJECTED = ("/cdn-cgi/scripts/", "https://static.cloudflareinsights.com/")


def cf_decode(hexstr):
    """Decode Cloudflare email obfuscation: first byte is the XOR key."""
    b = bytes.fromhex(hexstr)
    return bytes(c ^ b[0] for c in b[1:]).decode("utf-8", "replace")


class Page(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.links, self.title, self._in_title = set(), set(), "", False
        self.text, self._skip, self._cf_email = [], 0, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for key in ("id", "name") if tag == "a" else ("id",):
            if a.get(key):
                self.ids.add(a[key])
        urls = [a.get(k) for k in ("href", "src", "poster")]
        if tag == "meta" and re.match(r"(https?:)?/", a.get("content") or ""):
            urls.append(a["content"])
        for url in filter(None, urls):
            if url.startswith(CF_EMAIL_LINK):
                url = "mailto:" + cf_decode(url[len(CF_EMAIL_LINK):])
            elif url == CF_EMAIL_LINK.rstrip("#"):
                continue  # wraps an obfuscated address shown as text (data-cfemail)
            if not url.startswith(CF_INJECTED):
                self.links.add(url)
        self._in_title = tag == "title"
        if tag in BREAKS:
            self.text.append(" ")
        if tag in ("script", "style"):
            self._skip += 1
        if a.get("data-cfemail"):  # an obfuscated address shown as text
            self.text.append(cf_decode(a["data-cfemail"]))
            self._cf_email.append(tag)
            self._skip += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in BREAKS:
            self.text.append(" ")
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        if self._cf_email and self._cf_email[-1] == tag:
            self._cf_email.pop()
            self._skip -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.text.append(data)


def parse(text):
    p = Page()
    p.feed(text)
    p.title = " ".join(p.title.split())
    p.text = " ".join("".join(p.text).split())
    return p


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_plain = urllib.request.build_opener(NoRedirect)
_follow = urllib.request.build_opener()


def fetch(url, method="GET", follow=False):
    """Return (status, body text, final url); never raises on HTTP errors."""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
    try:
        with (_follow if follow else _plain).open(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace") if method == "GET" else ""
            return r.status, body, r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), url
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return 0, str(e), url


def site_path(base, link, page_path):
    """Map a link to (path, fragment) on BASE_URL, or None if it leaves the site."""
    if link.startswith(("mailto:", "tel:", "javascript:", "data:")):
        return None
    absolute = urllib.parse.urljoin(base + page_path, link)
    u = urllib.parse.urlsplit(absolute)
    b = urllib.parse.urlsplit(base)
    if u.netloc not in (b.netloc, "framecontrol.fun"):
        return None
    path = u.path or "/"
    if path.startswith("/cdn-cgi/"):
        return None
    return (path + ("?" + u.query if u.query else ""), u.fragment)


def local_file(root, path):
    p = root / path.lstrip("/")
    return p / "index.html" if path.endswith("/") else p


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("base_url")
    ap.add_argument("--local", type=Path, help="site/public to compare against")
    ap.add_argument("--skip-downloads", action="store_true", help="don't resolve GitHub download links")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    failures, checked = [], 0

    def fail(msg):
        failures.append(msg)
        print(f"FAIL {msg}")

    pages, cache = {}, {}

    def get(path):
        if path not in cache:
            cache[path] = fetch(base + path)
        return cache[path]

    for path in PAGES:
        status, body, _ = get(path)
        if status != 200:
            fail(f"{path}: HTTP {status}")
            continue
        pages[path] = parse(body)
        print(f"ok   {path} 200 \"{pages[path].title}\"")

    if args.local:
        for path, deployed in pages.items():
            src = local_file(args.local, path)
            if not src.is_file():
                fail(f"{path}: no local file {src}")
                continue
            local = parse(src.read_text())
            if local.title != deployed.title:
                fail(f"{path}: title {deployed.title!r}, checkout has {local.title!r}")
            if local.text != deployed.text:
                at = next((i for i, (a, b) in enumerate(zip(local.text, deployed.text)) if a != b), min(len(local.text), len(deployed.text)))
                fail(f"{path}: visible text differs from checkout near {deployed.text[max(0, at - 40):at + 40]!r}")
            if local.ids != deployed.ids:
                fail(f"{path}: ids differ from checkout: missing {sorted(local.ids - deployed.ids)}, extra {sorted(deployed.ids - local.ids)}")
            if local.links != deployed.links:
                fail(f"{path}: links differ from checkout: missing {sorted(local.links - deployed.links)}, extra {sorted(deployed.links - local.links)}")
        if not any(f.startswith(tuple(pages)) for f in failures):
            print(f"ok   {len(pages)} pages match the checkout in {args.local} (title, text, ids, links)")

    targets = {}
    for path, page in pages.items():
        for link in page.links:
            t = site_path(base, link, path)
            if t:
                targets.setdefault(t, set()).add(path)
    for (target, fragment), sources in sorted(targets.items()):
        status, body, _ = get(target)
        checked += 1
        where = f"{target} (linked from {', '.join(sorted(sources))})"
        if status != 200:
            fail(f"broken link {where}: HTTP {status}")
            continue
        if fragment and fragment not in parse(body).ids:
            fail(f"broken anchor {target}#{fragment} (linked from {', '.join(sorted(sources))})")
    print(f"ok   {checked} internal link targets checked")

    home = pages.get("/")
    if home:
        discord = sorted(l for l in home.links if l.startswith(DISCORD_PREFIX))
        if discord:
            print(f"ok   Discord link {discord[0]}")
        else:
            fail("home: no Discord invite link")
        for name in DOWNLOADS:
            url = DOWNLOAD_BASE + name
            if url not in home.links:
                fail(f"home: no download link for {name}")
            elif not args.skip_downloads:
                status, _, _ = fetch(url, method="HEAD", follow=True)
                if status != 200:
                    fail(f"download {name}: HTTP {status}")
        if not any("download" in f for f in failures):
            print(f"ok   {len(DOWNLOADS)} download links present" + ("" if args.skip_downloads else " and resolving"))

    status, body, _ = fetch(base + "/api/feedback")
    try:
        function_ok = status == 405 and "error" in json.loads(body or "{}")
    except ValueError:
        function_ok = False
    if function_ok:
        print("ok   /api/feedback GET 405 (Pages Function deployed)")
    else:
        fail(f"/api/feedback GET: HTTP {status}, expected the function's JSON 405")

    print(f"{'FAILED' if failures else 'PASSED'}: {base} ({len(failures)} failure(s))")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
