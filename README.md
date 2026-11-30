# congress-committee-scraper

Full press release history of U.S. congressional committees (House, Senate, Joint),
collected politely on GitHub Actions.

Part of a research project on political connections and corporate finance
(Heather Chen, UBC Sauder). Built on Derek Willis's
[python-statement](https://github.com/dwillis/python-statement) scrapers and
[congress-press](https://github.com/dwillis/congress-press) collection code (MIT).

## Why

`dwillis/congress-press` collects committee press releases daily, but its committee
data is a recent snapshot (mostly 2025-2026). This repo runs the deep backfill:
every listing page of all 84 committee press pages (45 committees), then the full text.

## Layout

| Path | Content |
|---|---|
| `codes/01_download_congress_press_20261129.py` | Downloads the author's committee snapshot (used to reuse text) |
| `codes/02_scrape_committees_20261129.py` | The scraper: `test`, `listings`, `text`, `status` |
| `.github/workflows/scrape_committees.yml` | Runs script 02 on GitHub's servers |
| `data/raw_data/congress press/committee/` | Author's snapshot (script 01) |
| `data/raw_data/congress press/committee_scraped/YYYY/YYYY-MM.jsonl` | Scraped releases, one JSON record per line |
| `data/raw_data/congress press/committee_scraped/_meta/listing_progress.json` | Status of each press page |
| `codes/logs/` | Run logs |

Record format follows congress-press: `url, title, date, date_source, source, domain,
scraper, member (null), committee {thomas_id, name, chamber, side, party, party_basis},
text, collected_at, updated_at`.

## Politeness

One request at a time; 3-4.5 s between requests; robots.txt obeyed; on HTTP 429/503
wait 2 minutes and retry once; on 403 skip the site; stop after 3 blocked press pages
in a row; runs never overlap.

## License

MIT. Clipped code from congress-press is marked in the script with file and line references.
