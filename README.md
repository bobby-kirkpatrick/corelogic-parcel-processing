# CoreLogic Parcel Processing

A production-grade ArcPy pipeline that ingests CoreLogic county parcel shapefiles,
merges them into state-level feature classes, computes parcel acreage and normalised
mailing addresses, calculates government-land overlap percentages, and writes a
JSON manifest of all output layers.

---

## Prerequisites

| Requirement | Version |
|-------------|---------|
| ArcGIS Pro | 3.x (ships Python 3.9 and arcpy) |
| Python | 3.9+ (bundled with ArcGIS Pro) |
| pip packages | `python-dotenv`, `pyyaml` |

> **Note:** `arcpy` is bundled with ArcGIS Pro and cannot be installed via pip.
> All other dependencies are listed in `requirements.txt`.

---

## Setup

### 1. Install Python dependencies

Open the ArcGIS Pro Python command prompt (or any environment where `arcpy` is
available) and run:

```bash
pip install -r requirements.txt
```

### 2. Configure environment variables

Copy the example file and fill in your paths:

```bash
copy .env.example .env
```

Open `.env` and set the five variables:

| Variable | Description |
|----------|-------------|
| `RAW_DATA_LOCATION` | Directory containing the CoreLogic zipped county shapefiles |
| `DATA_WORKSPACE` | Output directory for geodatabases and working files |
| `PARCEL_MANIFEST` | Absolute path to the output manifest JSON file |
| `SDE_CONNECTION` | Absolute path to the ArcGIS `.sde` connection file |
| `ACTIVE_STATES` | Comma-separated state abbreviations to process (leave blank for all 50) |

Example `.env`:

```
RAW_DATA_LOCATION=D:\CoreLogic_Download\parcel
DATA_WORKSPACE=D:\CoreLogic_Download\processed_data
PARCEL_MANIFEST=D:\GIS Scripts\corelogic-parcel-processing\parcel_layer_file_manifest.json
SDE_CONNECTION=D:\bobby-workspace\BK_sandbox\PostgreSQL-gis.sde
ACTIVE_STATES=AR,KY
```

### 3. Verify the state registry

`config.yaml` ships with all 50 states pre-configured.  No edits are needed
unless the SDE feature dataset naming convention changes for a state.  Each
state entry looks like:

```yaml
AR:
  fips: "05"
  sde_name: Arkansas
```

The full government-land ArcPy path is assembled at runtime as:

```
{SDE_CONNECTION}\entgdb.sde.{sde_name}\entgdb.sde.{ABBR}_Government_Land
```

---

## Usage

```
python main.py [--states STATE [STATE ...]] [--dry-run] [--log-level LEVEL]
```

### Options

