# JCBRN COE — CBRN Research & Development Database Pipeline

A pipeline that scrapes public CBRN research portals, ingests offline documents, deduplicates, synthesises, fact-checks, and writes a 29-column XLSX of CBRN R&D projects. Each run extends the most recent dated XLSX in `outputs/` — never overwrites.

Built during a NATO JCBRN Defence COE internship to replace what was originally scoped as two weeks of manual data collection.

> No API keys, scraped data, or generated outputs are committed to this repo. The pipeline runs entirely on locally-supplied sources.

Current dataset (run on local machine): ~290 projects, ~383 linked source documents, across 21 funders observed.

---

## 1. Problem

At my NATO JCBRN COE internship I was asked to build a database of CBRN research and development projects — who is funding what, where, when, how much. The supervisors said "tens of projects, two weeks, use whatever you can access." That budget assumes a person opening CORDIS, NATO STO, IAEA, DARPA, BARDA and so on, one page at a time, typing fields into a template.

There is much more publicly available CBRN R&D information than one analyst can process in two weeks. Two weeks was a limit on the person, not on the task.

## 2. Breakdown — what is hard, where AI helps

The task has three parts:

- **Discovery** — finding which projects exist.
- **Extraction** — pulling 29 fields per project out of sources in very different formats.
- **Structuring** — fitting them into the 29-column template with controlled vocabularies and foreign keys to a documents sheet.

AI is good at extraction and structuring. Reading text and reformatting it is what LLMs do.

Discovery is harder. Some portals publish cleanly (CORDIS does). Some publish in prose. Some block automated access. Some documents only exist as offline files. One strategy cannot cover all of that — I used three.

Two things AI cannot do on its own here. It cannot decide which source to trust — a press release is not a grant record, so I had to set the ranking myself. And it cannot get past access blocks. When a source blocks me, I mark the record incomplete rather than try to work around it.

## 3. What I created

A pipeline that discovers, extracts, and structures CBRN R&D projects into a cross-referenced spreadsheet.

```mermaid
flowchart LR
  subgraph SRC["Source layer  (raw_data/raw/, raw_data/ingested/)"]
    direction TB
    S1["18 structured scrapers<br/>CORDIS, NATO STO, OPCW,<br/>IAEA, BARDA, DARPA, ..."]
    S2["Tavily OSINT API<br/>(queries.csv)"]
    S3["Drop folder<br/>*.xlsx → Haiku 4.5 mapper"]
  end

  subgraph PIPE["Pipeline  (raw_data/{merged,rows,reports}/)"]
    direction LR
    P1["1. merge<br/>union-find:<br/>DOI / URL / fuzzy title"]
    P2["2. synth<br/>Haiku 4.5:<br/>one row per group"]
    P3["3. factcheck<br/>Haiku 4.5:<br/>row vs sources"]
    P4["4. safety_gate<br/>5 deterministic<br/>blocking checks"]
    P5["5. write<br/>append + renumber<br/>+ style + validate"]
    P1 --> P2 --> P3 --> P4 --> P5
  end

  S1 --> P1
  S2 --> P1
  S3 --> P1
  P5 --> OUT[("outputs/<br/>CBRN_..._&lt;stamp&gt;.xlsx")]
```

**Three source tiers**, all writing JSON to a staging folder:

- **Structured scrapers** — 18 Python scrapers, one per well-formed portal. No AI; they output JSON directly.
- **Tavily OSINT API** — for discovery and for sources where writing a bespoke scraper is not worth it.
- **Drop folder + AI ingestion** — for offline files and blocked pages. I drop .xlsx files in, Haiku 4.5 reads them. Records from this tier are labelled lower quality.

**Five-stage pipeline:**

1. **Merge** (deterministic Python) — union-find on DOI, URL, fuzzy title.
2. **Synthesise** (Haiku 4.5) — one canonical row per merge group, against the 29-column schema.
3. **Fact-check** (Haiku 4.5) — second pass, comparing each synthesised row against its sources, flagging issues to a sidecar.
4. **Safety gate** (deterministic Python) — blocks anything classified, anything personal, anything on a country blocklist.
5. **writer.py** (deterministic Python) — appends rows to the workbook.

The split between AI steps and rule-based steps is deliberate. The semantic work (rewriting heterogeneous text into a fixed schema, comparing meaning across sources) is what LLMs are good at. Merging and safety filtering need to be exact and auditable — wrong merges silently destroy records, and a hallucinated safety check is worse than no check at all.

### Sample output

Each project row carries 29 fields. Linked source documents live on a second sheet, joined by `Project_Record_ID`.

**Projects_Register** (8 of 29 columns shown)

| Record_ID | Project_Title | Acronym | Organisation | Programme | Project_Type | CBRN_Domain_Primary | Funding_Amount |
|---|---|---|---|---|---|---|---|
| PRJ-0001 | Build and Extend CBRN-E related Hazard-Assessment and Anomaly Detection Capabilities on Urban Environment | BEHOLDER | European Commission | Horizon Europe | Technology development | Multi-CBRN | 6,582,500 |

**Documents_Outputs** (joined to PRJ-0001)

| Doc_Record_ID | Project_Record_ID | Record_Type | Document_Type | Source_Organisation | URL |
|---|---|---|---|---|---|
| DOC-0001 | PRJ-0001 | Source document | Grant record | European Commission | https://cordis.europa.eu/project/id/101226039 |

