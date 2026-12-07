# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = [
#     "python-statement @ git+https://github.com/dwillis/python-statement.git@4e1a8cd8009c8deb84bb08873eca395b1a2358aa",
#     "newspaper4k>=0.9.3",
#     "lxml_html_clean",
#     "beautifulsoup4",
#     "python-dateutil",
#     "requests",
# ]
# ///
"""
02_scrape_committees_20261129.py

Purpose
-------
Scrape the full press release history of the 84 committee press pages
(45 committees) and save it next to the author's committee data:

    data/raw_data/congress press/committee/            <- author's snapshot (script 01), read only
    data/raw_data/congress press/committee_scraped/    <- this script
        YYYY/YYYY-MM.jsonl     releases by release month (author's record format)
        undated.jsonl          releases with no known date
        _meta/committees_with_scrapers.json   committee names (python-statement)
        _meta/listing_progress.json           which press pages are done

Sources
-------
- Scrapers: python-statement by Derek Willis, pinned to commit 4e1a8cd. Called, not copied.
- Clipped code: dwillis/congress-press, commit 8a83cca11a409ccf17c7b41e863ab0c38abed412
  (MIT license, (c) Derek Willis). Each block says "CLIPPED FROM <file> lines X-Y";
  "CHANGED:" notes any edit. Files are at
  https://github.com/dwillis/congress-press/blob/8a83cca11a409ccf17c7b41e863ab0c38abed412/scripts/
- Our code: polite HTTP (B), storage (D), commands (E). The daily update workflow is not used.

Politeness
----------
One request at a time; at least 3 s (+ random 0-1.5 s) between requests and at least
10 s between requests to the same site; text requests rotate across sites; robots.txt
obeyed; on 429/503 wait 2 minutes and retry once; on 403 skip that site for good; stop the
run after 3 blocked press pages in a row.

Written: 2026-11-29. Revised 2026-12-07: listings save after every page and resume
from the next page (a long press page was restarting from page 1 in every run).
Revised 2026-12-01: at least 10 s between requests to the
same site, and the text step rotates across sites (Senate Banking refused us after
many consecutive requests). Revised 2026-11-30: sites that answer 403/429 are saved in
_meta/blocked_hosts.json and never contacted again in later runs. Revised 2026-11-29: Python <3.14 (lxml build issue on 3.15),
browser User-Agent as in python-statement (Senate sites refused the research UA),
code slimmed (no page cache, fewer options).

Usage (from the project root)
-----
    uv run codes/02_scrape_committees_20261129.py test        # ~15 requests, saves nothing
    uv run codes/02_scrape_committees_20261129.py listings    # all press pages; resumable
    uv run codes/02_scrape_committees_20261129.py text        # full text; resumable
    uv run codes/02_scrape_committees_20261129.py status
Options: --committee HSAG, --scraper hsag_majority, --max-pages N, --limit N.
Ctrl+C stops safely; rerun the same command to continue.
"""

import argparse
import json
import logging
import random
import re
import sys
import time
import types
import urllib.robotparser
from collections import Counter
from itertools import zip_longest
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

# =============================================================================
# A. Settings
# =============================================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PRESS_DIR = PROJECT_ROOT / "data" / "raw_data" / "congress press"
AUTHOR_DIR = PRESS_DIR / "committee"
OUT_DIR = PRESS_DIR / "committee_scraped"
META_DIR = OUT_DIR / "_meta"
UNDATED_FILE = OUT_DIR / "undated.jsonl"
PROGRESS_FILE = META_DIR / "listing_progress.json"
BLOCKED_FILE = META_DIR / "blocked_hosts.json"   # sites that refused us; never contacted again
LOG_DIR = PROJECT_ROOT / "codes" / "logs"

COMMITTEES_JSON_URL = ("https://raw.githubusercontent.com/dwillis/python-statement/"
                       "4e1a8cd8009c8deb84bb08873eca395b1a2358aa/committees_with_scrapers.json")

# Same User-Agent python-statement sends (python_statement/scraper.py, open_html).
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36")
DELAY = 3.0             # seconds between any two requests, plus random 0-1.5 s
HOST_DELAY = 10.0       # seconds between two requests to the same site
MAX_PAGES = 500         # author's default for committees (backfill.py line 44)
MAX_BLOCKED_IN_ROW = 3

log = logging.getLogger("committees")


# =============================================================================
# B. Polite HTTP (our code). Every request in this script goes through get().
# =============================================================================

