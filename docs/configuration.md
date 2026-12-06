# Configuration reference

All settings live in one YAML file (`config.yml`, or the path in `AUTOSORT_CONFIG`). Paths are paths **inside the container**. Ready-made files are in [`examples/`](../examples).

- [How an item is processed](#how-an-item-is-processed)
- [Top-level settings](#top-level-settings)
- [Categories](#categories)
- [`then`: the second step](#then-the-second-step)
  - [Methods](#methods)
  - [Seasons](#seasons)
  - [The LLM step](#the-llm-step)
  - [Nesting levels](#nesting-levels)
- [Logging](#logging)
- [Environment variables](#environment-variables)
- [Privacy and cost](#privacy-and-cost)
- [Safety](#safety)
- [Troubleshooting](#troubleshooting)
- [Limits](#limits)

## How an item is processed

```
/watch/The.Bear.S03E07.1080p.mkv
   │
   ├─ Step 1  Jev picks the category ............ "show"  (confidence 0.97)
   │
   ├─ Step 2  (only if the category has `then`) pick the subfolder
   │            1. local   name matches an existing folder?  ─ yes → The Bear (2022)
   │            2. jev     Jev picks among existing folders       (only if 1 found nothing)
   │            3. llm     an LLM picks or names a folder (only if 2 found nothing)
   │            then, if `seasons` is on: Season 03 inside it
   │
   └─ Action  move / copy / hardlink / symlink  →  /data/shows/The Bear (2022)/Season 03/
                then the optional `command` runs
```

The steps stop at the first one that finds a folder, so most items never reach the paid ones. The item is moved **once**, straight to its final place.

## Top-level settings

| Key | Default | Meaning |
|---|---|---|
| `watch_dir` | `/watch` | Folder to scan. Top-level files **and folders** are each one item. |
| `interval` | `30` | Seconds between scans. |
| `settle_seconds` | `10` | Skip items modified more recently than this (still being copied). Items with `.part`, `.crdownload`, `.!qb`... are always skipped. |
| `confidence_threshold` | `0.6` | Step 1: below this, the item uses `fallback`. |
| `model` | `jev-latest` | Jev model. Pin e.g. `jev-1.14.0` so behaviour doesn't shift on upgrades. |
| `instructions` | generic | The question Jev answers in step 1. |
| `categories` | required | See below. |
| `max_then_depth` | `10` | Most `then` levels one category may nest (1 to 15). Checked when the config loads. |
| `logging` | console only, `INFO` | Log file, JSON output, decision journal. See [Logging](#logging). |
| `fallback` | `action: leave` | Same fields as a category (except `then`). Used for low-confidence items. |

## Categories

Each key under `categories` is one possible answer of step 1.

| Field | Default | Meaning |
|---|---|---|
| `description` | none | Tells Jev what the category means. Better descriptions, better results. |
| `action` | `move` | `move`, `copy`, `hardlink`, `symlink`, `delete`, `leave`. |
| `destination` | none | Target folder, created if missing. Required unless `delete`/`leave`. |
| `then` | none | The [second step](#then-the-second-step). Needs an action that places the item. |
| `command` | none | Shell command run after the item is placed. Env vars: `AUTOSORT_CATEGORY`, `AUTOSORT_NAME`, `AUTOSORT_SOURCE`, `AUTOSORT_DEST` (the **final** path, including subfolders), `AUTOSORT_CONFIDENCE`. |

Name collisions never overwrite: `ep.mkv` becomes `ep (1).mkv`.

## `then`: the second step

Add `then:` to a category to choose a **subfolder of its `destination`**. Without `then`, nothing changes.

```yaml
show:
  action: move
  destination: /data/shows
  then:
    method: auto
    seasons: create
    create_missing: true
    confidence_threshold: 0.8
    instructions: "Which show is this episode from?"
    season_format: "Season {n:02d}"
    llm:
      model: gpt-4o-mini
      confidence_threshold: 0.8
```

| Key | Default | Meaning |
|---|---|---|
| `method` | `auto` | Which steps may run: `auto` (local, then jev, then llm if `llm.model` is set), or exactly one of `local`, `jev`, `llm`. |
| `seasons` | `false` | `false`: stay in the show folder. `existing`: use a matching `Season N` folder if there is one. `create` (or `true`): also create it when missing. See [Seasons](#seasons). |
| `season_format` | `Season {n:02d}` | Name for a new season folder when the show has no season folder to copy the style from. `{n}` is the season number. |
| `create_missing` | `false` | Allow creating a folder for a show that has none. Only the `llm` step can name it, so this needs `method: auto` or `llm`. |
| `confidence_threshold` | `0.8` | The `jev` step must be at least this sure. |
| `instructions` | "Which existing folder does this item belong in? For TV episodes, folders are named after the show." | The question given to the `jev` and `llm` steps. Change it for non-TV categories. |
| `llm` | see below | Settings for the `llm` step. A nested level inherits its parent's. |
| `then` | none | A further level, applied inside the folder this one chose. See [Nesting levels](#nesting-levels). |

If no step finds a folder, the item goes directly in `destination`, as it would without `then`. If a step errors (network, bad key), it logs a warning and the next step is tried.

### Methods

| Method | Cost | Sends data out | What it handles |
|---|---|---|---|
| `local` | free | no | Names that contain the show's title: `The.Bear.S03E07.1080p.mkv` → `The Bear (2022)`. Ignores year suffixes, quality tags, `[group]` prefixes. Tolerates typos in titles of 8+ characters (`Severence`). Titles under 8 characters must match exactly, so `Bones` never lands in `Bone`. If two folders match equally (`Doctor Who (1963)` and `(2005)`), a year in the item name decides, otherwise the step passes. |
| `jev` | one Jev call | folder names + item name | Names that don't resemble the folder: `Shingeki.no.Kyojin.S04E01` → `Attack on Titan`. Jev may answer "none of these". Up to 254 folders. |
| `llm` | one LLM call | folder names + item name | Everything above, plus deciding that the show is **new** and naming its folder. |

Use `method: jev` or `llm` for categories that aren't TV shows: `local` only understands show titles.

### Seasons

With `seasons` on, once a show folder is found the season is read from the item name (`S03E07`, `3x07`) and:

1. a matching folder in the show folder is used, whatever its style: `Season 3`, `Season 03`, `S03`, `Saison 3`, `Staffel 3`;
2. otherwise, with `seasons: create`, a new folder is created **in the style of the show's existing season folders** (`Season 1`, `Season 2` → `Season 3`; `S01` → `S02`). If the show has no season folder yet, `season_format` is used;
3. a show folder that has episodes directly inside it and no season folders is considered flat and left flat;
4. names with no season and episode number (anime `Title - 05`, season packs `Show.S03.1080p`) go in the show folder itself.

### The LLM step

The last resort of `auto`. It is the only step that can decide a show is new and create its folder.

It talks to any **OpenAI-compatible** chat API (OpenAI, OpenRouter, Ollama, LM Studio, a LiteLLM proxy, Anthropic's compatibility endpoint...). The server and key come from the environment, the model from the config:

```sh
# .env
LLM_API_KEY=sk-...
LLM_ENDPOINT=https://api.openai.com/v1      # optional, this is the default
```

```yaml
then:
  method: auto
  create_missing: true
  llm:
    model: gpt-4o-mini           # required: a model your LLM_ENDPOINT serves
    confidence_threshold: 0.7    # default
```

| Setting | Where | Default | Meaning |
|---|---|---|---|
| `LLM_API_KEY` | environment | none | Sent as `Authorization: Bearer ...`. Never read from the config file. Use any non-empty value for a server that doesn't check it. |
| `LLM_ENDPOINT` | environment | `https://api.openai.com/v1` | Base URL. `/chat/completions` is appended (a URL already ending in it is used as is). |
| `llm.model` | config | none | Model name sent to the endpoint. **Setting it is what turns the llm step on** in `auto`; it is required with `create_missing` or `method: llm`. A small, cheap model is enough: the task is easy. |
| `llm.confidence_threshold` | config | `0.7` | The model reports its own confidence; below this, nothing is chosen and nothing is created. |

Examples of `LLM_ENDPOINT`:

| Service | `LLM_ENDPOINT` |
|---|---|
| OpenAI | `https://api.openai.com/v1` |
| Anthropic (Claude) | `https://api.anthropic.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Ollama on the same compose network | `http://ollama:11434/v1` |

The endpoint must support chat completions. The model is asked to answer with only a JSON object; a reply wrapped in a code fence or a sentence is still understood.

The model sees the item name, extension, size (or the file list for folders) and the names of the existing folders. It answers an existing folder, a new folder name (only if `create_missing: true`), or neither. It is told to copy the naming style of your folders (`Title (Year)`), and to leave the year out when unsure.

If `LLM_API_KEY` is not set, the `llm` step is disabled with a warning and `auto` continues without it (so nothing gets created). With `method: llm` the program refuses to start.

### Nesting levels

A `then` can contain another `then`. Each level picks a subfolder of the folder the previous level chose, with its own method, instructions and thresholds:

```yaml
document:
  destination: /data/documents
  then:                                  # level 1: /data/documents/<year>
    method: jev
    instructions: "Which year folder?"
    then:                                # level 2: /data/documents/<year>/<type>
      method: jev
      instructions: "Invoice, contract or tax document?"
```

`inv-march-2025.pdf` ends in `/data/documents/2025/Invoices/`.

- **Order inside a level:** pick the folder, then apply `seasons` (if on), then run the nested `then` inside the result.
- **A level that finds nothing stops the walk.** The item stays in the deepest folder reached; deeper levels are not tried.
- **Inheritance:** a nested level inherits only its parent's `llm` settings (so the model is written once). `method`, `instructions`, `create_missing`, `seasons` and the thresholds are not inherited: each level states what it needs, and `create_missing` is never switched on implicitly.
- **Limit:** `max_then_depth` (top level of the file, default 10, at most 15) caps the nesting. A deeper config is rejected at startup, and the error names the level (`document.then.then.method ...`).
- **Cost:** each level is evaluated on its own: `local` is free, `jev` and `llm` are one call each. A two-level config with `method: jev` costs up to three Jev calls per item (category, level 1, level 2). Use `method: local` or `auto` where names are enough.
- **New folders:** a folder created at one level starts empty, so deeper levels have nothing to match there and only an `llm` level with `create_missing: true` can continue the tree.

See [`examples/07-nested-levels.yml`](../examples/07-nested-levels.yml).

## Logging

Logs always go to the console (so `docker compose logs -f` works). Two optional files can be added, both rotated so they never grow without bound.

```yaml
logging:
  level: INFO                  # DEBUG | INFO | WARNING | ERROR
  format: text                 # text | json
  file: /logs/autosort.log     # optional: also write the log here
  journal: /logs/journal.jsonl # optional: one JSON line per sorted item
  max_size_mb: 5               # rotate each file at this size
  backups: 3                   # rotated files kept (autosort.log.1 ... .3); 0 keeps none
```

| Key | Default | Meaning |
|---|---|---|
| `level` | `INFO` | Verbosity. The `LOG_LEVEL` environment variable, when set, overrides it. `DEBUG` also shows items skipped by a scan (still being written, or left in place and unchanged since the last scan). |
| `format` | `text` | `text`: `2026-12-06 16:14:20,749 INFO ...`. `json`: one object per line with `time`, `level`, `msg` (and `exc` for errors), for Loki, Vector, `jq`... Applies to the console and the log file. |
| `file` | none | Path of a rotating log file (same content as the console). Parent folders are created. |
| `journal` | none | Path of the [decision journal](#the-decision-journal). Always JSON lines, whatever `format` says. |
| `max_size_mb` | `5` | Size at which `file` and `journal` rotate. |
| `backups` | `3` | How many rotated copies to keep of each. |

If a file can't be created (read-only mount, bad path), the program refuses to start rather than silently logging nothing. In Docker, mount a writable folder for it (`- ./logs:/logs` in the compose file); `/config` is usually read-only.

### The decision journal

The log tells the story of a run. The journal answers *"where did this file go, and why?"*: one line per item, written when it has been handled (or failed).

```json
{"time": "2026-12-06T16:14:20+0000", "item": "The.Bear.S03E07.mkv", "source": "/watch/The.Bear.S03E07.mkv", "dry_run": false, "category": "show", "confidence": 0.97, "action": "move", "dest": "/data/shows/The Bear (2022)/Season 03/The.Bear.S03E07.mkv", "subfolder": "The Bear (2022)/Season 03"}
```

| Field | Meaning |
|---|---|
| `time`, `item`, `source` | When, the item's name and its original path. |
| `dry_run` | `true` when run with `--dry-run`: the destination is what *would* have happened. |
| `category` | The category used. `fallback` when confidence was below the threshold. |
| `guessed` | Only with `fallback`: the category Jev would have picked. |
| `confidence` | Jev's confidence for step 1. |
| `action`, `dest` | What was done and the final path. No `dest` for `leave`/`delete`. |
| `subfolder` | The part of `dest` chosen by `then` (relative to the category's `destination`). Absent if the item went straight in. |
| `error` | Present instead of a result when the item failed (for example the Jev API was down); it is retried on the next scan. |

Fields that don't apply are left out. Examples:

```sh
# everything that went to the fallback
jq -c 'select(.category=="fallback") | {item, guessed, confidence}' /logs/journal.jsonl
# failures
jq -c 'select(.error)' /logs/journal.jsonl
```

## Environment variables

| Variable | Meaning |
|---|---|
| `TYPESAFE_API_KEY` | **Required.** Jev. |
| `LLM_API_KEY` | Key for the LLM step. |
| `LLM_ENDPOINT` | Base URL of an OpenAI-compatible API (default `https://api.openai.com/v1`). |
| `AUTOSORT_CONFIG` | Config path (default `/config/config.yml`). |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Overrides `logging.level`. |

Put keys in the `.env` file next to `docker-compose.yml` and pass them in the compose `environment:` section. Never put them in `config.yml`.

## Privacy and cost

- **Jev** and the **LLM** only see names, extensions, sizes, file lists of folders, and the names of your existing subfolders. Never file contents.
- `local` runs on your machine and sends nothing.
- With `auto`, cost is: 1 Jev call per item, plus 1 more when no folder name matches locally, plus 1 LLM call when Jev finds nothing either. In a library where most episodes belong to known shows, nearly all items cost only the first call.
- `--dry-run` still makes these calls (so you can see the decisions) but never touches a file or creates a folder.

## Safety

- File names are untrusted input. The LLM is told to ignore instructions in them, and its answer is **validated in code**: an existing-folder answer must match a real folder, and a new folder name must be a single plain name (no `/`, `\`, `..`, hidden names, control characters, or more than 120 characters; `: * ? " < > |` are removed). It can never write outside `destination`.
- Nothing is ever overwritten.
- Unsure answers end up in `destination` (not in a wrong or made-up folder).

Try a new config with:

```sh
docker compose run --rm autosort --once --dry-run
```

and read the log: each decision is shown (`local: matched folder ...`, `llm answer: ...`, `move -> ...`).

## Troubleshooting

| Log line | Meaning |
|---|---|
| `level 1: no subfolder found, stopping in /data/shows` | No step matched at that level. Add the folder yourself, or enable `create_missing`. The number is the nesting level. |
| `jev folder choice: (none of these)` | Jev decided it's a different show. |
| `llm answer: ... (confidence 0.40)` | Below `llm.confidence_threshold`; nothing was created. |
| `llm named a folder that does not exist` | The model invented a folder; ignored. |
| `show: LLM_API_KEY is not set, the llm step is disabled` | The key isn't reaching the container. Check `.env` and the compose `environment:` section. |
| `llm step failed: LLM API 401` | Wrong key or endpoint for that step; the next step was tried. |

## Limits

- A **folder** item (e.g. `The.Bear.S03E02.1080p/` with an mkv and an nfo) is moved as a whole into the show/season folder.
- Season packs and whole-show folders are not unpacked or renamed.
- Existing folders are never renamed or merged. Two folders for the same show (`The Bear` and `The Bear (2022)`) will both match, and the item is then left to Jev/the LLM to decide.
- Season detection reads `SxxEyy` and `NxYY`. Absolute anime numbering (`- 105`) has no season, so it goes in the show folder.
