---
name: source-careers
description: Watch employer careers pages that aren't on a board API we fetch (custom sites, Avature, in-house pages) with plain HTTP - JSON-LD first, embedded ATS boards routed to the registry, otherwise a diff of job links whose new pages go to posting-extractor. Use when an Elastic Match fetcher or agent needs a custom careers page's openings, or when adding or debugging a watched page. Don't load it unless a pipeline step or the owner names this source.
disable-model-invocation: true
---

# Source: careers-page watcher (plain HTTP, one request per unchanged page)

**Status:** probe 2026-12-09 (`spikes/careers_probe.py`, output `spikes/results/careers_probe.json`). 14 Vancouver employer pages, one page request each (plus robots.txt, plus one job page for each link-diff page), 3 s apart per host:

| Verdict | Pages | Employers |
|---|---|---|
| JSON-LD on the page | 0 | - |
| Embedded known ATS | 0 | (Kardium links Dayforce, which `board_of` doesn't know yet) |
| Link diff works | 2 | Electronic Arts (Avature), Shopify |
| Nothing in server HTML (client-rendered) | 5 | Microsoft (Eightfold), Epic Games, Dapper Labs, Kardium, East Side Games |
| Blocked | 5 | 403: Clio, SAP, Relic. Challenge: Indochino. robots.txt Disallow: TELUS search |
| Bad URL / error | 2 | Amazon (404, wrong URL), lululemon (HTTP error) |

Neither link-diff site has JSON-LD on its job pages, so every new relevant link goes to posting-extractor. Live run 2026-12-09 (tech-vancouver, scratch DB): 46 links seen, 36 dropped on anchor text by the role rule, 10 saved for extraction, 14 requests. A rerun with no changes cost 4 requests (2 robots.txt + 2 pages).

## How to run it
- Pages are registry rows: `boards.ats = "careers"`, `board_key` = normalized URL (host + path + sorted query). Watcher state is in the `careers_pages` table (full URL, page hash, seen job links, ETag/Last-Modified, block).
- Add a page: `python -m elastic_match.registry add URL --careers --company NAME` (pinned). The curated list is `config/careers_pages.toml` and `python -m elastic_match.registry seed-careers` loads it. If the URL is a Greenhouse/Lever/Ashby/Workday/... board, `add` registers the ATS board instead. That's correct: put it there, not here.
- Fetch: `python -m elastic_match.fetch careers --profile P`. `since` is ignored. The page hash plus conditional GET make polls incremental.

## Access method (per watched page)
1. robots.txt for the host (once per run; 4xx = allow all, 5xx/unreachable = disallow). Then GET the page with `If-None-Match`/`If-Modified-Since`. **304 or same signal hash** → refresh `last_seen_at` on its known posts and stop (1 request).
2. **JSON-LD:** every schema.org `JobPosting` (`@graph`, lists, `ld&#x2B;json` spelling), and any `ItemList` URLs, which become job links. Expired `validThrough` posts are skipped.
3. **Embedded ATS:** every URL in the page (hrefs, iframe/script src, raw JSON) goes through `registry.board_of`. Greenhouse `embed/job_board/js?for=` and `api.lever.co`/`api.ashbyhq.com` URLs are rewritten first. Each board is upserted into the registry (`discovered_from = careers`, pinned like the page). Links into an ATS with a **passed fetcher** (sources.toml) are left to that source. Links into ATSs we don't fetch (SmartRecruiters, Workable, Workday until it passes, ...) are treated like the employer's own links.
4. **Link diff:** job-looking links (paths like `/jobs/…`, `/careers/…/<id or slug-with-hyphens>`, `?gh_jid=`, minus category, team, benefits and pagination links). Only links not seen last poll are processed. If the anchor text reads as a title and fails the role rule, the link is dropped without a request (decision 8). Otherwise the job page is fetched once (at most `MAX_DETAILS` = 25 per page per poll; the rest are deferred to the next poll). A JobPosting JSON-LD there makes a post. Otherwise the trimmed text (no nav/header/footer/scripts, ≤ 20k chars) is saved with `db.save_raw_page` and counted in `needs_extraction`.
5. The include rule runs on every post with a title and a location (JSON-LD `applicantLocationRequirements` joins the location string for remote posts). Posts missing either go to needs_extraction, never dropped.

## Blocks (bot checks go to the owner)
403, 429 or a challenge page (title "Just a moment…", "Attention Required", captcha; Cloudflare `cf_chl_opt`, PerimeterX, Incapsula, DataDome markers) stops **that host** for the run. The page gets `careers_pages.blocked_at` and is skipped on later runs until the owner re-adds it with `registry add URL --careers`. The run raises Blocked only when every polled page was blocked. Never retry harder, change headers, or use a browser to get past a block. Cloudflare's passive `/cdn-cgi/challenge-platform/scripts/` beacon on a normal page is not a block.

## Fields
Link-diff posts are stored with `company` (from the registry), `url`, `apply_url`, `board_key` and `extra.link_text`. The title stays null until posting-extractor reads the page (truthfulness). JSON-LD posts carry title, company (`hiringOrganization`), locations (`extra.locations`), `workplace = remote` for TELECOMMUTE, `extra.remote_countries`, `posted_at`, the description HTML, `baseSalary` → comp fields, and `extra.valid_through`.

## Gotchas
- **Client-rendered pages yield nothing** (method `none` in `careers_pages`). Look for the ATS behind them (the network tab in the owner's Chrome) and add that board to the registry. Otherwise they wait for a browser fetcher. Don't seed them.
- Only the first page of a paginated list is watched. Pagination links are excluded on purpose. If the employer's site supports a location or team filter in its URL, seed the filtered URL (configuration, not code), and verify it first.
- Anchor-text prefiltering trusts link text. Generic text ("View job", "Apply") always gets fetched.
- A page whose job links don't match the generic patterns reads as `none`. Check `careers_pages.method` after the first poll.
- Shopify's anchors carry the location ("…Remote - Americas"), but it's not parsed. Location comes from extraction.

Code: `elastic_match/sources/careers.py`; tests `tests/test_careers.py` (fixtures `tests/fixtures/careers_*.html`); probe `spikes/careers_probe.py`.