class PoliteHTTP:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.last = 0.0
        self.last_by_host = {}      # host -> time of last request
        self.robots = {}            # host -> RobotFileParser (or None if no robots.txt)
        self.blocked = set(json.loads(BLOCKED_FILE.read_text())) if BLOCKED_FILE.exists() else set()
        self.counts = Counter()     # HTTP status codes seen

    def _pause(self, host):
        now = time.monotonic()
        wait = max(self.last + DELAY + random.uniform(0, 1.5),
                   self.last_by_host.get(host, 0.0) + HOST_DELAY) - now
        if wait > 0:
            time.sleep(wait)
        self.last = self.last_by_host[host] = time.monotonic()

    def _allowed(self, url):
        p = urlparse(url)
        if p.netloc not in self.robots:
            self._pause(p.netloc)
            r = self.session.get(f"{p.scheme}://{p.netloc}/robots.txt", timeout=30)
            rp = None
            if r.status_code == 200:
                rp = urllib.robotparser.RobotFileParser()
                rp.parse(r.text.splitlines())
            self.robots[p.netloc] = rp
        rp = self.robots[p.netloc]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def get(self, url, **_ignored):
        """Polite GET; extra arguments from python-statement (headers, timeout) are ignored."""
        host = urlparse(url).netloc
        if host in self.blocked:
            raise requests.exceptions.ConnectionError(f"{host} blocked us earlier")
        if not self._allowed(url):
            raise requests.exceptions.ConnectionError(f"robots.txt disallows {url}")
        for attempt in (1, 2):
            self._pause(host)
            resp = self.session.get(url, timeout=30)
            self.counts[resp.status_code] += 1
            if resp.status_code in (429, 503) and attempt == 1:
                log.warning(f"    {host} answered {resp.status_code} (slow down); waiting 2 min")
                time.sleep(120)
                continue
            if resp.status_code in (403, 429, 503):
                self.blocked.add(host)
                META_DIR.mkdir(parents=True, exist_ok=True)
                BLOCKED_FILE.write_text(json.dumps(sorted(self.blocked), indent=1))
                log.warning(f"    {host} answered {resp.status_code}; skipping this site from now on")
            return resp


def install_polite_http(http):
    """Route python-statement's requests through PoliteHTTP.

    python_statement/scraper.py calls requests.get(...). We replace the name
    `requests` inside that one module with a stand-in whose .get is ours.
    """
    import python_statement.scraper as ps
    ps.requests = types.SimpleNamespace(get=http.get, exceptions=requests.exceptions)
    ps.Scraper.disable_cache()


# =============================================================================
# C. Clipped code from dwillis/congress-press @ 8a83cca (MIT license)
# =============================================================================

# ---- CLIPPED FROM scripts/utils.py lines 182-216 (load_committee_map) ----
# CHANGED: reads committees_with_scrapers.json from a path we pass in.
def load_committee_map(committees_json, committee_config):
    """scraper_name -> {thomas_id, name, chamber}."""
    by_thomas = {c["thomas_id"]: c for c in json.loads(Path(committees_json).read_text())}
    chambers = {"house": "House", "senate": "Senate", "joint": "Joint"}
    prefix_chamber = {"H": "House", "S": "Senate", "J": "Joint"}
    out = {}
    for name, config in committee_config.items():
        tid = config["thomas_id"]
        info = by_thomas.get(tid, {})
        out[name] = {"thomas_id": tid, "name": info.get("name"),
                     "chamber": chambers.get(info.get("type"), prefix_chamber.get(tid[:1]))}
    return out


# ---- CLIPPED FROM scripts/utils.py lines 219-343 -- unchanged logic ----
# Decides each release's party and majority/minority side ON ITS RELEASE DATE.
# Note: majority_party() raises an error for dates from 2027-01-03 until the
# 120th Congress is added to CHAMBER_CONTROL.
CHAMBER_CONTROL = {
    "House": [
        ("2001-01-03", "Republican"), ("2007-01-04", "Democrat"), ("2011-01-05", "Republican"),
        ("2019-01-03", "Democrat"), ("2023-01-03", "Republican"),
    ],
    "Senate": [
        ("2001-01-03", "Democrat"), ("2001-01-20", "Republican"), ("2001-06-06", "Democrat"),
        ("2003-01-07", "Republican"), ("2007-01-04", "Democrat"), ("2015-01-06", "Republican"),
        ("2021-01-20", "Democrat"), ("2025-01-03", "Republican"),
    ],
}
CONTROL_KNOWN_UNTIL = "2027-01-03"


