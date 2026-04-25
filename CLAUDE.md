# CLAUDE.md — Operating Manual

This repository is an OSINT → AI → XLSX pipeline that populates the
**JCBRN COE CBRN Project Database**.

## What this project does

A Python pipeline that:

**Source layer — three tiers, all writing raw JSON to `raw_data/raw/`:**

1. **Scrapes** public CBRN-related research project pages from 18 sources
   (NATO STO, NATO DIANA, EDA, CORDIS/Horizon Europe, rescEU, OPCW, IAEA,
   AMED, TNO, BARDA, DSTL, ARPA-H, DGA, DARPA, JPEO-CBRND, Fraunhofer INT,
   DRDC, DSTG).
2. **Discovers** long-tail references via the Tavily OSINT search API,
   driven by an operator-curated query list at
   `sources/tavily_api/queries.csv`.
3. **Ingests** operator-supplied XLSX files dropped into
   `sources/drop_folder/` and AI-maps them onto the canonical schema.

**Pipeline — 5 stages over the merged source pool:**

4. **Merges** + de-duplicates every record into canonical project groups.
5. **Synthesises** one schema-valid row per group via Claude.
6. **Fact-checks** each row in a second Claude pass (review sidecar on flag).
7. **Safety-gates** each row through five deterministic blocking checks.
8. **Writes** rows into the most recent dated XLSX in `outputs/`,
   renumbering, annotating run metadata, styling, and validating.

## Repository layout

```
JCBRN_defence_COE/
├── CLAUDE.md, STATUS.md, LESSONSLEARNED.md, README.md
├── .env, .env.example, .gitignore
├── requirements.txt
├── run.py                         # entry point — `python run.py [--flags]`
├── sources/
│   ├── scrapers/                  # 18 scrapers + 3 helpers + REGISTRY
│   │   └── seeds/                 # CSV seed lists for seed-driven scrapers
│   ├── tavily_api/                # Tavily client + queries.csv (source tier)
│   └── drop_folder/               # operator XLSX ingest (Haiku mapper)
├── config/
│   ├── CBRN_Database_Mapping.json       # 29-column schema (source of truth)
│   └── bias_country_blocklist.json
├── raw_data/                      # per-run staging (wiped at start of each run)
├── src/
│   ├── __init__.py, __main__.py   # version + CLI
│   ├── pipeline.py                # orchestrator
│   ├── paths.py                   # repo-relative path constants
│   ├── preflight.py, budget.py, retry.py, run_id.py
│   ├── claude.py                  # Claude API client
│   ├── discover.py                # Source layer — Tavily OSINT search
│   ├── merge.py                   # Stage 1 — deterministic union-find
│   ├── synth.py                   # Stage 2 — Haiku synthesis
│   ├── factcheck.py               # Stage 3 — Haiku fact-check
│   ├── safety_gate.py             # Stage 4 — deterministic gate
│   └── writer.py                  # Stage 5 — append + renumber + annotate + style + validate
└── outputs/
    ├── CBRN_research_and_development_DB_<stamp>.xlsx
    └── original_CBRN_research_and_development_DB.xlsx       # template fallback
```

## Authoritative inputs (do not modify without explicit user request)

- `config/CBRN_Database_Mapping.json` — the source of truth for column
  semantics, tiers, lookups, and agent workflow rules.
- `outputs/original_CBRN_research_and_development_DB.xlsx` — the template
  fallback. Treat as read-only; the pipeline always copies the most
  recent dated XLSX (or this template on a fresh start) before writing.

## How to run

```bash
pip install -r requirements.txt

# Fresh-clone smoke test ladder — escalating coverage, no API spend.
python run.py smoketest          # 6-bucket structural check (no .env needed)
cp .env.example .env             # set ANTHROPIC_API_KEY + TAVILY_API_KEY
python run.py preflight          # 5-gate environment + IO check
python run.py --dry-run          # walk every stage as a stub

# Full runs.
python run.py                    # full pipeline (default)
python run.py --only-sources cordis,opcw   # restrict scrape stage
python run.py --skip-sources nato_sto      # exclude one source
python run.py --no-safety-gate   # disable safety gate (debug only)
```

## Pipeline stages

```
Source layer:   scrape  →  discover  →  ingest_drop
Pipeline:       merge   →  synth  →  factcheck  →  safety_gate  →  write
```

Each stage reads from `raw_data/` and writes to `raw_data/<subdir>/`.
The whole `raw_data/` tree is wiped at the start of every run.

## Operating rules for Claude

- **Read `config/CBRN_Database_Mapping.json` before writing any code that
  touches schema/columns.** It is self-describing and contains the
  validation rules.
- **Never write to the original template.** The writer always copies the
  most recent dated XLSX (or the template on first run) before
  appending; the original is treated as read-only.
- **Mandatory (blue) columns must never be blank.** Both the AI prompt
  and the writer validator enforce this.
- **One row per project** in `Projects_Register`; **at least one**
  corresponding row in `Documents_Outputs` with
  `Record_Type='Source document'`.
- Use lookup-list values **verbatim** (case-sensitive). If the AI is
  unsure, it picks the closest valid value and adds a note in `Notes`.
- Set `Last_Validated_Date = today` on every row written.
- Update `STATUS.md` after each non-trivial change and
  `LESSONSLEARNED.md` whenever a non-obvious fix is made.

## Secrets

- `ANTHROPIC_API_KEY` (required) — read from env, never hard-coded.
- `TAVILY_API_KEY` (required) — read from env, never hard-coded.
- All API keys live in `.env`, which is git-ignored.

## Exit codes

- `0`   run OK
- `20`  pre-flight failed
- `30`  source-fetch halt (retry-then-halt budget exhausted)
- `40`  budget exceeded
- `50`  unexpected internal error
