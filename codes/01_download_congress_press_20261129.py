"""
01_download_congress_press_20261129.py

Purpose
-------
Download the ready-made press release files from the GitHub repo
dwillis/congress-press (MIT license). No scraping is needed: the author's
daily GitHub Action already stores the data as monthly JSONL files.

  Source path in repo                      -> Local path
  data/YYYY/YYYY-MM.jsonl                  -> data/raw_data/congress press/member/YYYY/YYYY-MM.jsonl
  data/committees/YYYY/YYYY-MM.jsonl       -> data/raw_data/congress press/committee/YYYY/YYYY-MM.jsonl

Files are pinned to one commit SHA, so a run is reproducible. Re-running the
script skips files that are already complete (same byte size as on GitHub),
so it is safe to resume after an interruption, and it picks up new months
or files the author has updated since the last run.

A manifest CSV (commit SHA, file, size, download time) is written next to the
data for provenance.

Written: 2026-11-29

Usage (run from the project root)
-----
    python codes/01_download_congress_press_20261129.py                 # both collections
    python codes/01_download_congress_press_20261129.py --collection committee
    python codes/01_download_congress_press_20261129.py --start-year 2015

Optional: set GITHUB_TOKEN to raise the GitHub API rate limit (not usually needed;
the script makes only 2 API calls).

Dependencies: Python standard library only.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = "dwillis/congress-press"
BRANCH = "main"
API = f"https://api.github.com/repos/{REPO}"
RAW = f"https://raw.githubusercontent.com/{REPO}"

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = PROJECT_ROOT / "data" / "raw_data" / "congress press"


def _request(url: str, api: bool = False) -> urllib.request.Request:
    headers = {"User-Agent": "congress-press-downloader"}
    token = os.environ.get("GITHUB_TOKEN")
    if api and token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def get_json(url: str) -> dict:
    with urllib.request.urlopen(_request(url, api=True), timeout=60) as r:
        return json.load(r)


def list_remote_files(sha: str) -> list[dict]:
    """Return every JSONL file under data/ with its collection and local path."""
    tree = get_json(f"{API}/git/trees/{sha}?recursive=1")
    if tree.get("truncated"):
        sys.exit("GitHub returned a truncated file list; cannot continue safely.")
    files = []
    for item in tree["tree"]:
        path = item["path"]
        if item["type"] != "blob" or not path.endswith(".jsonl") or not path.startswith("data/"):
            continue
        if path.startswith("data/committees/"):
            collection = "committee"
            rel = path.removeprefix("data/committees/")
        else:
            collection = "member"
            rel = path.removeprefix("data/")
        files.append({
            "collection": collection,
            "repo_path": path,
            "local_path": OUT_DIR / collection / rel,
            "year": int(rel.split("/")[0]),
            "size": item["size"],
        })
    return files


def download(url: str, dest: Path, expected_size: int, retries: int = 4) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(_request(url), timeout=120) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            if tmp.stat().st_size != expected_size:
                raise IOError(f"size {tmp.stat().st_size} != expected {expected_size}")
            tmp.replace(dest)
            return
        except Exception as exc:  # network hiccup or truncated transfer
            print(f"    attempt {attempt} failed: {exc}")
            time.sleep(2 * attempt)
    raise RuntimeError(f"giving up on {url}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--collection", choices=["member", "committee", "all"], default="all")
    p.add_argument("--start-year", type=int, default=None)
    p.add_argument("--end-year", type=int, default=None)
    args = p.parse_args()

    sha = get_json(f"{API}/commits/{BRANCH}")["sha"]
    print(f"Repo {REPO} @ {sha[:10]}")

    files = list_remote_files(sha)
    if args.collection != "all":
        files = [f for f in files if f["collection"] == args.collection]
    if args.start_year:
        files = [f for f in files if f["year"] >= args.start_year]
    if args.end_year:
        files = [f for f in files if f["year"] <= args.end_year]

    todo = [f for f in files if not (f["local_path"].exists() and f["local_path"].stat().st_size == f["size"])]
    total_mb = sum(f["size"] for f in todo) / 1e6
    print(f"{len(files)} files selected, {len(files) - len(todo)} already complete, "
          f"{len(todo)} to download ({total_mb:,.0f} MB)")

    for i, f in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {f['collection']:9s} {f['repo_path']} ({f['size'] / 1e6:.1f} MB)", flush=True)
        download(f"{RAW}/{sha}/{f['repo_path']}", f["local_path"], f["size"])

    # Provenance manifest: one row per file currently on disk for this selection.
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    manifest = OUT_DIR / f"download_manifest_{args.collection}_{stamp}.csv"
    with open(manifest, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["collection", "repo_path", "local_path", "bytes", "commit_sha", "downloaded_utc"])
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for f in files:
            w.writerow([f["collection"], f["repo_path"], f["local_path"].relative_to(PROJECT_ROOT),
                        f["size"], sha, now])
    print(f"Done. Manifest: {manifest.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