def majority_party(chamber, date_str):
    transitions = CHAMBER_CONTROL.get(chamber)
    if not transitions or not date_str or date_str < transitions[0][0]:
        return None
    if date_str >= CONTROL_KNOWN_UNTIL:
        raise ValueError(f"Chamber control after {CONTROL_KNOWN_UNTIL} unknown: update CHAMBER_CONTROL")
    party = None
    for start, p in transitions:
        if date_str >= start:
            party = p
    return party


def other_party(party):
    return {"Democrat": "Republican", "Republican": "Democrat"}.get(party)


_PARTY_WORDS = [(re.compile(r"democrat|dems"), "Democrat"), (re.compile(r"republican|gop"), "Republican")]


def site_party(url_base):
    url = (url_base or "").lower()
    for pattern, party in _PARTY_WORDS:
        if pattern.search(url):
            return party
    return None


def committee_attribution(config, committee_info, date_str, collected_date=None):
    """`committee` object of a record. party = party running the press page when
    scraped; side = that party's majority/minority status on the release date."""
    info = committee_info or {}
    chamber = info.get("chamber")
    config_side = config.get("side")
    collected = collected_date or str(date.today())

    side, party, basis = config_side, None, None
    if config_side != "full":
        party = site_party(config.get("url_base"))
        if party:
            basis = "site"
        elif chamber in ("House", "Senate"):
            majority_then = majority_party(chamber, collected)
            if majority_then:
                party = majority_then if config_side == "majority" else other_party(majority_then)
                basis = "label"
        if party and date_str and chamber in ("House", "Senate"):
            majority = majority_party(chamber, date_str)
            if majority:
                side = "majority" if majority == party else "minority"

    return {"thomas_id": info.get("thomas_id") or config.get("thomas_id"), "name": info.get("name"),
            "chamber": chamber, "side": side, "party": party, "party_basis": basis}


# ---- CLIPPED FROM scripts/backfill.py lines 48-82 (scrape_all_pages) ----
# CHANGED: stops when the site blocked us; logs each page; returns a status.
def scrape_all_pages(name, max_pages, http, scraper_cls, start_page=1, on_page=None):
    """Page through one press page until empty, repeating, blocked or max_pages.
    Returns (results, pages, status), status in done / hit_cap / blocked / error.
    CHANGED (2026-12-07): can start at a later page, and calls on_page(page, results)
    after each page so the caller can save progress."""
    all_results, seen_urls = [], set()
    host = urlparse(scraper_cls._get_config(name)["url_base"]).netloc
    for page in range(start_page, max_pages + 1):
        try:
            results = scraper_cls.run_scraper(name, page)
        except Exception as e:
            log.info(f"  {name} page {page}: error - {e}")
            return all_results, page - 1, "error"
        if host in http.blocked:
            return all_results, page - 1, "blocked"
        if not results:
            return all_results, page - 1, "done"
        new_urls = {r["url"] for r in results if r.get("url")}
        if new_urls and new_urls.issubset(seen_urls):     # site loops back to an old page
            return all_results, page - 1, "done"
        seen_urls |= new_urls
        all_results.extend(results)
        if on_page:
            on_page(page, results)
        dates = sorted(str(r["date"]) for r in results if r.get("date"))
        log.info(f"  {name} page {page}: {len(results)} items" + (f", {dates[0]} .. {dates[-1]}" if dates else ""))
    return all_results, max_pages, "hit_cap"


# ---- CLIPPED FROM scripts/collect_text.py lines 42-115 (extract_date_from_html) -- unchanged ----
def extract_date_from_html(html):
    """Return (date_str, is_partial): "YYYY-MM-DD", or "MM-DD" when no year is found."""
    from bs4 import BeautifulSoup
    from dateutil import parser as dateutil_parser

    soup = BeautifulSoup(html, "html.parser")
    for attr, val in [("property", "article:published_time"), ("name", "date"),
                      ("name", "pubdate"), ("property", "og:article:published_time")]:
        meta = soup.find("meta", attrs={attr: val})
        if meta and meta.get("content"):
            try:
                return str(dateutil_parser.parse(meta["content"].strip()).date()), False
            except (ValueError, OverflowError):
                continue

    time_el = soup.find("time", attrs={"datetime": True})
    if time_el:
        try:
            parsed = dateutil_parser.parse(time_el["datetime"])
            if parsed.year > 1900:
                return str(parsed.date()), False
        except (ValueError, OverflowError):
            pass

    months = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    for selector in [".date", ".press-date", ".newsie_details_date", "span.date"]:
        el = soup.select_one(selector)
        if el:
            text = el.get_text(strip=True)
            full = re.search(rf"({months}\s+\d{{1,2}},?\s+\d{{4}})", text)
            if full:
                try:
                    return str(dateutil_parser.parse(full.group(1)).date()), False
                except (ValueError, OverflowError):
                    pass
            partial = re.search(rf"({months}\s+\d{{1,2}})\b", text)
            if partial:
                try:
                    d = dateutil_parser.parse(partial.group(1))
                    return f"{d.month:02d}-{d.day:02d}", True
                except (ValueError, OverflowError):
                    pass
    return None, False


