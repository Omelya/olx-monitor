#!/usr/bin/env python3
"""Probe the internal OLX.ua JSON API.

Research helper used to produce docs/olx-api/README.md. Deliberately polite:
every request is rate limited and cached on disk, so re-running the script
replays from cache instead of hitting olx.ua again.

Usage:
    python3 docs/olx-api/probe.py                 # run every probe group
    python3 docs/olx-api/probe.py offers single   # run selected groups
    python3 docs/olx-api/probe.py --list          # show group names
    python3 docs/olx-api/probe.py --no-cache ...  # force live requests

Dependencies: none (stdlib urllib). httpx/requests are used automatically if
installed, but are not required.

IMPORTANT (see README "Ліміти й захист"): CloudFront in front of olx.ua rejects
curl's HTTP/2 fingerprint with 403. Plain HTTP/1.1 clients — including Python's
stdlib, requests and httpx — are served normally. Do not "fix" this by adding
HTTP/2 support.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://www.olx.ua"
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
SAMPLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "samples")

# Seconds between two live requests. Conservative on purpose: this is somebody
# else's production service and we only need a few dozen requests in total.
RATE_LIMIT_SECONDS = 3.0

# The minimum header set that was observed to work. Only User-Agent actually
# matters (see README); the rest just make us look like the site's own frontend.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip",
    "Referer": "https://www.olx.ua/uk/",
}

_last_request_at = 0.0


# --------------------------------------------------------------------------- #
# transport
# --------------------------------------------------------------------------- #
def fetch(path: str, params: dict | None = None, *, use_cache: bool = True) -> dict:
    """GET a URL and return {status, headers, body, url}. Cached + rate limited."""
    url = BASE + path if path.startswith("/") else path
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)

    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    cache_file = os.path.join(CACHE_DIR, key + ".json")
    if use_cache and os.path.exists(cache_file):
        with open(cache_file, encoding="utf-8") as fh:
            return json.load(fh)

    global _last_request_at
    wait = RATE_LIMIT_SECONDS - (time.time() - _last_request_at)
    if wait > 0:
        time.sleep(wait)

    req = urllib.request.Request(url, headers=HEADERS)
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw, status, headers = resp.read(), resp.status, dict(resp.headers)
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a useful body
        raw, status, headers = exc.read(), exc.code, dict(exc.headers)
    finally:
        _last_request_at = time.time()

    if headers.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)

    result = {
        "url": url,
        "status": status,
        "elapsed": round(time.time() - started, 3),
        "headers": headers,
        "body": raw.decode("utf-8", "replace"),
    }
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(cache_file, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False)
    return result


def as_json(result: dict):
    """Parse a fetch() body as JSON, or return None if it is not JSON."""
    try:
        return json.loads(result["body"])
    except (json.JSONDecodeError, TypeError):
        return None


def report(label: str, result: dict, *, note: str = "") -> dict | None:
    """Print a one-line verdict for a probe and return the parsed JSON."""
    data = as_json(result)
    kind = "json" if data is not None else result["headers"].get("Content-Type", "?")[:30]
    count = ""
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        count = f" n={len(data['data'])}"
        total = (data.get("metadata") or {}).get("total_elements")
        if total is not None:
            count += f" total={total}"
    print(f"  [{result['status']}] {label:<44} {kind}{count} {note}")
    return data


def save_sample(name: str, payload, *, trim_data: int | None = 2) -> None:
    """Write a trimmed sample under samples/ so the repo stays small."""
    os.makedirs(SAMPLES_DIR, exist_ok=True)
    if trim_data and isinstance(payload, dict) and isinstance(payload.get("data"), list):
        payload = dict(payload, data=payload["data"][:trim_data])
    # metadata.adverts is several KB of ad-serving/targeting config that says
    # nothing about the offer schema — drop it so the samples stay readable.
    md = payload.get("metadata") if isinstance(payload, dict) else None
    if isinstance(md, dict) and "adverts" in md:
        payload = dict(payload, metadata={**md, "adverts": "<stripped by probe.py>"})
    with open(os.path.join(SAMPLES_DIR, name), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(f"       -> samples/{name}")


# --------------------------------------------------------------------------- #
# probe groups
# --------------------------------------------------------------------------- #
def probe_offers(cache: bool) -> None:
    """The main search endpoint and its query parameters."""
    print("\n== /api/v1/offers/ — search ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    report("baseline limit=2", f("/api/v1/offers/", {"limit": 2}))
    report("query=iphone", f("/api/v1/offers/", {"query": "iphone", "limit": 2}))
    report("category_id=85 (smartphones)", f("/api/v1/offers/", {"category_id": 85, "limit": 2}))
    report("region_id=25 (Kyiv oblast)", f("/api/v1/offers/", {"region_id": 25, "limit": 2}))
    report("city_id=268 (Kyiv city)", f("/api/v1/offers/", {"city_id": 268, "limit": 2}))
    report("district_id=17 (Solomianskyi)", f("/api/v1/offers/", {"city_id": 268, "district_id": 17, "limit": 2}))
    report("price 1000..5000 UAH", f("/api/v1/offers/", {
        "category_id": 85, "filter_float_price:from": 1000,
        "filter_float_price:to": 5000, "limit": 2}))
    report("state=new", f("/api/v1/offers/", {
        "category_id": 85, "filter_enum_state[0]": "new", "limit": 2}))
    report("sort_by=created_at:desc", f("/api/v1/offers/", {
        "category_id": 85, "sort_by": "created_at:desc", "limit": 3}))
    report("owner_type=private", f("/api/v1/offers/", {
        "category_id": 85, "owner_type": "private", "limit": 2}))
    report("offset=40 (pagination)", f("/api/v1/offers/", {"query": "iphone", "offset": 40, "limit": 2}))

    combined = report("combined realistic filter", f("/api/v1/offers/", {
        "category_id": 85, "region_id": 25, "city_id": 268,
        "filter_float_price:from": 2000, "filter_float_price:to": 12000,
        "filter_enum_state[0]": "used", "owner_type": "private",
        "sort_by": "created_at:desc", "currency": "UAH", "limit": 3}))
    if combined:
        save_sample("offers-search-combined-filters.json", combined)


def probe_single(cache: bool) -> None:
    """Single-offer lookup and what a dead offer looks like."""
    print("\n== /api/v1/offers/{id} — single offer + liveness ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    listing = as_json(f("/api/v1/offers/", {"category_id": 85, "limit": 3}))
    if not listing or not listing.get("data"):
        print("  !! could not obtain an offer id, skipping")
        return
    offer_id = listing["data"][0]["id"]

    single = report(f"GET offers/{offer_id}", f(f"/api/v1/offers/{offer_id}/"))
    if single:
        save_sample("offer-single-active.json", single, trim_data=None)

    # Liveness has THREE distinct outcomes, not two. 893603829 was posted on
    # 2025-07-14 and is still up; ids adjacent to it were created in the same
    # second and have since been taken down, which is how a removed ad is
    # reproducible without knowing one in advance.
    liveness = {}
    for label, oid in (("never existed (id=1)", 1),
                       ("out of range", 999999999999),
                       ("removed / expired", 893603830),
                       ("still live", 893603829)):
        res = f(f"/api/v1/offers/{oid}/")
        body = res["body"][:120].replace("\n", " ")
        report(f"GET offers/{oid} — {label}", res, note=body)
        liveness[label] = {"id": oid, "http_status": res["status"],
                           "body": as_json(res) if res["status"] != 200 else "<full offer omitted>"}
    save_sample("offer-liveness-states.json",
                {"_note": "How the API answers for live vs removed vs non-existent ads. "
                          "410 + [] means the ad existed and is gone; 404 means the id "
                          "never resolved at all.",
                 "outcomes": liveness},
                trim_data=None)


def probe_dictionaries(cache: bool) -> None:
    """Hunt for category / region reference data."""
    print("\n== reference data (categories, regions, cities) ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    # Confirmed working (regions -> cities -> districts is a 3-level drill-down),
    # plus the guesses that turned out NOT to exist — kept so the negative
    # result stays reproducible instead of being re-guessed later.
    candidates = [
        ("/api/v1/geo-encoder/regions/", None),                 # 200, all 25 oblasts
        ("/api/v1/geo-encoder/regions/25/", None),              # 200, single region
        ("/api/v1/geo-encoder/regions/25/cities/", None),       # 200, cities of Kyiv oblast
        ("/api/v1/geo-encoder/cities/268/districts/", None),    # Kyiv city districts
        ("/api/v1/offers/metadata/categories/", None),          # 404 — does not exist
        ("/api/v1/offers/metadata/search/85/", None),           # 404 — does not exist
        ("/api/v2/offers/metadata/categories/", None),          # 404 — no API v2
        ("/api/v1/geo-encoder/cities/", {"region_id": 17}),     # 404 — must nest under region
        ("/api/v1/friendly-links/query-params/list/", {"category_id": 85}),  # 404
    ]
    geo = {}
    for path, params in candidates:
        res = f(path, params)
        data = report(path, res, note="" if res["status"] == 200 else res["body"][:70])
        if res["status"] == 200 and data is not None:
            body = data.get("data", data)
            geo[path] = body[:5] if isinstance(body, list) else body
    if geo:
        save_sample("dict-geo.json",
                    {"_note": "geo-encoder drill-down: regions -> cities -> districts. "
                              "Lists trimmed to 5 entries each; cities/ defaults to 30 per "
                              "page and accepts limit/offset.",
                     "endpoints": geo},
                    trim_data=None)

    # The search endpoint can also return the facet/filter definitions inline.
    filt = f("/api/v1/offers/", {"category_id": 85, "limit": 1,
                                 "return_filters": "true", "suggest_filters": "true"})
    data = report("offers?return_filters=true", filt)
    if data:
        save_sample("offers-return-filters.json", data, trim_data=1)


def probe_freshness(cache: bool) -> None:
    """Can we ask the API for *new* offers only?"""
    print("\n== freshness / new-offer detection ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    base = {"category_id": 85, "limit": 25}
    newest = report("sort_by=created_at:desc", f("/api/v1/offers/", dict(base, sort_by="created_at:desc")))
    if not newest:
        return
    save_sample("offers-sorted-created-desc.json", newest, trim_data=3)

    # THE key question: does `created_at:desc` really order by creation date?
    # metadata.promoted holds *positional indices* of the paid slots in data[],
    # so drop those before judging the organic ordering.
    def monotonic_desc(values) -> bool:
        vals = [v for v in values if v]
        return all(vals[i] >= vals[i + 1] for i in range(len(vals) - 1))

    organic = [o for o in newest["data"] if not (o.get("promotion") or {}).get("top_ad")]
    print(f"       data={len(newest['data'])} "
          f"promoted_slots={newest['metadata'].get('promoted')} organic={len(organic)}")
    print(f"       organic monotonic desc by created_time      : "
          f"{monotonic_desc(o.get('created_time') for o in organic)}")
    print(f"       organic monotonic desc by last_refresh_time : "
          f"{monotonic_desc(o.get('last_refresh_time') for o in organic)}")
    stale = sum(1 for o in organic if (o.get("created_time") or "") < "2026-08-12")
    print(f"       organic items created >1 day ago            : {stale}/{len(organic)}")

    # Does a server-side "created after X" filter exist? If one worked, the
    # oldest created_time in the page would respect the bound.
    for pname in ("created_min", "filter_date_created:from", "created_time:from",
                  "filter_refresh_time:from"):
        res = f("/api/v1/offers/", dict(base, limit=5, **{pname: "2026-08-12T00:00:00+03:00"}))
        data = as_json(res)
        note = ""
        if isinstance(data, dict) and data.get("data"):
            note = "oldest_created=" + min(o.get("created_time", "") for o in data["data"])
        report(f"param {pname}", res, note=note)


def probe_protection(cache: bool) -> None:
    """Headers, auth and gatekeeping behaviour."""
    print("\n== protection / headers ==")
    res = fetch("/api/v1/offers/", {"limit": 1}, use_cache=cache)
    interesting = ("Server", "X-Cache", "Cache-Control", "Content-Type",
                   "X-Ratelimit-Limit", "X-Ratelimit-Remaining", "Retry-After",
                   "Set-Cookie", "Access-Control-Allow-Origin", "Via")
    for k in interesting:
        if k in res["headers"]:
            print(f"  {k}: {res['headers'][k][:120]}")

    # Same request without any User-Agent at all.
    global HEADERS
    saved = HEADERS
    try:
        HEADERS = {"Accept": "application/json"}
        bare = fetch("/api/v1/offers/", {"limit": 1, "_ua": "none"}, use_cache=cache)
        report("no User-Agent header", bare, note=bare["body"][:70].replace("\n", " "))
    finally:
        HEADERS = saved


def probe_html_fallback(cache: bool) -> None:
    """Fallback path: JSON embedded in the search page HTML."""
    print("\n== HTML fallback (window.__PRERENDERED_STATE__) ==")
    res = fetch("/uk/list/q-iphone/", use_cache=cache)
    body = res["body"]
    print(f"  [{res['status']}] search page HTML, {len(body)} bytes")
    for marker in ("__PRERENDERED_STATE__", "__NEXT_DATA__", "__INIT_CONFIG__"):
        print(f"  {marker}: {'present' if marker in body else 'ABSENT'}")

    if "__PRERENDERED_STATE__" not in body:
        return
    tail = body[body.index("=", body.index("__PRERENDERED_STATE__")) + 1:].lstrip()
    payload, _ = json.JSONDecoder().raw_decode(tail)
    state = json.loads(payload) if isinstance(payload, str) else payload

    ads = state.get("listing", {}).get("listing", {}).get("ads", [])
    cats = (state.get("categories") or {}).get("list") or {}
    print(f"  parsed: {len(ads)} ads, {len(cats)} categories embedded")
    if ads:
        save_sample("html-prerendered-listing.json",
                    {"_source": res["url"],
                     "_note": "window.__PRERENDERED_STATE__.listing.listing, trimmed to 2 ads",
                     "listing": {**state["listing"]["listing"], "ads": ads[:2]}},
                    trim_data=None)
    if cats:
        top = {k: v for k, v in cats.items() if v.get("parentId") == 0}
        save_sample("html-prerendered-categories.json",
                    {"_source": res["url"],
                     "_note": f"window.__PRERENDERED_STATE__.categories.list — {len(cats)} entries total, "
                              f"trimmed here to the {len(top)} top-level ones",
                     "list": top},
                    trim_data=None)


GROUPS = {
    "offers": probe_offers,
    "single": probe_single,
    "dictionaries": probe_dictionaries,
    "freshness": probe_freshness,
    "protection": probe_protection,
    "html": probe_html_fallback,
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("groups", nargs="*", help="probe groups to run (default: all)")
    ap.add_argument("--list", action="store_true", help="list group names and exit")
    ap.add_argument("--no-cache", action="store_true", help="bypass the on-disk cache")
    args = ap.parse_args()

    if args.list:
        print("groups:", ", ".join(GROUPS))
        return 0

    selected = args.groups or list(GROUPS)
    unknown = [g for g in selected if g not in GROUPS]
    if unknown:
        print(f"unknown group(s): {', '.join(unknown)}", file=sys.stderr)
        print(f"available: {', '.join(GROUPS)}", file=sys.stderr)
        return 2

    for name in selected:
        GROUPS[name](not args.no_cache)
    print("\ndone.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