<details>
<summary>Full row (all 29 fields, click to expand)</summary>

```
Record_ID:                      PRJ-0001
Project_Title:                  Build and Extend CBRN-E related Hazard-Assessment and Anomaly Detection Capabilities on Urban Environment.
Acronym:                        BEHOLDER
Organisation:                   European Commission
Programme:                      Horizon Europe
Subprogramme_or_Scheme:         Civil Security for Society
Project_Type:                   Technology development
Project_Summary:                BEHOLDER develops an integrated, cost-efficient platform for real-time detection, assessment, and response to CBRN-E threats in urban environments. The project combines IoT-enabled sensors, advanced AI anomaly detection, and integration with smart city infrastructure to address gaps in current CBRN-E detection systems. Real-world pilots in urban settings will validate the system's effectiveness and support wider market adoption.
Objective:                      To enable detection of CBRN-E threats in public spaces through IoTisation of sensor networks; improve vulnerability assessments for law enforcement; enhance modelling capabilities for resource planning; and foster market uptake through stakeholder engagement.
CBRN_Domain_Primary:            Multi-CBRN
CBRN_Domain_Secondary:          Enabling
Theme_1:                        Detection
Theme_2:                        AI / decision support
Supported_Capability_Primary:   CBRN detection and identification
Supported_Capability_Secondary: CBRN decision support and reachback
DOTMLPFI_Relevance:             M,T,I
Status:                         Ongoing
Start_Date:                     2025-06-01
End_Date:                       2028-05-31
Funding_Model:                  Grant
Funding_Amount:                 6,582,500
Lead_Organisation/Country:      Stichting Dutch Institute For Safe & Secure Spaces (Netherlands)
Other_Participants_Short:       —
Operational_Domain:             Civil protection
Classification_Level:           Public
Public_Visibility:              Yes
Website_or_Source_URL:          https://cordis.europa.eu/project/id/101226039
Last_Validated_Date:            2026-04-24
Notes:                          Funding amount taken directly from CORDIS record. CBRN-E scope mapped to Multi-CBRN as the closest available domain.
```

</details>

Full schema with controlled vocabularies in `config/CBRN_Database_Mapping.json`.

### What I left out

No UI. No change-detection — reruns deduplicate on URL/ID and add new projects, but budget or status changes on existing records are not picked up. No automated validation. No cross-checking when two sources disagree about funding amounts.

## 4. AI usage — tools, prompts, iterations

**Build vs. runtime.** Built in Claude Code with Opus 4.7. The pipeline runs on Haiku 4.5 via the API — cheaper at per-record scale.

**Tavily** for the OSINT layer. Not worth writing a general-purpose scraper from scratch when a working API exists.

**Prior experience.** I had built similar scraper + reranker infrastructure at the RENOMIA AI Hackathon earlier this year. Different domain, same shape. That is why the first working version came together in hours.

**Context files for the agent.** I kept three files Claude Code read and updated between sessions:

- `CLAUDE.md` — project brief, constraints, what done looks like.
- `STATUS.md` — where the pipeline currently is.
- `LESSONSLEARNED.md` — things I had already tried that did not work.

Without these, the agent kept re-proposing the same dead ends between sessions.

**What broke and got fixed.** First runs dropped fields from records — 29 columns are a lot, and Haiku would start correct and then lose some. Fix: pin the schema in the prompt, and validate each record against the template before handing it to the writer. Each fix was tested on a small subset before rerunning the whole pipeline.

## 5. Reflection — what does not work yet

- **No quality check.** I spot-checked records against sources; they look right. But spot-checking is not verification. An evaluator pass that samples records and compares them to their URLs would be the fix.
- **No change-detection.** Reruns add new projects but do not re-check old ones. A budget amendment or status change on an existing project will not be caught.
- **WAF-blocked sources are incomplete.** Several funding bodies block automated access. Those records stay partial. A human-in-the-loop queue is the obvious next step.
- **Classification field is inferred, not verified.** Today a document on a public portal is marked Public. That is a reasonable default but not a check.
- **Scheduling and orchestration not done.** A single-command launcher exists (`python run.py`), but scheduled, unattended re-runs that keep the database current are the next step.

The most useful next thing to build is the evaluator and change-detection, not more source coverage. A database that only grows drifts out of date in the records it already has.

---

## Quick start

```
cp .env.example .env             # set ANTHROPIC_API_KEY + TAVILY_API_KEY
pip install -r requirements.txt
python run.py                    # full pipeline (default)
```

Output lands in `outputs/CBRN_research_and_development_DB_<stamp>.xlsx`.

## Common flags

```
python run.py --dry-run                       # pre-flight + skip all stages
python run.py --only-sources opcw,cordis      # restrict scrape stage
python run.py --skip-sources nato_sto         # exclude one source
python run.py --no-safety-gate                # disable safety gate (debug only)
python run.py preflight                       # pre-flight checks only
python run.py smoketest                       # 6-bucket structural fresh-clone check (no API keys)
```

## Read more

- Operating manual — `CLAUDE.md`
- Build status / changelog — `STATUS.md` (empty scaffold — for future users to append run entries)
- Lessons learned — `LESSONSLEARNED.md` (empty scaffold — for future users to log non-obvious fixes)
- Canonical schema — `config/CBRN_Database_Mapping.json`

## Contact

Ondřej Zuna — ondrazuna@seznam.cz — +420 778 030 999
