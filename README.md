# Valencia Non-Recurring Events Page

Weekly GitHub Action. Scrapes ~60 sources, tags events, and rebuilds a
static page of the next 14 days, hosted via GitHub Pages from this repo's
`docs/` folder. No paid AI/API usage anywhere (an optional free-tier LLM
assists a handful of prose-heavy sources — see below).

## How it works
1. `src/sources.yaml` — one entry per source (name, URL, category).
2. `src/scraper.py` — per source, tries in order: JSON-LD `Event` schema,
   RSS/Atom feed, `.ics` calendar link, then a generic HTML heuristic
   (date-regex + nearest heading/link), plus a few dedicated strategies
   for specific sources (Meetup's location-wide event discovery via a
   headless browser, UPV's agenda markup, valencia.es's embedded JSON).
   Whichever succeeds first wins.
3. `src/classifier.py` — keyword rules tag events (music, art, talk,
   startup, etc.) and drop anything phrased as recurring/weekly.
4. `src/digest.py` — filters to the next 14 days, builds the page (a
   month calendar plus a date-sorted event list), and stamps it with a
   "last updated" time — the page only regenerates weekly, so it always
   shows the *full* current 14-day window, not just what's new.
5. `main.py` writes the result to `docs/index.html`, which GitHub Pages
   serves directly — the Action commits it back to the repo each run.

## Setup
1. Push this repo to GitHub.
2. In the repo's **Settings → Pages**, set Source to "Deploy from a
   branch", branch `main`, folder `/docs`. (One-time step.)
3. Optional: add a `GROQ_API_KEY` repo secret (see below) for LLM-assisted
   sources.
4. Enable Actions. It runs Mondays 07:00 UTC, or trigger manually via
   "Run workflow". The page will be live at
   `https://<your-username>.github.io/<repo-name>/`.

## Dated events vs. "Ongoing now"
Events come in two kinds, and the page shows them separately:
- **Dated events** (a concert, a talk, an opening night) are listed by day
  and appear in the month calendar.
- **Ongoing exhibitions** (an exhibition open for weeks or months) go in an
  **Ongoing now** section *above* the dated list, grouped by venue, with a
  badge like "Until 5 Apr '27" or "Opens 20 Dec". They stay out of the
  calendar so one long show doesn't fill every day.

A source marks an event as ongoing by adding `ongoing: True` and an
`end_date`. Page JavaScript hides days and exhibitions that have already
ended, so the page stays correct between the weekly rebuilds.

## Dedicated parsers (`src/parsers.py`)
Sources whose pages the generic heuristic can't read get a small dedicated
parser, selected in `sources.yaml` with `parser: <name>`:

| parser | source | notes |
|---|---|---|
| `ivam_exhibitions`, `ivam_activities` | IVAM | exhibitions -> ongoing; activities -> dated, with start time from the "Horario" line |
| `bancaja_exhibitions` | Fundación Bancaja | `/exposiciones/` plus the homepage activity grid |
| `consorci_exhibitions` | Consorci de Museus | `only_venues` keeps e.g. Centre del Carme |
| `uv_agenda` | Universitat de València | month view; separates one-off events, exhibitions and internal notices |
| `radiocity_agenda` | Radio City | one page per dated show |
| `discoruta_clubs` | Discoruta | `venues:` is an allowlist of club slugs |
| `xceed_club` | any club on Xceed (Miniclub) | renders the page with Chromium |
| `ceei_agenda` | CEEI València | includes the province-wide events list |

Other per-source options in `sources.yaml`: `keep_repeats: true` keeps a
title that repeats on several days (clubs, venues with a run of shows),
where normally a repeated title is treated as a recurring event and dropped.
Spanish/Catalan/Valencian date ranges ("del 15 al 20 de marzo", "6 de gener
de 2027") are parsed by `src/dates_es.py`.

## Known gaps
- **One-off NGO/professional events** (a demonstration, a single talk by an
  association) usually exist only as social-media posts or PDFs, and there
  is no page to scrape. Add the organiser as a source if it has an agenda.
- **Blocked sites**: Time Out Valencia and CaixaForum answer 403 to scripts.
- The generic HTML heuristic can still mis-read dates on unusual pages. Run
  with `DEBUG=1` and check the sampled title/date pairs before trusting a
  new source.
- Consulates and some institutes have no usable web agenda.

## Local test
```
pip install -r requirements.txt
playwright install chromium   # needed once, for JS-rendered sources (Meetup)
DRY_RUN=1 python src/main.py
```
`DRY_RUN=1` writes to `digest_preview.html` in the repo root instead of
`docs/index.html`, so local runs never touch the live page. Without it,
`python src/main.py` writes directly to `docs/index.html` — same as the
real deployment.

If Chromium fails to launch with a `libnspr4.so` (or similar) error, your
environment is missing its system libraries. Normally `playwright install
--with-deps chromium` installs these via sudo, but if you don't have root
locally, run `scripts/setup_playwright_libs.sh` instead — it downloads and
extracts the same packages into `.playwright-libs/` without installing them
system-wide. `scraper.py` picks this up automatically; no environment
variables to set by hand.

Optional: set `GROQ_API_KEY` (in a local `.env` file, or exported) to enable
LLM-assisted date extraction for prose-heavy guide-article sources (Visit
Valencia, Valenciabonita, Valencia Secreta) and the public-only check on UPV
events — free tier at https://console.groq.com, no card required. Without
it, those sources fall back to the generic heuristic, which is unreliable
for them (the real date is only in body prose).

Groq retires models from time to time. The model defaults to
`openai/gpt-oss-20b` and can be changed without code edits by setting
`GROQ_MODEL` (env var locally; in GitHub, a repo *variable* under Settings → Secrets and variables → Actions → Variables). If every LLM
call suddenly fails with `404 ... model_not_found`, pick a current model
from `https://api.groq.com/openai/v1/models`.
