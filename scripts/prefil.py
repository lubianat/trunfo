#!/usr/bin/env python3
"""
prefill.py — build data/cards.yaml from a Wikidata SPARQL query.

Reads data/deck.config.yaml (deck meta + stat->property mappings + an ?item
filter), runs one SPARQL query against the Wikidata Query Service with every
stat as OPTIONAL, and writes data/cards.yaml. Then run hydrate.py as usual.

    pip install pyyaml requests
    python scripts/prefill.py
    python scripts/hydrate.py

No API key needed; WDQS just wants a descriptive User-Agent.
"""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

try:
    import requests
    import yaml
except ImportError:
    sys.exit("Missing deps. Run:  pip install pyyaml requests")

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "data" / "deck.config.yaml"
OUT = ROOT / "data" / "cards.yaml"

WDQS = "https://query.wikidata.org/sparql"
# WDQS rejects generic User-Agents (403). Edit to your repo URL or email.
UA = "TopTrumpsTemplate/1.0 (https://github.com/yourname/toptrumps)"
WIKIPEDIA = "https://en.wikipedia.org/"  # which Wikipedia sitelink to pull


def fail(msg: str) -> None:
    sys.exit(f"\n  ERROR: {msg}\n")


def load_config() -> dict:
    if not CONFIG.exists():
        fail(f"{CONFIG} not found.")
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    for k in ("deck", "fields", "filter"):
        if k not in cfg:
            fail(f"deck.config.yaml missing top-level key: {k}")
    for f in cfg["fields"]:
        if "wikidata" not in f:
            fail(f"field '{f.get('key','?')}' has no 'wikidata' property mapping.")
    return cfg


def build_query(cfg: dict) -> str:
    """One row per item; SAMPLE collapses multi-valued properties."""
    selects, optionals = [], []
    for f in cfg["fields"]:
        v = f["key"]
        selects.append(f"(SAMPLE(?{v}_) AS ?{v})")
        optionals.append(f"  OPTIONAL {{ ?item wdt:{f['wikidata']} ?{v}_ . }}")
    return f"""
SELECT ?item ?itemLabel
       (SAMPLE(?image_) AS ?image)
       (SAMPLE(?article_) AS ?article)
       {' '.join(selects)}
WHERE {{
  {cfg['filter'].strip()}
  OPTIONAL {{ ?item wdt:P18 ?image_ . }}
  OPTIONAL {{ ?article_ schema:about ?item ;
                        schema:isPartOf <{WIKIPEDIA}> . }}
{chr(10).join(optionals)}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}
GROUP BY ?item ?itemLabel
""".strip()


def run_query(query: str) -> list[dict]:

    print(query)  # for debugging; comment out if you like
    r = requests.get(
        WDQS,
        params={"query": query, "format": "json"},
        headers={"User-Agent": UA, "Accept": "application/sparql-results+json"},
        timeout=60,
    )
    if r.status_code == 403:
        fail(
            "WDQS returned 403 (Forbidden). Edit the UA constant in this script\n"
            "  to your own repo URL or email, then re-run."
        )
    r.raise_for_status()
    return r.json()["results"]["bindings"]


def val(row: dict, key: str):
    cell = row.get(key)
    return cell["value"] if cell else None


def slug(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "_", ascii_text.lower()).strip("_")
    return s or "card"


def to_number(raw: str, fmt: str):
    """Coerce a SPARQL literal into the number the game expects."""
    if fmt == "year":
        m = re.match(r"(-?\d{1,4})", raw)  # ISO date -> leading year
        return int(m.group(1)) if m else None
    try:
        n = float(raw)
        return int(n) if fmt == "int" else round(n, 1)
    except ValueError:
        return None


def main() -> None:
    cfg = load_config()
    limit = cfg["deck"].get("count", 16)
    print(f"Querying Wikidata for '{cfg['deck']['title']}'...")

    rows = run_query(build_query(cfg))
    print(f"  {len(rows)} items returned.")

    cards, seen = [], set()
    for row in rows:
        name = val(row, "itemLabel")
        image = val(row, "image")
        if not name or not image:
            continue  # need a name and a P18 image
        cid = slug(name)
        if cid in seen:
            continue
        seen.add(cid)

        stats = {}
        for f in cfg["fields"]:
            raw = val(row, f["key"])
            stats[f["key"]] = to_number(raw, f["format"]) if raw is not None else 0

        cards.append(
            {
                "id": cid,
                "name": name,
                "wikipedia": val(row, "article") or "",
                "image": image,  # bare Commons filename for hydrate
                "stats": stats,
            }
        )
        if len(cards) >= limit:
            break

    if not cards:
        fail("No items had both a label and an image (P18). Check the filter.")
    if len(cards) < limit:
        print(
            f"  ! only {len(cards)} usable cards (< count {limit}); "
            f"lower deck.count or widen the filter before hydrating."
        )

    # fields written to cards.yaml drop the wikidata mapping (game doesn't need it)
    game_fields = [
        {k: f[k] for k in ("key", "label", "unit", "format") if k in f}
        for f in cfg["fields"]
    ]
    for f in game_fields:  # game has no 'year' formatter
        if f.get("format") == "year":
            f["format"] = "int"

    out = {
        "deck": {
            "title": cfg["deck"]["title"],
            "subtitle": cfg["deck"].get("subtitle", ""),
            "count": len(cards),
        },
        "fields": game_fields,
        "cards": cards,
    }
    OUT.write_text(
        "# Generated by prefill.py from deck.config.yaml — edit there, not here.\n"
        + yaml.safe_dump(out, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    print(
        f"Wrote {OUT.relative_to(ROOT)} ({len(cards)} cards). "
        f"Now run:  python scripts/hydrate.py"
    )


if __name__ == "__main__":
    main()
