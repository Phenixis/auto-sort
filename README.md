# auto-sort

Watches a folder and asks [Jev](https://docs.typesafe.ai/introduction) (TypeSafe AI's System One model) what each new item is: a movie, a TV show, a document, or whatever categories you define. It then files the item according to rules you set per category.

```
/watch/Dune.Part.Two.2024.1080p.mkv      ->  movie     ->  /data/movies
/watch/The.Bear.S03E01.720p.mkv          ->  show      ->  /data/shows
/watch/invoice-march.pdf                 ->  document  ->  /data/documents
/watch/asdf123.bin   (low confidence)     ->  fallback  ->  /data/unsorted
```

Jev only sees the item's **name, extension, size** and (for folders) the list of file names inside. File contents are never sent. Each decision comes back with a calibrated confidence. Anything below your threshold goes to a fallback instead of being guessed.

## Quick start (Docker)

1. **Get a Jev API key** at <https://console.typesafe.ai/keys>.

2. **Create a folder** with your config and compose file:

   ```sh
   mkdir auto-sort && cd auto-sort
   curl -O https://raw.githubusercontent.com/Phenixis/auto-sort/main/docker-compose.yml
   curl -o config.yml https://raw.githubusercontent.com/Phenixis/auto-sort/main/config.example.yml
   echo "TYPESAFE_API_KEY=your-key-here" > .env
   ```

   The key goes in the `.env` file next to `docker-compose.yml`. Compose reads it automatically and passes it to the container. Never put it in `config.yml` or commit `.env` (it's already in `.gitignore`).

3. **Edit `docker-compose.yml`**: set the host paths on the left side of each volume (your inbox and your destination folders).

4. **Try it without touching files**, then run for real:

   ```sh
   docker compose run --rm autosort --once --dry-run   # logs what it would do
   docker compose up -d
   docker compose logs -f
   ```

Without compose:

```sh
docker run -d --restart unless-stopped \
  -e TYPESAFE_API_KEY=... \
  -v $PWD/config.yml:/config/config.yml:ro \
  -v /path/to/inbox:/watch \
  -v /path/to/movies:/data/movies \
  -v /path/to/shows:/data/shows \
  -v /path/to/documents:/data/documents \
  -v /path/to/unsorted:/data/unsorted \
  ghcr.io/phenixis/auto-sort:latest
```

> If the inbox and a destination are separate mounts, a `move` becomes a copy + delete. To keep moves instant, mount a common parent (e.g. `/media:/data`) and point `watch_dir` and destinations inside it. The same applies to `hardlink`, which requires the same filesystem.

## Configuration

Everything lives in `config.yml` (see [`config.example.yml`](config.example.yml)). Paths are *inside the container*.

| Key | Default | Meaning |
|---|---|---|
| `watch_dir` | `/watch` | Folder to scan. Top-level files **and folders** are each treated as one item. |
| `interval` | `30` | Seconds between scans. |
| `settle_seconds` | `10` | Skip items modified more recently than this (still being copied or downloaded). Items containing `.part`, `.crdownload`, `.!qb` etc. are always skipped. |
| `confidence_threshold` | `0.6` | Below this, the item uses `fallback`. |
| `model` | `jev-latest` | Pin e.g. `jev-1.14.0` if you tune the threshold and don't want behaviour to shift on upgrades. |
| `instructions` | (sensible default) | The question Jev answers. |
| `categories` | movie / show / document | Your categories (below). |
| `fallback` | move to `/data/unsorted` | Same fields as a category, used for low-confidence items. |

### Categories

Each key under `categories` is one possible answer. Add as many as you like (up to 255):

```yaml
categories:
  anime:
    description: Japanese animated series, often with fansub group tags like [SubsPlease]
    action: move
    destination: /data/anime
    command: curl -s -X POST "http://jellyfin:8096/Library/Refresh?api_key=XXX"
```

| Field | Meaning |
|---|---|
| `description` | Tells Jev what the category means. Better descriptions mean better results. |
| `action` | `move`, `copy`, `hardlink`, `symlink`, `delete`, or `leave` (do nothing). |
| `destination` | Target folder. Required unless the action is `delete` or `leave`. Created if missing. |
| `then` | Optional second step that picks a subfolder (show folder, season folder). See below. |
| `command` | Optional shell command run after the action (see below). |

### Second step: show and season folders

By default every item lands directly in its category's `destination`. Add `then:` to also pick a **subfolder** of it:

```yaml
show:
  action: move
  destination: /data/shows
  then:
    method: auto          # local name match -> Jev -> LLM
    seasons: create       # file into "Season N", creating it if needed
    create_missing: true  # let the LLM create a folder for a brand new show
```

`The.Bear.S03E07.1080p.mkv` then goes to `/data/shows/The Bear (2022)/Season 03/`. A show with no folder yet gets one created by the LLM step, if you enable it.

`then` can be nested to go deeper (e.g. `documents/2025/Invoices`), up to `max_then_depth` levels.

Full reference: [docs/configuration.md](docs/configuration.md). Ready-made configs: [`examples/`](examples).

### Custom commands

`command` runs once per item, after the action succeeds, and works with every action. Use `action: leave` if you want your command to be the only thing that happens, e.g. to run your own `mv`/`rsync`/`ffmpeg` pipeline. It runs inside the container (`sh`, `bash` and `curl` are available), with these environment variables:

| Variable | Value |
|---|---|
| `AUTOSORT_CATEGORY` | Chosen category (`fallback` if confidence was too low) |
| `AUTOSORT_NAME` | File or folder name |
| `AUTOSORT_SOURCE` | Original path |
| `AUTOSORT_DEST` | New path (empty for `leave` and `delete`) |
| `AUTOSORT_CONFIDENCE` | Jev's confidence, 0 to 1 |

```yaml
show:
  description: A TV series episode or season
  action: move
  destination: /data/shows
  command: |
    curl -s -d "New show: $AUTOSORT_NAME" https://ntfy.sh/my-topic
    curl -s -X POST "http://jellyfin:8096/Library/Refresh?api_key=XXX"
```

Output is logged and failures show up as warnings; they don't stop the sorter. Only tools inside the image can be called. For anything else, call a service over HTTP, or build your own image `FROM ghcr.io/phenixis/auto-sort`. Commands are skipped in `--dry-run`.

Name collisions never overwrite: `movie.mkv` becomes `movie (1).mkv`.

`delete` is permanent. Start with `--dry-run` before using it.

### Environment variables

| Variable | Meaning |
|---|---|
| `TYPESAFE_API_KEY` | **Required.** |
| `LLM_API_KEY`, `LLM_ENDPOINT` | Only for the optional LLM step of `then`: key and base URL of an OpenAI-compatible API (see [docs](docs/configuration.md#the-llm-step)). |
| `AUTOSORT_CONFIG` | Config path (default `/config/config.yml`). |
| `LOG_LEVEL` | `INFO` (default), `DEBUG`, `WARNING` or `ERROR`. Overrides `logging.level`. |

## Logging

Logs go to the console. Add a `logging:` block to also write a rotating log file (text or JSON) and a journal with one JSON line per sorted item (category, confidence, destination, errors). See [docs/configuration.md#logging](docs/configuration.md#logging).

## Publishing your own image

The included GitHub Actions workflow builds a multi-arch (amd64 + arm64) image and pushes it to GitHub Container Registry on every push to `main` (tag `latest`) and every `v*` tag (e.g. `v1.0.0`):

1. Push this repo to GitHub.
2. The workflow publishes `ghcr.io/<your-user>/auto-sort`. Nothing to configure, as it uses the built-in `GITHUB_TOKEN`.
3. In GitHub, open the package settings and set visibility to **Public** if you want to pull it without logging in.

To build locally instead: `docker build -t auto-sort .`

## Running without Docker

```sh
pip install pyyaml
export TYPESAFE_API_KEY=...
python autosort.py -c config.yml            # add --once or --dry-run as needed
python -m unittest discover -s tests        # run the tests
```

## Notes

- Items the fallback leaves in place (`action: leave`) are only re-classified if they change, so you won't pay for repeated API calls.
- API errors are logged and the item is retried on the next scan.
- Jev API docs: <https://docs.typesafe.ai/introduction>.
