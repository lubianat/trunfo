#!/usr/bin/env python3
"""
hydrate.py — Top Trumps / Super Trunfo deck builder.

Reads data/cards.yaml, validates it, then for every card:
  * queries the Wikimedia Commons API for the named image file,
  * downloads a web-sized copy into media/,
  * extracts author + license + source URL (the attribution you must show),
and writes everything into a single deck.json that index.html loads.

Run from the project root:
    pip install pyyaml requests
    python scripts/hydrate.py

No API key needed. Commons asks only for a descriptive User-Agent.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote

try:
    import requests
    import yaml
except ImportError:
    sys.exit("Missing deps. Run:  pip install pyyaml requests")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "cards.yaml"
MEDIA = ROOT / "media"
OUT = ROOT / "deck.json"

API = "https://commons.wikimedia.org/w/api.php"
# Wikimedia REQUIRES a descriptive User-Agent or it returns 403 (policy enforced
# since Aug 2025). Format: "app/version (contact)". Put a real URL or email with
# NO spaces inside the parens. Edit this to your own repo/contact before running.
UA = "TopTrumpsTemplate/1.0 (https://github.com/yourname/toptrumps)"
# Sent on every request. The image host (upload.wikimedia.org) is stricter than
# the API and also wants a Referer + Accept, or it 403s even with a good UA.
HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Referer": "https://commons.wikimedia.org/",
}
THUMB_WIDTH = 800  # px width of the downloaded image
VALID_COUNTS = {16, 32, 48}
TAG_RE = re.compile(r"<[^>]+>")


def strip_html(s: str) -> str:
    """extmetadata values often contain HTML; reduce to plain text."""
    if not s:
        return ""
    return html.unescape(TAG_RE.sub("", s)).strip()


def fail(msg: str) -> None:
    sys.exit(f"\n  ERROR: {msg}\n")


def load_deck() -> dict:
    if not DATA.exists():
        fail(f"{DATA} not found.")
    with DATA.open(encoding="utf-8") as fh:
        spec = yaml.safe_load(fh)

    for top in ("deck", "fields", "cards"):
        if top not in spec:
            fail(f"cards.yaml missing top-level key: {top}")

    count = spec["deck"].get("count")
    if count not in VALID_COUNTS:
        fail(f"deck.count must be one of {sorted(VALID_COUNTS)} (got {count!r}).")
    if len(spec["cards"]) != count:
        fail(f"deck.count says {count} but found {len(spec['cards'])} cards.")

    field_keys = [f["key"] for f in spec["fields"]]
    ids = set()
    for c in spec["cards"]:
        for req in ("id", "name", "image", "stats"):
            if req not in c:
                fail(f"card {c.get('id', c.get('name', '?'))} missing '{req}'.")
        if c["id"] in ids:
            fail(f"duplicate card id: {c['id']}")
        ids.add(c["id"])
        for fk in field_keys:
            if fk not in c["stats"]:
                fail(f"card {c['id']} missing stat '{fk}'.")
            if not isinstance(c["stats"][fk], (int, float)):
                fail(f"card {c['id']} stat '{fk}' must be numeric.")

    return spec


def _imageinfo(title: str) -> dict:
    params = {
        "action": "query",
        "format": "json",
        "titles": title,
        "prop": "imageinfo",
        "iiprop": "url|extmetadata|mime",
        "iiurlwidth": THUMB_WIDTH,
        "iiextmetadatafilter": "Artist|LicenseShortName|LicenseUrl|"
        "Credit|AttributionRequired|Copyrighted",
    }
    r = requests.get(API, params=params, headers=HEADERS, timeout=30)
    r.raise_for_status()
    pages = r.json().get("query", {}).get("pages", {})
    page = next(iter(pages.values()), {})
    if "missing" in page or "imageinfo" not in page:
        return {}
    info = page["imageinfo"][0]
    info["_title"] = page.get("title", title)
    return info


def _search_file(query: str) -> str:
    """Find the best-matching File: title in the Commons File namespace."""
    params = {
        "action": "query",
        "format": "json",
        "list": "search",
        "srsearch": query,
        "srnamespace": 6,
        "srlimit": 1,
    }
    r = requests.get(API, params=params, headers=HEADERS, timeout=30)
    r.raise_for_status()
    hits = r.json().get("query", {}).get("search", [])
    return hits[0]["title"] if hits else ""


def to_filename(image: str) -> str:
    """Reduce any of these to a bare Commons filename:
    - https://commons.wikimedia.org/wiki/Special:FilePath/Foo%20Bar.jpg  (prefill/P18)
    - File:Foo Bar.jpg
    - Foo Bar.jpg
    """
    s = image.strip()
    if "Special:FilePath/" in s:
        s = s.split("Special:FilePath/", 1)[1]
        s = unquote(s.split("?", 1)[0])  # drop any ?width= query, decode %20 etc.
    if s.startswith("File:"):
        s = s[len("File:") :]
    return s


def query_commons(image: str) -> dict:
    """Look up an image by exact File: title; fall back to Commons search."""
    filename = to_filename(image)
    info = _imageinfo(f"File:{filename}")
    if info:
        return info
    # Fallback: the name in the YAML wasn't exact. Search for it.
    stem = re.sub(r"\.\w+$", "", filename)
    title = _search_file(stem)
    if title:
        print(f"(exact miss; using '{title[5:]}') ", end="", flush=True)
        return _imageinfo(title)
    return {}


def download(url: str, dest: Path) -> None:
    r = requests.get(url, headers=HEADERS, timeout=60, stream=True)
    if r.status_code == 403:
        fail(
            "Wikimedia returned 403 (Forbidden) for the image download.\n"
            "  This almost always means the User-Agent is rejected. Edit the UA\n"
            "  constant near the top of this script to your own repo URL or email\n"
            "  (no spaces inside the parentheses), then re-run."
        )
    r.raise_for_status()
    dest.write_bytes(r.content)


def ext_for(mime: str, fallback: str) -> str:
    return {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/svg+xml": ".svg",
    }.get(mime, fallback)


def main() -> None:
    spec = load_deck()
    MEDIA.mkdir(exist_ok=True)
    print(
        f"Hydrating '{spec['deck']['title']}' " f"({spec['deck']['count']} cards)...\n"
    )

    out_cards = []
    for i, card in enumerate(spec["cards"], 1):
        fn = to_filename(card["image"])
        print(f"[{i:>2}/{len(spec['cards'])}] {card['name']:<22} ", end="", flush=True)
        info = query_commons(card["image"])
        if not info:
            fail(
                f"\nCommons has no file named 'File:{fn}'. "
                f"Check the exact name on commons.wikimedia.org."
            )

        meta = info.get("extmetadata", {})
        author = strip_html(meta.get("Artist", {}).get("value", "")) or "Unknown"
        license_name = (
            strip_html(meta.get("LicenseShortName", {}).get("value", ""))
            or "See source"
        )
        license_url = strip_html(meta.get("LicenseUrl", {}).get("value", ""))

        thumb = info.get("thumburl") or info.get("url")
        local = (
            MEDIA
            / f"{card['id']}{ext_for(info.get('mime',''), Path(fn).suffix or '.jpg')}"
        )
        download(thumb, local)

        resolved = info.get("_title", f"File:{fn}")  # actual Commons title
        out_cards.append(
            {
                "id": card["id"],
                "name": card["name"],
                "subtitle": card.get("subtitle", ""),
                "wikipedia": card.get("wikipedia", ""),
                "stats": card["stats"],
                "image": f"media/{local.name}",
                "credit": {
                    "author": author,
                    "license": license_name,
                    "license_url": license_url,
                    "source": "https://commons.wikimedia.org/wiki/"
                    + quote(resolved.replace(" ", "_")),
                },
            }
        )
        print(f"OK  ({license_name})")
        time.sleep(0.3)  # be polite to the API

    deck = {
        "title": spec["deck"]["title"],
        "subtitle": spec["deck"].get("subtitle", ""),
        "count": spec["deck"]["count"],
        "fields": spec["fields"],
        "cards": out_cards,
    }
    OUT.write_text(json.dumps(deck, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nWrote {OUT.relative_to(ROOT)} and {len(out_cards)} images to media/.")
    print("Commit everything and push to GitHub Pages. Done.")


if __name__ == "__main__":
    main()
