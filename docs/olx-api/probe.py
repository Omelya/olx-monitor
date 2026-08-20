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
def fetch(path: str, params=None, *, use_cache: bool = True) -> dict:
    """GET a URL and return {status, headers, body, url}. Cached + rate limited.

    `params` is a dict, or a list of (key, value) pairs when the probe needs a
    *repeated* key (`x=a&x=b`) — a form a dict cannot express, and one the
    multivalue group has to compare against the indexed `x[0]=a&x[1]=b` form.
    """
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


def probe_multivalue(cache: bool) -> None:
    """Which search parameters accept SEVERAL values, and with what semantics.

    The whole group is judged by `metadata.visible_total_count` (vtc), never by
    the HTTP status: an unknown parameter is answered with 200 and silently
    dropped (README §3.2), so "200 OK" proves nothing. The rule used below:

    * vtc(a+b) == vtc(a) + vtc(b)  -> the array is an OR over disjoint values
    * vtc(a+b) == vtc(a)           -> only the first value survived
    * vtc(a+b) == vtc(b)           -> only the last value won (dict-style overwrite)
    * vtc(a+b) == vtc(base)        -> the parameter was dropped entirely
    * vtc(a+b) == 0                -> read as AND over mutually exclusive values

    Both spellings are probed for every parameter: the indexed array
    (`x[0]=..&x[1]=..`) and the repeated key (`x=..&x=..`).
    """
    print("\n== multi-value parameters ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    findings: dict[str, dict] = {}

    def vtc(label: str, params, *, bucket: str, keep: bool = False):
        """Run one probe, print `vtc=…`, and record it under `findings[bucket]`."""
        res = f("/api/v1/offers/", params)
        data = as_json(res)
        md = (data or {}).get("metadata") or {}
        count = md.get("visible_total_count")
        note = f"vtc={count}" if count is not None else res["body"][:70].replace("\n", " ")
        report(label, res, note=note)
        entry = findings.setdefault(bucket, {"probes": []})
        probe_record = {"label": label, "url": res["url"], "http_status": res["status"],
                        "visible_total_count": count}
        # A 400 here is a *result*, not a failure: the indexed form of a scalar
        # parameter is rejected with a precise message, which is exactly the
        # evidence this group is after.
        if res["status"] != 200:
            probe_record["error"] = (data or {}).get("error")
        if keep and data and data.get("data"):
            probe_record["sample_offers"] = _offer_digest(data["data"])
        entry["probes"].append(probe_record)
        return count, data

    # ---------------------------------------------------------------- 1. state
    # The known-good baseline from §3.1/§4.3.3, re-measured here so every other
    # number in this group is comparable against a total taken the same evening.
    print("\n  -- filter_enum_state (category 85) --")
    base85, _ = vtc("cat=85 baseline", {"category_id": 85, "limit": 1}, bucket="state")
    new85, _ = vtc("state[0]=new", {"category_id": 85, "limit": 1,
                                    "filter_enum_state[0]": "new"}, bucket="state")
    used85, _ = vtc("state[0]=used", {"category_id": 85, "limit": 1,
                                      "filter_enum_state[0]": "used"}, bucket="state")
    both85, _ = vtc("state[0]=new&state[1]=used", {"category_id": 85, "limit": 1,
                                                   "filter_enum_state[0]": "new",
                                                   "filter_enum_state[1]": "used"}, bucket="state")
    rep85, _ = vtc("state=new&state=used (repeated)",
                   [("category_id", 85), ("limit", 1),
                    ("filter_enum_state", "new"), ("filter_enum_state", "used")], bucket="state")
    # §3.1 claimed the index is mandatory; §4.3.3 says it is not. Re-confirm.
    noidx85, _ = vtc("state=used (no index)", {"category_id": 85, "limit": 1,
                                               "filter_enum_state": "used"}, bucket="state")
    _verdict("filter_enum_state", base85, {"new": new85, "used": used85},
             {"indexed": both85, "repeated": rep85}, findings["state"])
    findings["state"]["no_index_single"] = {
        "vtc": noidx85, "same_as_indexed": noidx85 == used85,
        "note": "§4.3.3: the index is a label, not a requirement — confirmed again"
                if noidx85 == used85 else "differs from the indexed form",
    }

    # --------------------------------------------- 2. categorical enum (Apple/Google)
    # 2065 = Apple, 2075 = Google. Semantics are read off params[] of the actual
    # offers, not just the totals: each offer carries mobile_phone_manufacturer.
    print("\n  -- filter_enum_mobile_phone_manufacturer (category 85) --")
    apple, _ = vtc("manufacturer[0]=2065 (Apple)",
                   {"category_id": 85, "limit": 1,
                    "filter_enum_mobile_phone_manufacturer[0]": 2065}, bucket="manufacturer")
    google, _ = vtc("manufacturer[0]=2075 (Google)",
                    {"category_id": 85, "limit": 1,
                     "filter_enum_mobile_phone_manufacturer[0]": 2075}, bucket="manufacturer")
    both_m, both_data = vtc("manufacturer[0]=2065&[1]=2075",
                            {"category_id": 85, "limit": 25,
                             "filter_enum_mobile_phone_manufacturer[0]": 2065,
                             "filter_enum_mobile_phone_manufacturer[1]": 2075},
                            bucket="manufacturer", keep=True)
    rep_m, rep_data = vtc("manufacturer=2065&=2075 (repeated)",
                          [("category_id", 85), ("limit", 25),
                           ("filter_enum_mobile_phone_manufacturer", 2065),
                           ("filter_enum_mobile_phone_manufacturer", 2075)],
                          bucket="manufacturer", keep=True)
    _verdict("filter_enum_mobile_phone_manufacturer", base85,
             {"apple": apple, "google": google},
             {"indexed": both_m, "repeated": rep_m}, findings["manufacturer"])
    # The decisive evidence for OR: BOTH brands present in one result page.
    for form, data in (("indexed", both_data), ("repeated", rep_data)):
        brands = _param_values(data, "mobile_phone_manufacturer")
        print(f"       {form:<9} brands in data[]: {brands}")
        findings["manufacturer"].setdefault("brands_in_data", {})[form] = brands

    # ------------------------------- 2b. OR *within* a filter, AND *across* filters
    # The question the search form actually needs answered: if the user picks two
    # brands AND "new", is that (Apple OR Google) AND new? The arithmetic settles
    # it — if OR-within/AND-across holds, the two single-brand+new totals must sum
    # to exactly the two-brand+new total.
    print("\n  -- OR within a filter vs AND across filters --")
    apple_new, _ = vtc("mfr[0]=2065 + state[0]=new",
                       {"category_id": 85, "limit": 1,
                        "filter_enum_mobile_phone_manufacturer[0]": 2065,
                        "filter_enum_state[0]": "new"}, bucket="or_within_and_across")
    google_new, _ = vtc("mfr[0]=2075 + state[0]=new",
                        {"category_id": 85, "limit": 1,
                         "filter_enum_mobile_phone_manufacturer[1]": 2075,
                         "filter_enum_state[0]": "new"}, bucket="or_within_and_across")
    both_new, _ = vtc("mfr[0]=2065&[1]=2075 + state[0]=new",
                      {"category_id": 85, "limit": 1,
                       "filter_enum_mobile_phone_manufacturer[0]": 2065,
                       "filter_enum_mobile_phone_manufacturer[1]": 2075,
                       "filter_enum_state[0]": "new"}, bucket="or_within_and_across")
    holds = (apple_new or 0) + (google_new or 0) == both_new
    print(f"       (Apple OR Google) AND new: {apple_new} + {google_new} = "
          f"{(apple_new or 0) + (google_new or 0)} vs {both_new} -> "
          f"{'OR within / AND across CONFIRMED' if holds else 'DOES NOT HOLD'}")
    findings["or_within_and_across"]["conclusion"] = {
        "apple_and_new": apple_new, "google_and_new": google_new,
        "both_brands_and_new": both_new, "sum_matches": holds,
        "meaning": "values of one filter are OR'ed; different filters are AND'ed"
                   if holds else "arithmetic does not confirm OR-within/AND-across",
    }

    # ------------------------------------------------------------ 3. owner_type
    print("\n  -- owner_type --")
    priv, _ = vtc("owner_type=private", {"category_id": 85, "limit": 1,
                                         "owner_type": "private"}, bucket="owner_type")
    biz, _ = vtc("owner_type=business", {"category_id": 85, "limit": 1,
                                         "owner_type": "business"}, bucket="owner_type")
    ot_idx, _ = vtc("owner_type[0]=private&[1]=business",
                    {"category_id": 85, "limit": 1,
                     "owner_type[0]": "private", "owner_type[1]": "business"}, bucket="owner_type")
    ot_rep, ot_rep_data = vtc("owner_type=private&=business (repeated)",
                              [("category_id", 85), ("limit", 25),
                               ("owner_type", "private"), ("owner_type", "business")],
                              bucket="owner_type", keep=True)
    _verdict("owner_type", base85, {"private": priv, "business": biz},
             {"indexed": ot_idx, "repeated": ot_rep}, findings["owner_type"])
    if ot_rep_data and ot_rep_data.get("data"):
        kinds = sorted({bool(o.get("business")) for o in ot_rep_data["data"]})
        print(f"       repeated  business flags in data[]: {kinds}")
        findings["owner_type"]["business_flags_repeated"] = kinds

    # -------------------------------------------------------------- 4. location
    # Kyiv 268 / Lviv 176 / Kharkiv 280; regions Kyiv 25 / Lviv 5; Kyiv districts
    # 1 (Holosiivskyi) and 3 (Darnytskyi). Judged by location.city.id in data[].
    print("\n  -- city_id / region_id / district_id --")
    kyiv, _ = vtc("city_id=268 (Kyiv)", {"category_id": 85, "limit": 1,
                                         "city_id": 268}, bucket="city_id")
    lviv, _ = vtc("city_id=176 (Lviv)", {"category_id": 85, "limit": 1,
                                         "city_id": 176}, bucket="city_id")
    city_idx, city_idx_data = vtc("city_id[0]=268&[1]=176", {"category_id": 85, "limit": 25,
                                                             "city_id[0]": 268,
                                                             "city_id[1]": 176},
                                  bucket="city_id", keep=True)
    city_rep, city_rep_data = vtc("city_id=268&city_id=176 (repeated)",
                                  [("category_id", 85), ("limit", 25),
                                   ("city_id", 268), ("city_id", 176)],
                                  bucket="city_id", keep=True)
    _verdict("city_id", base85, {"kyiv": kyiv, "lviv": lviv},
             {"indexed": city_idx, "repeated": city_rep}, findings["city_id"])
    for form, data in (("indexed", city_idx_data), ("repeated", city_rep_data)):
        cities = _city_ids(data)
        print(f"       {form:<9} city ids in data[]: {cities}")
        findings["city_id"].setdefault("city_ids_in_data", {})[form] = cities

    reg_kyiv, _ = vtc("region_id=25 (Kyivska)", {"category_id": 85, "limit": 1,
                                                 "region_id": 25}, bucket="region_id")
    reg_lviv, _ = vtc("region_id=5 (Lvivska)", {"category_id": 85, "limit": 1,
                                                "region_id": 5}, bucket="region_id")
    reg_idx, _ = vtc("region_id[0]=25&[1]=5", {"category_id": 85, "limit": 1,
                                               "region_id[0]": 25,
                                               "region_id[1]": 5}, bucket="region_id")
    reg_rep, _ = vtc("region_id=25&region_id=5 (repeated)",
                     [("category_id", 85), ("limit", 1),
                      ("region_id", 25), ("region_id", 5)], bucket="region_id")
    _verdict("region_id", base85, {"kyivska": reg_kyiv, "lvivska": reg_lviv},
             {"indexed": reg_idx, "repeated": reg_rep}, findings["region_id"])

    d1, _ = vtc("district_id=1 (Holosiivskyi)", {"category_id": 85, "limit": 1,
                                                 "city_id": 268, "district_id": 1},
                bucket="district_id")
    d3, _ = vtc("district_id=3 (Darnytskyi)", {"category_id": 85, "limit": 1,
                                               "city_id": 268, "district_id": 3},
                bucket="district_id")
    d_idx, _ = vtc("district_id[0]=1&[1]=3", {"category_id": 85, "limit": 1, "city_id": 268,
                                              "district_id[0]": 1, "district_id[1]": 3},
                   bucket="district_id")
    d_rep, _ = vtc("district_id=1&district_id=3 (repeated)",
                   [("category_id", 85), ("limit", 1), ("city_id", 268),
                    ("district_id", 1), ("district_id", 3)], bucket="district_id")
    _verdict("district_id", kyiv, {"holosiivskyi": d1, "darnytskyi": d3},
             {"indexed": d_idx, "repeated": d_rep}, findings["district_id"])

    # ----------------------------------------------------------- 5. category_id
    # 85 = smartphones, 108 = cars. Judged by category.id in data[].
    print("\n  -- category_id --")
    cat108, _ = vtc("category_id=108 (cars)", {"category_id": 108, "limit": 1},
                    bucket="category_id")
    cat_idx, cat_idx_data = vtc("category_id[0]=85&[1]=108", {"limit": 25,
                                                              "category_id[0]": 85,
                                                              "category_id[1]": 108},
                                bucket="category_id", keep=True)
    cat_rep, cat_rep_data = vtc("category_id=85&category_id=108 (repeated)",
                                [("limit", 25), ("category_id", 85), ("category_id", 108)],
                                bucket="category_id", keep=True)
    # No category at all — the "the parameter was dropped" reference point.
    nocat, _ = vtc("no category (whole of OLX)", {"limit": 1}, bucket="category_id")
    _verdict("category_id", nocat, {"smartphones": base85, "cars": cat108},
             {"indexed": cat_idx, "repeated": cat_rep}, findings["category_id"])
    for form, data in (("indexed", cat_idx_data), ("repeated", cat_rep_data)):
        cats = sorted({(o.get("category") or {}).get("id") for o in (data or {}).get("data", [])})
        print(f"       {form:<9} category ids in data[]: {cats}")
        findings["category_id"].setdefault("category_ids_in_data", {})[form] = cats

    # ------------------------------------------------------ 6. currency, sort_by
    print("\n  -- currency / sort_by --")
    cur_uah, _ = vtc("currency=UAH", {"category_id": 85, "limit": 1,
                                      "currency": "UAH"}, bucket="currency")
    cur_usd, _ = vtc("currency=USD", {"category_id": 85, "limit": 1,
                                      "currency": "USD"}, bucket="currency")
    cur_idx, _ = vtc("currency[0]=UAH&[1]=USD", {"category_id": 85, "limit": 1,
                                                 "currency[0]": "UAH",
                                                 "currency[1]": "USD"}, bucket="currency")
    cur_rep, _ = vtc("currency=UAH&currency=USD (repeated)",
                     [("category_id", 85), ("limit", 1),
                      ("currency", "UAH"), ("currency", "USD")], bucket="currency")
    _verdict("currency", base85, {"uah": cur_uah, "usd": cur_usd},
             {"indexed": cur_idx, "repeated": cur_rep}, findings["currency"])

    # sort_by cannot be judged by vtc at all (sorting does not filter), so the
    # evidence here is the ORDER of data[]: which of the two sorts actually won.
    sorts = {}
    for label, params in (
        ("sort_by=filter_float_price:asc",
         {"category_id": 85, "limit": 10, "sort_by": "filter_float_price:asc"}),
        ("sort_by=filter_float_price:desc",
         {"category_id": 85, "limit": 10, "sort_by": "filter_float_price:desc"}),
        ("sort_by[0]=asc&sort_by[1]=desc",
         {"category_id": 85, "limit": 10, "sort_by[0]": "filter_float_price:asc",
          "sort_by[1]": "filter_float_price:desc"}),
        ("sort_by=asc&sort_by=desc (repeated)",
         [("category_id", 85), ("limit", 10),
          ("sort_by", "filter_float_price:asc"), ("sort_by", "filter_float_price:desc")]),
    ):
        _, data = vtc(label, params, bucket="sort_by")
        # Promoted slots are inserted into data[] regardless of the sort (§3.4),
        # so judging the order without dropping them always reads "neither".
        prices = _prices(data)
        direction = ("asc" if all(prices[i] <= prices[i + 1] for i in range(len(prices) - 1))
                     else "desc" if all(prices[i] >= prices[i + 1] for i in range(len(prices) - 1))
                     else "neither")
        # An empty list under `:asc` is not a failed probe: the cheapest phones
        # are all "Обмін" (barter, no numeric price) and are dropped by _prices.
        # `:desc` is what actually settles which sort won.
        print(f"       organic order={direction:<8} prices: {prices[:6] or '[] (all Обмін)'}")
        sorts[label] = {"direction": direction, "organic_prices": prices}
    findings["sort_by"]["order"] = sorts

    # ------------------------------------------------- 7. several price ranges?
    print("\n  -- filter_float_price: several ranges? --")
    p_low, _ = vtc("price 1000..5000", {"category_id": 85, "limit": 1,
                                        "filter_float_price:from": 1000,
                                        "filter_float_price:to": 5000}, bucket="price")
    p_high, _ = vtc("price 20000..30000", {"category_id": 85, "limit": 1,
                                           "filter_float_price:from": 20000,
                                           "filter_float_price:to": 30000}, bucket="price")
    p_idx, _ = vtc("price[0]:from=1000&[0]:to=5000&[1]:from=20000&[1]:to=30000",
                   {"category_id": 85, "limit": 1,
                    "filter_float_price[0]:from": 1000, "filter_float_price[0]:to": 5000,
                    "filter_float_price[1]:from": 20000, "filter_float_price[1]:to": 30000},
                   bucket="price")
    p_rep, _ = vtc("price:from repeated (1000, 20000)",
                   [("category_id", 85), ("limit", 1),
                    ("filter_float_price:from", 1000), ("filter_float_price:from", 20000),
                    ("filter_float_price:to", 5000), ("filter_float_price:to", 30000)],
                   bucket="price")
    _verdict("filter_float_price (two ranges)", base85,
             {"1000..5000": p_low, "20000..30000": p_high},
             {"indexed": p_idx, "repeated": p_rep}, findings["price"])

    # The one raw response worth keeping in full shape: the array form that
    # actually works. Two brands asked for, both present in data[] — everything
    # else in this group is a comparison against numbers derived from it.
    if both_data:
        save_sample("multivalue-enum-array-or.json",
                    {"_source": "category_id=85&filter_enum_mobile_phone_manufacturer[0]=2065"
                                "&filter_enum_mobile_phone_manufacturer[1]=2075 (limit=25)",
                     "_note": "Indexed array over a categorical enum: vtc=29577 = 28245 (Apple) "
                              "+ 1332 (Google) exactly, and data[] mixes both brands — OR. "
                              "Trimmed to 2 offers; look at params[].mobile_phone_manufacturer.",
                     **both_data},
                    trim_data=2)
    if rep_data:
        save_sample("multivalue-repeated-key-lastwins.json",
                    {"_source": "the same two brands as a REPEATED key: "
                                "filter_enum_mobile_phone_manufacturer=2065&…=2075 (limit=25)",
                     "_note": "The trap. 200 OK, but vtc=1332 — exactly Google alone, and data[] "
                              "holds Google only: the last value overwrote the first. A repeated "
                              "key is NOT an array form on this API.",
                     **rep_data},
                    trim_data=2)

    save_sample("multivalue-summary.json",
                {"_note": "Which /api/v1/offers/ parameters accept several values. Judged by "
                          "metadata.visible_total_count (an unknown parameter is silently "
                          "dropped with 200 — README §3.2), plus the contents of data[]. "
                          "Measured 2026-08-17. `verdict` is derived by probe.py::_verdict.",
                 "parameters": findings},
                trim_data=None)


def _verdict(param: str, base, singles: dict, forms: dict, bucket: dict) -> None:
    """Classify a multi-value probe by arithmetic and record it.

    `singles` are the vtc of each value on its own, `forms` the vtc of the two
    array spellings. See probe_multivalue's docstring for the rules.
    """
    values = list(singles.values())
    expected_or = sum(v for v in values if v is not None)
    bucket["baseline_vtc"] = base
    bucket["single_vtc"] = singles
    bucket["expected_if_or"] = expected_or
    # A probe with no vtc answered 400; tell "rejected as array" apart from a
    # genuine failure by looking at the message OLX sent back.
    rejected = {p["label"]: p.get("error", {}).get("validation")
                for p in bucket["probes"] if p["visible_total_count"] is None}
    out = {}
    for form, got in forms.items():
        if got is None:
            detail = " / ".join(sorted({v.get("detail", "") for vs in rejected.values()
                                        if vs for v in vs}))
            out[form] = f"400 rejected: {detail}" if detail else "no answer"
        elif got == expected_or and len(values) > 1 and expected_or != base:
            out[form] = "OR (array works)"
        elif got == base:
            out[form] = "parameter dropped (== baseline)"
        elif got == values[0]:
            out[form] = "first value only"
        elif got == values[-1]:
            out[form] = "last value only"
        elif got == 0:
            out[form] = "AND / empty"
        else:
            out[form] = f"other ({got})"
    bucket["verdict"] = out
    print(f"       VERDICT {param}: base={base} singles={singles} "
          f"or_expected={expected_or} -> {out}")


def _offer_digest(offers: list) -> list:
    """Keep only what a multivalue probe is judged on, not the whole offer.

    Six offers is enough to show a mix (two brands, two cities); the aggregate
    lists next to it — `brands_in_data`, `city_ids_in_data` — are computed over
    the whole page and are what the verdict actually rests on.
    """
    digest = []
    for offer in offers[:6]:
        digest.append({
            "id": offer.get("id"),
            "title": (offer.get("title") or "")[:60],
            "category_id": (offer.get("category") or {}).get("id"),
            "city": ((offer.get("location") or {}).get("city") or {}).get("id"),
            "business": offer.get("business"),
            "params": {p.get("key"): (p.get("value") or {}).get("label")
                       for p in offer.get("params") or []},
        })
    return digest


def _param_values(data, key: str) -> list:
    """Distinct labels of `params[key]` across data[] — e.g. every brand shown."""
    seen = set()
    for offer in (data or {}).get("data", []):
        for param in offer.get("params") or []:
            if param.get("key") == key:
                seen.add((param.get("value") or {}).get("label"))
    return sorted(v for v in seen if v)


def _city_ids(data) -> list:
    """Distinct `location.city.id` across data[]."""
    return sorted({((o.get("location") or {}).get("city") or {}).get("id")
                   for o in (data or {}).get("data", [])} - {None})


def _prices(data) -> list:
    """Prices of the ORGANIC offers in data[], in listing order.

    Paid slots are inserted into data[] at the positional indices listed in
    `metadata.promoted` (§3.4) and ignore the requested sort, so they have to
    go before the ordering can be judged. Offers priced "договірна" carry no
    numeric value and are skipped rather than counted as 0 — a 0 in the middle
    of an ascending page would read as a broken sort.
    """
    promoted = set(((data or {}).get("metadata") or {}).get("promoted") or [])
    out = []
    for index, offer in enumerate((data or {}).get("data", [])):
        if index in promoted:
            continue
        for param in offer.get("params") or []:
            if param.get("key") == "price":
                value = (param.get("value") or {}).get("value")
                if isinstance(value, (int, float)) and value:
                    out.append(value)
                break
    return out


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


def probe_distance(cache: bool) -> None:
    """Is there a native radius filter — "my city and N km around it" (README §3.6)?

    Judged the same way as every other group: an unknown top-level parameter is
    answered with 200 and silently dropped (§3.2), so only a changed
    `visible_total_count` (vtc) proves anything. Four candidate names are probed
    against a Kyiv baseline; the winner is then mapped out in full.

    The name is not guessed: OLX's own web UI spells the radius `search[dist]=30`
    in the page URL, and the API translates that family to bare parameters
    (`search[district_id]` -> `district_id`), which is what points at `distance`.
    """
    print("\n== distance / radius filter ==")
    f = lambda p, q=None: fetch(p, q, use_cache=cache)  # noqa: E731

    cat, city, district = 85, 268, 11  # smartphones, Kyiv, Pecherskyi
    findings: dict = {}

    def vtc(label: str, extra, *, keep: bool = False):
        """One probe against the Kyiv/category-85 anchor; prints and returns vtc."""
        params = {"category_id": cat, "limit": 50 if keep else 1}
        params.update(extra)
        res = f("/api/v1/offers/", params)
        data = as_json(res)
        count = ((data or {}).get("metadata") or {}).get("visible_total_count")
        note = f"vtc={count}"
        if res["status"] != 200:
            # A 400 here is a *result*: `distance` is one of the very few
            # parameters OLX validates strictly (§3.2 exception).
            note = ((data or {}).get("error") or {}).get("detail", res["body"][:70])
        report(label, res, note=note)
        return count, data

    def outcome(label: str, extra) -> dict:
        """Same probe, but recorded as status + vtc/error — for the 400 cases."""
        count, data = vtc(label, extra)
        if count is not None:
            return {"http_status": 200, "visible_total_count": count}
        return {"http_status": 400, "error": (data or {}).get("error")}

    # ------------------------------------------------- 1. which name is real
    print("\n  -- candidate names (baseline = Kyiv, no radius) --")
    base, _ = vtc("city=268 baseline", {"city_id": city})
    names = {}
    for name in ("distance", "dist", "radius", "search[dist]", "d"):
        small, _ = vtc(f"{name}=5", {"city_id": city, name: 5})
        big, _ = vtc(f"{name}=100", {"city_id": city, name: 100})
        works = small != base or big != base
        names[name] = {"vtc_5": small, "vtc_100": big, "changes_the_result_set": works}
        print(f"       {name:<14} -> {'WORKS' if works else 'ignored (silently dropped)'}")
    findings["candidate_names"] = names
    findings["baseline_no_param"] = base

    # ------------------------------------------- 2. units, range, monotonicity
    # The web dropdown offers 0/2/5/10/15/30/50/75/100 km, but the API is not
    # limited to that list — arbitrary integers are accepted (42, 101, 1000).
    print("\n  -- value curve (km) --")
    curve = {}
    for value in (0, 1, 2, 3, 5, 7, 10, 15, 30, 42, 50, 75, 99, 100, 101, 200, 1000):
        curve[str(value)], _ = vtc(f"distance={value}", {"city_id": city, "distance": value})
    findings["value_curve_kyiv_cat85"] = curve
    monotonic = all(
        (curve[a] or 0) <= (curve[b] or 0)
        for a, b in zip(list(curve)[:-1], list(curve)[1:])
    )
    print(f"       monotonic (bigger radius never returns fewer): {monotonic}")
    findings["monotonic"] = monotonic

    # ------------------------------------------------------ 3. what it anchors on
    print("\n  -- anchor: distance needs a city --")
    findings["requires_city_id"] = {
        key: outcome(label, extra)
        for key, label, extra in (
            ("no_geo", "no geo + distance=50", {"distance": 50}),
            ("region_only", "region only + distance=50", {"region_id": 25, "distance": 50}),
            ("city", "city + distance=50", {"city_id": city, "distance": 50}),
        )
    }

    # With a district set, the radius is measured from the DISTRICT, not the
    # city: district+d=30 (14927) stays below city+d=30 (15373).
    print("\n  -- district wins over city as the anchor --")
    anchor = {}
    anchor["district_only"], _ = vtc("district=11", {"city_id": city, "district_id": district})
    for value in (5, 30):
        anchor[f"district_d{value}"], _ = vtc(
            f"district=11 distance={value}",
            {"city_id": city, "district_id": district, "distance": value},
        )
    anchor["city_d30"], _ = vtc("city distance=30", {"city_id": city, "distance": 30})
    findings["district_overrides_city_as_anchor"] = anchor

    # ---------------------------------------------------- 4. invalid values
    print("\n  -- invalid values (this parameter IS validated) --")
    findings["invalid_values"] = {
        (value or "(empty)"): outcome(f"distance={value!r}", {"city_id": city, "distance": value})
        for value in ("-5", "abc", "10.5", "")
    }

    # A small town, to show this is not a big-city quirk: at 100 km Bila Tserkva
    # swallows Kyiv, and the count jumps ~36x. Relevant when sizing the traffic.
    print("\n  -- small city: Bila Tserkva (60) --")
    small: dict = {}
    for value in (None, 0, 10, 50, 100):
        extra = {"city_id": 60} if value is None else {"city_id": 60, "distance": value}
        small["base" if value is None else str(value)], _ = vtc(
            f"city=60 distance={value}", extra
        )
    findings["small_city_bila_tserkva_60"] = small

    # ------------------------------- 5. the decisive evidence: data[] contents
    # vtc alone cannot show *which* offers were added. Neighbouring towns show
    # up, and at 100 km the selection crosses the region border.
    print("\n  -- result-set contents (cities and regions in data[]) --")
    contents = {}
    for label, extra in (
        ("no_distance", {}),
        ("distance_30", {"distance": 30}),
        ("distance_100", {"distance": 100}),
    ):
        count, data = vtc(
            f"contents: {label}",
            {"city_id": city, "sort_by": "created_at:desc", **extra},
            keep=True,
        )
        cities: dict[str, int] = {}
        regions: dict[str, int] = {}
        for offer in (data or {}).get("data") or []:
            loc = offer.get("location") or {}
            name = (loc.get("city") or {}).get("name")
            cities[name] = cities.get(name, 0) + 1
            region = (loc.get("region") or {}).get("name")
            regions[region] = regions.get(region, 0) + 1
        print(f"       cities:  {cities}")
        print(f"       regions: {regions}")
        contents[label] = {"visible_total_count": count,
                           "cities_in_data": cities, "regions_in_data": regions}
    findings["result_set_contents"] = contents

    save_sample("search-distance.json",
                {"_note": "Does /api/v1/offers/ support a distance/radius filter. Judged by "
                          "metadata.visible_total_count and the contents of data[], never by "
                          "the HTTP status (README §3.2). See README §3.6.",
                 "anchor": {"category_id": cat, "city_id": city, "city": "Київ"},
                 **findings},
                trim_data=None)


GROUPS = {
    "offers": probe_offers,
    "single": probe_single,
    "dictionaries": probe_dictionaries,
    "freshness": probe_freshness,
    "multivalue": probe_multivalue,
    "protection": probe_protection,
    "html": probe_html_fallback,
    "distance": probe_distance,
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
