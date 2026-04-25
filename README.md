# JCBRN COE — CBRN Research & Development Database Pipeline

End-to-end curation pipeline that scrapes, ingests, dedupes, synthesises,
fact-checks, and writes a canonical 29-column XLSX of CBRN research projects.
Each run extends the most recent dated XLSX in `outputs/` — never overwrites.

## Quick start

```bash
cp .env.example .env             # set ANTHROPIC_API_KEY + TAVILY_API_KEY
pip install -r requirements.txt
python run.py                    # full pipeline (default)
```

Output lands in `outputs/CBRN_research_and_development_DB_<stamp>.xlsx`.

## Common flags

```bash
python run.py --dry-run                       # pre-flight + skip all stages
python run.py --only-sources opcw,cordis      # restrict scrape stage
python run.py --skip-sources nato_sto         # exclude one source
python run.py --no-safety-gate                # disable safety gate (debug only)
python run.py preflight                       # pre-flight checks only
python run.py smoketest                       # 6-bucket structural fresh-clone check (no API keys)
```

## Read more

- **Operating manual** — [`CLAUDE.md`](CLAUDE.md)
- **Build status / changelog** — [`STATUS.md`](STATUS.md) *(empty scaffold — for future users to append run entries)*
- **Lessons learned** — [`LESSONSLEARNED.md`](LESSONSLEARNED.md) *(empty scaffold — for future users to log non-obvious fixes)*
- **Canonical schema** — [`config/CBRN_Database_Mapping.json`](config/CBRN_Database_Mapping.json)