| Option | Description |
|--------|-------------|
| `--states AR KY TX` | Process only the listed states, overriding `ACTIVE_STATES` in `.env` |
| `--workers N` | Run up to N states concurrently (default: `1`). See [Parallel Processing](#parallel-processing) below. |
| `--dry-run` | Validate config and log every planned action without touching the filesystem or GIS layers |
| `--log-level` | `DEBUG` / `INFO` (default) / `WARNING` / `ERROR` |

### Examples

```bash
# Run all states configured in .env (sequential)
python main.py

# Run only two states
python main.py --states AR KY

# Run all configured states with 4 concurrent workers
python main.py --workers 4

# Run 6 specific states with 3 workers at a time
python main.py --workers 3 --states AR KY TX LA OK TN

# Preview what a full run would do for TX without changing anything
python main.py --dry-run --states TX

# Full debug output to console and log file
python main.py --log-level DEBUG

# Resume after a failure — completed states are skipped automatically
python main.py
```

---

## Checkpoint / Resume

After each completed step the pipeline writes to a checkpoint file:

```
{DATA_WORKSPACE}/parcel_checkpoint_{quarter}.json
```

Example checkpoint after a partial run:

```json
{
  "workspace_setup": true,
  "states": {
    "AR": {
      "extracted": true,
      "merged": true,
      "fields_added": true,
      "overlap_calculated": false
    },
    "KY": {
      "extracted": true,
      "merged": false
    }
  }
}
```

Re-running `python main.py` picks up exactly where the previous run stopped.
To restart a state from scratch, delete its entry from the checkpoint file.
To restart the entire run, delete the checkpoint file.

---

## Parallel Processing

Use `--workers N` to process multiple states concurrently and dramatically
reduce total runtime when many states are configured.

```bash
python main.py --workers 4
```

### How it works

| Stage | Concurrency model | Why |
|-------|-------------------|-----|
| Archive extraction | `ThreadPoolExecutor` (threads) | I/O-bound; no ArcPy dependency |
| Merge counties | `ProcessPoolExecutor` (processes) | ArcPy is not thread-safe |
| Add fields | `ProcessPoolExecutor` (processes) | ArcPy is not thread-safe |
| Govt overlap | `ProcessPoolExecutor` (processes) | ArcPy is not thread-safe |

Each GIS worker process is a fully independent Python interpreter with its
own ArcPy instance and its own ArcGIS Pro licence checkout.

### ArcGIS licence requirement

> **Important:** Running `--workers N` for GIS stages requires **N concurrent
> ArcGIS Pro licences** to be available.  If your site only has one floating
> licence, keep `--workers 1` (the default) or the extra worker processes will
> fail to check out a licence and their states will be skipped.

### Recommended settings

| Scenario | Recommended `--workers` |
|----------|-------------------------|
| Single ArcGIS licence | `1` (default) |
| 2 licences available | `2` |
| 4+ licences / large server | `3`–`4` |
| All 50 states | `4` (diminishing returns above this due to I/O contention) |

### Failure handling

* **Extraction**: if any state fails, a summary error is raised listing all
  failed states; the run stops before GIS work begins.
* **Merge / Fields**: per-state failures are logged as errors but do not stop
  other states.  Failed states are simply absent from the output dict and will
  not proceed to later stages.
* **Overlap**: all failures are collected; a single `GISProcessingError` is
  raised at the end listing every failed state.

Checkpoint files are written under a lock, so concurrent workers never
corrupt the checkpoint even if they complete at the same moment.

---

## Output

For each processed state the pipeline produces:

```
{DATA_WORKSPACE}/
└── corelogic_parcels_{quarter}/
    ├── AR_parcels_Q2_2026.gdb/
    │   └── AR_parcels          ← merged state feature class
    ├── KY_parcels_Q2_2026.gdb/
    │   └── KY_parcels
    └── ...
```

The parcel manifest JSON maps each state to its feature class path:

```json
{
  "AR": "D:\\...\\corelogic_parcels_Q2_2026\\AR_parcels_Q2_2026.gdb\\AR_parcels",
  "KY": "D:\\...\\corelogic_parcels_Q2_2026\\KY_parcels_Q2_2026.gdb\\KY_parcels"
}
```

### Fields added to every state feature class

| Field | Type | Description |
|-------|------|-------------|
| `gh_parcel_acres` | DOUBLE | Parcel area in acres (computed from geometry) |
| `mail_addr` | TEXT (50) | Normalised mailing address (concatenated and whitespace-collapsed) |
| `MAIL_ZIP` | TEXT | ZIP code truncated to 5 characters |
| `overlap_perc` | DOUBLE | Percentage of parcel area covered by government land (0–100) |
| `gh_govt` | TEXT (10) | Government land flag |
| `unit_nm` | TEXT (150) | Government unit name |
| `gh_govtype` | TEXT (150) | Government land type |

---

## Data Flow

```
.env + config.yaml
       │
       ▼
 config_manager.load_config()
       │
       ▼
 ProcessingContext (shared state)
       │
       ├─▶ WorkspaceManager.setup()
       │       Creates: corelogic_parcels_{quarter}/, temp/, state GDBs
       │
       ├─▶ CountyExtractor.extract()
       │       Matches archives by FIPS → unpacks to temp/{STATE}_temp/
       │
       ├─▶ ParcelProcessor.merge_counties()
       │       arcpy.Merge → {STATE}_parcels in state GDB
       │       Removes temp/{STATE}_temp/ on success
       │
       ├─▶ ParcelProcessor.add_fields()
       │       AddFields + CalculateFields (acres, mail address, zip)
       │
       ├─▶ ParcelProcessor.calc_govt_overlap()
       │       Dissolve govt land → Intersect → Dissolve intx →
       │       Calculate overlap % → UpdateCursor → Delete intermediates
       │
       └─▶ ManifestWriter.update()
               Scans GDBs → writes parcel_layer_file_manifest.json
```

---

## Project Structure

```
corelogic-parcel-processing/
├── main.py                # Entry point, CLI argument parsing, pipeline orchestration
├── config_manager.py      # Load .env + config.yaml, validate, build config dict
├── context.py             # ProcessingContext dataclass — shared pipeline state
├── workspace_manager.py   # Create output folders and File Geodatabases
├── extractor.py           # Unpack county archives to temp staging folders
├── gis_processor.py       # ArcPy operations: merge, field calc, govt overlap
├── manifest_writer.py     # Write the parcel layer JSON manifest
├── checkpoint.py          # Per-state, per-step resume-on-failure checkpoint
├── constants.py           # Field definitions (FieldDefinition) and name constants
├── field_definition.py    # FieldDefinition dataclass for ArcPy field descriptors
├── exceptions.py          # Domain exception hierarchy
├── config.yaml            # State registry: all 50 states with FIPS + SDE names
├── .env.example           # Template for required environment variables
├── requirements.txt       # pip dependencies (python-dotenv, pyyaml)
└── parcel_layer_file_manifest.json  # Output manifest (updated each run)
```

---

## Logging

Every run appends to `parcel_processing.log` in the working directory and
mirrors output to the console.  Log format:

```
2026-04-23 14:02:11,503 [INFO] workspace_manager: Parcel folder created: D:\...\corelogic_parcels_Q2_2026
2026-04-23 14:02:14,821 [INFO] extractor: AR: extracted 75 county archive(s)
2026-04-23 14:18:44,102 [INFO] gis_processor: AR: overlap complete (987.3s)
```

To increase verbosity: `python main.py --log-level DEBUG`.
