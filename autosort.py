#!/usr/bin/env python3
"""Watch a folder, ask Jev what each item is, and file it accordingly."""
import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

log = logging.getLogger("autosort")

API_URL = "https://api.typesafe.ai/v1/systemone"
ACTIONS = {"move", "copy", "hardlink", "symlink", "delete", "leave"}
TEMP_SUFFIXES = (".part", ".partial", ".crdownload", ".tmp", ".download", ".!qb", ".!ut")
MAX_LISTED_FILES = 25


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("watch_dir", "/watch")
    cfg.setdefault("interval", 30)
    cfg.setdefault("settle_seconds", 10)
    cfg.setdefault("confidence_threshold", 0.6)
    cfg.setdefault("model", "jev-latest")
    cfg.setdefault("instructions", "What kind of media or document is this item?")
    cfg.setdefault("fallback", {"action": "leave"})
    cats = cfg.get("categories")
    if not cats:
        raise ValueError("config: 'categories' must define at least one category")
    for name, c in list(cats.items()) + [("fallback", cfg["fallback"])]:
        c.setdefault("action", "move")
        if c["action"] not in ACTIONS:
            raise ValueError(f"config: {name}.action must be one of {sorted(ACTIONS)}")
        if c["action"] not in ("delete", "leave") and not c.get("destination"):
            raise ValueError(f"config: {name} needs a 'destination' for action '{c['action']}'")
    return cfg


def is_ignored(p: Path):
    return p.name.startswith(".") or p.name.lower().endswith(TEMP_SUFFIXES)


def last_modified(p: Path):
    """Newest mtime of the item (recursing into directories)."""
    newest = p.stat().st_mtime
    if p.is_dir():
        for root, _, files in os.walk(p):
            for f in files:
                try:
                    newest = max(newest, os.stat(os.path.join(root, f)).st_mtime)
                except OSError:
                    pass
    return newest


def has_temp_files(p: Path):
    if not p.is_dir():
        return False
    return any(f.lower().endswith(TEMP_SUFFIXES) for _, _, fs in os.walk(p) for f in fs)


def describe(p: Path):
    """The 'state' Jev sees: names and sizes only, never file contents."""
    if p.is_file():
        return {"type": "file", "name": p.name, "extension": p.suffix.lower(), "size_mb": round(p.stat().st_size / 1e6, 1)}
    files = []
    for root, _, fs in os.walk(p):
        for f in fs:
            files.append(os.path.relpath(os.path.join(root, f), p))
    files.sort()
    return {"type": "folder", "name": p.name, "file_count": len(files), "files": files[:MAX_LISTED_FILES]}


def classify(cfg, api_key, state):
    criteria = {name: c.get("description") for name, c in cfg["categories"].items()}
    body = {
        "model": cfg["model"],
        "state": state,
        "questions": {"kind": {"type": "choice", "instructions": cfg["instructions"], "criteria": criteria}},
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            ans = json.load(r)["answers"]["kind"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Jev API {e.code}: {e.read().decode(errors='replace')[:300]}") from e
    return ans["choice"], ans["confidence"]


def unique_dest(dest: Path):
    if not dest.exists() and not dest.is_symlink():
        return dest
    stem, suffix = (dest.name, "") if dest.is_dir() else (dest.stem, dest.suffix)
    i = 1
    while True:
        cand = dest.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists():
            return cand
        i += 1


def hardlink_tree(src: Path, dst: Path):
    if src.is_file():
        os.link(src, dst)
        return
    for root, dirs, files in os.walk(src):
        target = dst / Path(root).relative_to(src)
        target.mkdir(parents=True, exist_ok=True)
        for f in files:
            os.link(os.path.join(root, f), target / f)


def apply(cfg_cat, src: Path, dry_run):
    action = cfg_cat["action"]
    if action == "leave":
        return None
    if action == "delete":
        log.info("  delete %s", src)
        if not dry_run:
            shutil.rmtree(src) if src.is_dir() else src.unlink()
        return None
    dest_dir = Path(cfg_cat["destination"])
    dest = unique_dest(dest_dir / src.name)
    log.info("  %s -> %s", action, dest)
    if dry_run:
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    if action == "move":
        shutil.move(str(src), str(dest))
    elif action == "copy":
        shutil.copytree(src, dest) if src.is_dir() else shutil.copy2(src, dest)
    elif action == "hardlink":
        hardlink_tree(src, dest)
    elif action == "symlink":
        os.symlink(src, dest)
    return dest


def run_hook(cfg_cat, category, src, dest, conf):
    cmd = cfg_cat.get("command")
    if not cmd:
        return
    env = {
        **os.environ,
        "AUTOSORT_CATEGORY": category,
        "AUTOSORT_NAME": src.name,
        "AUTOSORT_SOURCE": str(src),
        "AUTOSORT_DEST": str(dest or ""),
        "AUTOSORT_CONFIDENCE": f"{conf:.2f}",
    }
    r = subprocess.run(cmd, shell=True, env=env, capture_output=True, text=True)
    if r.stdout.strip():
        log.info("  command: %s", r.stdout.strip()[:500])
    if r.returncode:
        log.warning("  command failed (%s): %s", r.returncode, r.stderr.strip()[:300])


def process(cfg, api_key, p: Path, dry_run):
    state = describe(p)
    choice, conf = classify(cfg, api_key, state)
    log.info("%s -> %s (confidence %.2f)", p.name, choice, conf)
    if conf < cfg["confidence_threshold"]:
        log.info("  below threshold %.2f, using fallback", cfg["confidence_threshold"])
        choice, cat = "fallback", cfg["fallback"]
    else:
        cat = cfg["categories"][choice]
    dest = apply(cat, p, dry_run)
    if not dry_run:
        run_hook(cat, choice, p, dest, conf)


def scan(cfg, api_key, dry_run, seen_unsure):
    watch = Path(cfg["watch_dir"])
    now = time.time()
    for p in sorted(watch.iterdir()):
        if is_ignored(p) or p.is_symlink():
            continue
        # items the fallback left in place are only retried when they change
        try:
            mtime = last_modified(p)
        except OSError:
            continue
        if now - mtime < cfg["settle_seconds"] or has_temp_files(p):
            continue
        if seen_unsure.get(p) == mtime:
            continue
        try:
            process(cfg, api_key, p, dry_run)
        except Exception as e:  # keep the loop alive; item is retried next cycle
            log.error("%s: %s", p.name, e)
            continue
        if p.exists():
            seen_unsure[p] = mtime


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-c", "--config", default=os.environ.get("AUTOSORT_CONFIG", "/config/config.yml"))
    ap.add_argument("--once", action="store_true", help="scan once and exit")
    ap.add_argument("--dry-run", action="store_true", help="classify and log, but do not touch any files")
    args = ap.parse_args()

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    api_key = os.environ.get("TYPESAFE_API_KEY")
    if not api_key:
        sys.exit("TYPESAFE_API_KEY is not set (get one at https://console.typesafe.ai/keys)")
    cfg = load_config(args.config)
    if not Path(cfg["watch_dir"]).is_dir():
        sys.exit(f"watch_dir does not exist: {cfg['watch_dir']}")

    log.info("watching %s every %ss%s", cfg["watch_dir"], cfg["interval"], " (dry run)" if args.dry_run else "")
    seen_unsure = {}
    while True:
        scan(cfg, api_key, args.dry_run, seen_unsure)
        if args.once:
            break
        time.sleep(cfg["interval"])


if __name__ == "__main__":
    main()