# ---- CLIPPED FROM scripts/collect_text.py lines 118-162 (extract_text_bs4) -- unchanged ----
def extract_text_bs4(html):
    """Fallback text extraction with BeautifulSoup."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for selector in [".press-release__body", ".press-release-content", ".newsie_details_body",
                     "article .field--text", "article .entry-content", "article",
                     '[role="main"]', "main", "#content", ".content"]:
        el = soup.select_one(selector)
        if el:
            for tag in el.find_all(["nav", "aside", "script", "style"]):
                tag.decompose()
            text = el.get_text(separator="\n", strip=True)
            if len(text) >= 50:
                return text
    body = soup.find("body")
    if body:
        for tag in body.find_all(["nav", "header", "footer", "aside", "script", "style", "noscript"]):
            tag.decompose()
        text = body.get_text(separator="\n", strip=True)
        if len(text) >= 50:
            return text
    return None


# ---- CLIPPED FROM scripts/collect_text.py lines 165-205 (fetch_article) ----
# CHANGED: the page is downloaded through PoliteHTTP and passed to newspaper4k
# with download(input_html=...), so newspaper4k makes no request itself.
def fetch_article(url, http):
    """Return (text, publish_date, date_partial, error)."""
    try:
        from newspaper import Article

        resp = http.get(url)
        if resp.status_code != 200:
            return None, None, None, f"HTTP {resp.status_code}"
        article = Article(url)
        article.download(input_html=resp.text)
        article.parse()
        text = (article.text or "").strip() or extract_text_bs4(resp.text)

        pub_date, date_partial = None, None
        extracted, is_partial = extract_date_from_html(resp.text)
        if extracted:
            date_partial, pub_date = (extracted, None) if is_partial else (None, extracted)
        if not pub_date and article.publish_date:
            pub_date = str(article.publish_date)[:10]
        return text, pub_date, date_partial, None
    except Exception as e:
        return None, None, None, str(e)


# =============================================================================
# D. Storage (our code)
# =============================================================================

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.open(encoding="utf-8") if line.strip()]


def file_key(record):
    """'YYYY-MM' from the release date, or 'undated'."""
    return record["date"][:7] if record.get("date") else "undated"


def key_to_path(key):
    return UNDATED_FILE if key == "undated" else OUT_DIR / key[:4] / f"{key}.jsonl"


class Store:
    """All scraped releases in memory as {url: record}; save() rewrites only changed files."""

    def __init__(self):
        self.records, self.dirty = {}, set()
        for path in list(OUT_DIR.glob("[0-9]*/*.jsonl")) + [UNDATED_FILE]:
            for r in read_jsonl(path):
                self.records[r["url"]] = r

    def add(self, record):
        if record["url"] in self.records:
            return False
        self.records[record["url"]] = record
        self.dirty.add(file_key(record))
        return True

    def changed(self, record, old_key):
        self.dirty |= {old_key, file_key(record)}

    def save(self):
        groups = {}
        for r in self.records.values():
            groups.setdefault(file_key(r), []).append(r)
        for key in self.dirty:
            path = key_to_path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            rows = sorted(groups.get(key, []), key=lambda r: (r.get("date") or "", r["url"]))
            path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        self.dirty.clear()


def load_progress():
    return json.loads(PROGRESS_FILE.read_text()) if PROGRESS_FILE.exists() else {}


def save_progress(progress):
    META_DIR.mkdir(parents=True, exist_ok=True)
    PROGRESS_FILE.write_text(json.dumps(progress, indent=1, sort_keys=True))


def committees_json():
    path = META_DIR / "committees_with_scrapers.json"
    if not path.exists():
        META_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(requests.get(COMMITTEES_JSON_URL, timeout=60).content)
    return path


# =============================================================================
# E. Commands (our code)
# =============================================================================

def select_scrapers(configs, committee=None, scraper=None):
    if scraper:
        return [scraper]
    if committee:
        return sorted(n for n, c in configs.items() if c["thomas_id"] == committee.upper())
    # Alternate House and Senate/Joint pages so consecutive requests hit different servers.
    house = sorted(n for n in configs if n.startswith("h"))
    other = sorted(n for n in configs if not n.startswith("h"))
    return [x for pair in zip(house, other) for x in pair] + house[len(other):] + other[len(house):]


def cmd_test(args, http, scraper_cls, configs):
    """2 listing pages + 1 release from a few press pages. Saves nothing."""
    names = (select_scrapers(configs, args.committee, args.scraper) if (args.committee or args.scraper)
             else ["hsag_majority", "hswm_minority", "ssfi_majority", "ssju_majority", "jsec_majority"])
    rows = []
    for name in names:
        results, pages, status = scrape_all_pages(name, 2, http, scraper_cls)
        text = "-"
        if results:
            t, _, _, err = fetch_article(results[0]["url"], http)
            text = f"{len(t)} chars" if t else f"FAILED ({err or 'empty'})"
        rows.append((name, pages, len(results), "ok" if status == "hit_cap" else status, text))
    log.info("\nRESULT")
    for row in rows:
        log.info("  {:15s} pages={} items={:3d} status={:8s} text={}".format(*row))
    log.info(f"HTTP answers: {dict(http.counts)}; blocked by: {sorted(http.blocked) or 'none'}")


def cmd_listings(args, http, scraper_cls, configs, committee_map):
    """Phase 1: titles, URLs and dates from every listing page of each press page."""
    store, progress = Store(), load_progress()
    names = [n for n in select_scrapers(configs, args.committee, args.scraper)
             if progress.get(n, {}).get("status") not in ("done", "hit_cap", "blocked")]
    log.info(f"Listings: {len(names)} press pages to do; {len(store.records)} releases stored.")
    blocked_in_row = 0
    for i, name in enumerate(names, 1):
        prev = progress.get(name, {})
        start = prev.get("next_page", 1) if prev.get("status") == "in_progress" else 1
        log.info(f"[{i}/{len(names)}] {name}  {configs[name]['url_base']}  (from page {start})")
        stamp, counts = now_iso(), Counter({k: prev.get(k, 0) for k in ("items", "new")} if start > 1 else {})

        def on_page(page, results):
            # Save after every listing page, so an interrupted run loses at most one page.
            for item in results:
                date_str = str(item["date"]) if item.get("date") else None
                if not item.get("url") or (date_str and date_str > str(date.today())):
                    continue
                # ---- record layout CLIPPED FROM scripts/backfill.py lines 223-235 ----
                # CHANGED: undated records go to undated.jsonl, not the current month.
                counts["new"] += store.add({
                    "url": item["url"], "title": item.get("title", ""), "date": date_str,
                    "date_source": "scraper" if date_str else None,
                    "source": item.get("source", ""), "domain": item.get("domain", ""),
                    "scraper": name, "member": None,
                    "committee": committee_attribution(configs[name], committee_map.get(name), date_str),
                    "text": None, "collected_at": stamp, "updated_at": stamp,
                })
            counts["items"] += len(results)
            store.save()
            progress[name] = {"status": "in_progress", "next_page": page + 1, "pages": page,
                              "items": counts["items"], "new": counts["new"], "last_run": stamp}
            save_progress(progress)

        _, pages, status = scrape_all_pages(name, args.max_pages, http, scraper_cls, start, on_page)
        progress[name] = {"status": status, "pages": max(pages, start - 1), "items": counts["items"],
                          "new": counts["new"], "last_run": stamp}
        save_progress(progress)
        log.info(f"  -> {status}: {progress[name]['pages']} pages, {counts['items']} items, {counts['new']} new")

        blocked_in_row = blocked_in_row + 1 if status == "blocked" else 0
        if blocked_in_row >= MAX_BLOCKED_IN_ROW:
            log.error(f"{MAX_BLOCKED_IN_ROW} press pages in a row blocked us; stopping. Try again tomorrow.")
            break
    log.info(f"HTTP answers: {dict(http.counts)}")


def cmd_text(args, http, configs, committee_map):
    """Phase 2: full text (and missing dates) for stored releases without text."""
    store = Store()
    todo = [r for r in store.records.values() if r.get("text") is None and not r.get("text_error")]
    if args.committee:
        todo = [r for r in todo if r["committee"]["thomas_id"] == args.committee.upper()]

    # Reuse text the author already has (no request needed).
    author = {r["url"]: r for p in AUTHOR_DIR.glob("*/*.jsonl") for r in read_jsonl(p) if r.get("text")}
    for r in todo:
        if r["url"] in author:
            r["text"] = author[r["url"]]["text"]
            r["text_source"] = "author_congress_press"
            store.changed(r, file_key(r))
    todo = [r for r in todo if r.get("text") is None]
    # Rotate across sites (one release per site in turn) so no site gets many requests in a row.
    by_host = {}
    for r in todo:
        by_host.setdefault(urlparse(r["url"]).netloc, []).append(r)
    todo = [r for group in zip_longest(*by_host.values()) for r in group if r][: args.limit or None]
    log.info(f"Text: {len(todo)} releases to fetch (about {len(todo) * (DELAY + 0.75) / 3600:.1f} hours).")

    try:
        for i, r in enumerate(todo, 1):
            if urlparse(r["url"]).netloc in http.blocked:
                continue
            old_key = file_key(r)
            text, pub_date, date_partial, error = fetch_article(r["url"], http)
            if text:
                r["text"] = text
            else:
                r["text_error"] = error or "empty"
            # ---- date backfill CLIPPED FROM scripts/collect_text.py lines 271-281 ----
            # CHANGED: also recomputes the committee side for the new date.
            if pub_date and pub_date <= str(date.today()) and not r.get("date"):
                r["date"], r["date_source"] = pub_date, "page_html"
                r["committee"] = committee_attribution(configs[r["scraper"]], committee_map.get(r["scraper"]),
                                                       pub_date, r["collected_at"][:10])
            elif not r.get("date") and date_partial:
                r["date_partial"] = date_partial
            r["updated_at"] = now_iso()
            store.changed(r, old_key)
            if i % 50 == 0:
                store.save()
                log.info(f"  {i}/{len(todo)} done")
    finally:
        store.save()    # also on Ctrl+C
    log.info(f"HTTP answers: {dict(http.counts)}; blocked by: {sorted(http.blocked) or 'none'}")


def cmd_status():
    recs, progress = list(Store().records.values()), load_progress()
    log.info(f"Press pages: {len(progress)}/84 attempted {dict(Counter(p['status'] for p in progress.values()))}")
    log.info(f"Releases: {len(recs)}; with text: {sum(bool(r.get('text')) for r in recs)}; "
             f"text failed: {sum(bool(r.get('text_error')) for r in recs)}; "
             f"undated: {sum(not r.get('date') for r in recs)}")
    log.info(f"By year: {dict(sorted(Counter((r.get('date') or 'none')[:4] for r in recs).items()))}")


# =============================================================================
# F. Entry point
# =============================================================================

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["test", "listings", "text", "status"])
    p.add_argument("--committee", help="one committee, e.g. HSAG")
    p.add_argument("--scraper", help="one press page, e.g. hsag_majority")
    p.add_argument("--max-pages", type=int, default=MAX_PAGES)
    p.add_argument("--limit", type=int, default=0, help="text: at most this many releases")
    args = p.parse_args()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout)]
    if args.command != "status":
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        handlers.append(logging.FileHandler(LOG_DIR / f"02_scrape_committees_{args.command}_{stamp}.log"))
    logging.basicConfig(level=logging.INFO, format="%(message)s", handlers=handlers)

    if args.command == "status":
        return cmd_status()

    from python_statement import Scraper
    from python_statement.committee_config import COMMITTEE_CONFIG

    http = PoliteHTTP()
    install_polite_http(http)
    log.info(f"{now_iso()}  command={args.command}")
    try:
        if args.command == "test":
            cmd_test(args, http, Scraper, COMMITTEE_CONFIG)
        else:
            committee_map = load_committee_map(committees_json(), COMMITTEE_CONFIG)
            if args.command == "listings":
                cmd_listings(args, http, Scraper, COMMITTEE_CONFIG, committee_map)
            else:
                cmd_text(args, http, COMMITTEE_CONFIG, committee_map)
    except KeyboardInterrupt:
        log.info("Stopped. Progress is saved; rerun the same command to continue.")


if __name__ == "__main__":
    main()
