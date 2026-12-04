#!/usr/bin/env python3
"""clipdex — AI-powered footage search index for filmmakers.

Index your entire footage library with Ollama vision models.
Search with natural language across all your clips.

Usage:
    clipdex index <path> [--model MODEL] [--hosts HOSTS] [--interval SECS] [--force]
    clipdex search <query> [--limit N] [--json] [--model MODEL] [--host HOST]
    clipdex list [--path PATH] [--tags TAG] [--json]
    clipdex info <file>
    clipdex stats
    clipdex reindex <file_or_id>
    clipdex export [--format FORMAT] [--output FILE]
    clipdex config [--db PATH] [--model MODEL] [--hosts HOSTS]

Zero dependencies beyond Python stdlib + ffmpeg + Ollama.
"""

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

__version__ = "0.2.0"

VIDEO_EXTS = {
    ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".mxf",
    ".mpg", ".mpeg", ".wmv", ".flv", ".ts", ".mts", ".m2ts",
    ".3gp", ".ogv", ".r3d", ".braw", ".ari", ".dng",
}

DEFAULT_MODEL = "llama3.2-vision"
DEFAULT_DB = os.path.expanduser("~/.clipdex/index.db")
DEFAULT_HOSTS = "http://localhost:11434"
KEYFRAME_INTERVAL = 30  # seconds between keyframes
MAX_WORKERS = 4


# ── Database ──────────────────────────────────────────────────────────────────

def get_db(db_path=None):
    db_path = db_path or _load_config().get("db", DEFAULT_DB)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            path TEXT UNIQUE NOT NULL,
            filename TEXT NOT NULL,
            size INTEGER,
            duration REAL,
            width INTEGER,
            height INTEGER,
            codec TEXT,
            fps REAL,
            hash TEXT,
            indexed_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS frames (
            id INTEGER PRIMARY KEY,
            file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            timestamp REAL NOT NULL,
            description TEXT,
            tags TEXT,  -- JSON array
            shot_type TEXT,
            mood TEXT,
            model TEXT,
            host TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(file_id, timestamp)
        );
        CREATE INDEX IF NOT EXISTS idx_frames_file ON frames(file_id);
        CREATE INDEX IF NOT EXISTS idx_frames_desc ON frames(description);
        CREATE INDEX IF NOT EXISTS idx_files_path ON files(path);
    """)
    return conn


# ── Config ────────────────────────────────────────────────────────────────────

CONFIG_PATH = os.path.expanduser("~/.clipdex/config.json")

def _load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            return json.load(f)
    return {}

def _save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


# ── FFmpeg helpers ────────────────────────────────────────────────────────────

def get_video_metadata(filepath):
    """Extract video metadata using ffprobe."""
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", filepath],
            capture_output=True, text=True, timeout=30
        )
        data = json.loads(result.stdout)
        video_stream = next(
            (s for s in data.get("streams", []) if s.get("codec_type") == "video"),
            {}
        )
        fmt = data.get("format", {})
        return {
            "duration": float(fmt.get("duration", 0)),
            "size": int(fmt.get("size", 0)),
            "width": int(video_stream.get("width", 0)),
            "height": int(video_stream.get("height", 0)),
            "codec": video_stream.get("codec_name", "unknown"),
            "fps": _parse_fps(video_stream.get("r_frame_rate", "0/1")),
        }
    except Exception as e:
        print(f"  ⚠ ffprobe failed: {e}", file=sys.stderr)
        return None


def _parse_fps(rate_str):
    try:
        num, den = rate_str.split("/")
        return round(int(num) / int(den), 2) if int(den) else 0
    except (ValueError, ZeroDivisionError):
        return 0


def extract_keyframes(filepath, interval, tmpdir):
    """Extract keyframes at regular intervals. Returns list of (timestamp, image_path)."""
    meta = get_video_metadata(filepath)
    if not meta or meta["duration"] <= 0:
        return [], None

    duration = meta["duration"]
    timestamps = []
    t = 0
    while t < duration:
        timestamps.append(t)
        t += interval
    # Always grab the last quarter if we haven't
    if duration - timestamps[-1] > interval * 0.5:
        timestamps.append(duration - 1)

    frames = []
    for ts in timestamps:
        outpath = os.path.join(tmpdir, f"frame_{ts:.1f}.jpg")
        try:
            subprocess.run(
                ["ffmpeg", "-ss", str(ts), "-i", filepath,
                 "-vframes", "1", "-q:v", "2", "-y", outpath],
                capture_output=True, timeout=30
            )
            if os.path.exists(outpath) and os.path.getsize(outpath) > 0:
                frames.append((ts, outpath))
        except Exception:
            continue

    return frames, meta


def file_hash(filepath, chunk_size=65536):
    """Fast partial hash for change detection."""
    h = hashlib.blake2b(digest_size=16)
    size = os.path.getsize(filepath)
    h.update(str(size).encode())
    with open(filepath, "rb") as f:
        h.update(f.read(chunk_size))
        if size > chunk_size * 2:
            f.seek(size // 2)
            h.update(f.read(chunk_size))
        if size > chunk_size:
            f.seek(-chunk_size, 2)
            h.update(f.read(chunk_size))
    return h.hexdigest()


# ── Ollama vision ─────────────────────────────────────────────────────────────

FRAME_PROMPT = """Analyze this film frame. Provide a concise JSON response:
{
  "description": "One sentence describing the visual content, subjects, action, and setting",
  "tags": ["tag1", "tag2", "tag3"],
  "shot_type": "wide|medium|close-up|extreme-close-up|aerial|pov|over-shoulder|insert|establishing",
  "mood": "one or two words for the emotional tone"
}
Respond ONLY with valid JSON. No markdown, no explanation."""


def describe_frame(image_path, model, host):
    """Send a frame to Ollama vision model and get structured description."""
    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode()

    payload = json.dumps({
        "model": model,
        "prompt": FRAME_PROMPT,
        "images": [img_b64],
        "stream": False,
        "options": {"temperature": 0.1, "num_predict": 256},
    }).encode()

    url = urllib.parse.urlparse(host)
    try:
        if url.scheme == "https":
            conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=120)
        else:
            conn = http.client.HTTPConnection(url.hostname, url.port or 11434, timeout=120)
        conn.request("POST", "/api/generate", body=payload,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            return None
        data = json.loads(resp.read().decode())
        return _parse_vision_response(data.get("response", ""))
    except Exception as e:
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _parse_vision_response(text):
    """Extract JSON from model response, handling markdown fences."""
    text = text.strip()
    # Strip markdown code fences
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("vision response is not a JSON object")
        tags = parsed.get("tags", [])
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        elif not isinstance(tags, list):
            tags = []
        return {
            "description": str(parsed.get("description", "")),
            "tags": [str(t) for t in tags],
            "shot_type": str(parsed.get("shot_type", "")),
            "mood": str(parsed.get("mood", "")),
        }
    except (json.JSONDecodeError, ValueError):
        # Fallback: use raw text as description
        return {
            "description": text[:500],
            "tags": [],
            "shot_type": "",
            "mood": "",
        }


# ── Fleet-aware host selection ────────────────────────────────────────────────

class HostPool:
    """Round-robin host pool with health checking."""

    def __init__(self, hosts_str):
        self.hosts = [h.strip() for h in hosts_str.split(",") if h.strip()]
        self.healthy = list(self.hosts)
        self.lock = threading.Lock()
        self._idx = 0
        self._check_health()

    def _check_health(self):
        healthy = []
        for host in self.hosts:
            try:
                url = urllib.parse.urlparse(host)
                conn = http.client.HTTPConnection(url.hostname, url.port or 11434, timeout=5)
                conn.request("GET", "/api/tags")
                resp = conn.getresponse()
                if resp.status == 200:
                    healthy.append(host)
                conn.close()
            except Exception:
                pass
        with self.lock:
            self.healthy = healthy if healthy else self.hosts[:1]

    def next(self):
        with self.lock:
            if not self.healthy:
                return self.hosts[0]
            host = self.healthy[self._idx % len(self.healthy)]
            self._idx += 1
            return host

    def count(self):
        with self.lock:
            return len(self.healthy)


# ── Index command ─────────────────────────────────────────────────────────────

def cmd_index(args):
    target = os.path.abspath(args.path)
    if not os.path.exists(target):
        print(f"Error: path not found: {target}", file=sys.stderr)
        return 1

    cfg = _load_config()
    model = args.model or cfg.get("model", DEFAULT_MODEL)
    hosts_str = args.hosts or cfg.get("hosts", DEFAULT_HOSTS)
    interval = args.interval or cfg.get("interval", KEYFRAME_INTERVAL)
    force = args.force

    pool = HostPool(hosts_str)
    print(f"clipdex v{__version__}")
    print(f"  Model:  {model}")
    print(f"  Hosts:  {pool.count()} node(s) healthy")
    print(f"  Interval: {interval}s between keyframes")
    print()

    # Discover video files
    videos = []
    if os.path.isfile(target):
        if Path(target).suffix.lower() in VIDEO_EXTS:
            videos.append(target)
    else:
        for root, _, files in os.walk(target):
            for f in files:
                if Path(f).suffix.lower() in VIDEO_EXTS:
                    videos.append(os.path.join(root, f))
    videos.sort()

    if not videos:
        print("No video files found.")
        return 0

    print(f"Found {len(videos)} video file(s)")
    print()

    conn = get_db()
    indexed = 0
    skipped = 0
    errors = 0

    for i, vpath in enumerate(videos, 1):
        fname = os.path.basename(vpath)
        print(f"[{i}/{len(videos)}] {fname}")

        # Check if already indexed
        existing = conn.execute("SELECT id, hash FROM files WHERE path = ?", (vpath,)).fetchone()
        fhash = file_hash(vpath)

        if existing and not force:
            if existing["hash"] == fhash:
                print(f"  ✓ Already indexed (use --force to reindex)")
                skipped += 1
                continue
            else:
                print(f"  ↻ File changed, reindexing...")
                conn.execute("DELETE FROM frames WHERE file_id = ?", (existing["id"],))
                conn.execute("DELETE FROM files WHERE id = ?", (existing["id"],))
                conn.commit()

        with tempfile.TemporaryDirectory() as tmpdir:
            # Extract keyframes
            print(f"  Extracting keyframes...")
            frames, meta = extract_keyframes(vpath, interval, tmpdir)
            if not frames or not meta:
                print(f"  ✗ Failed to extract frames")
                errors += 1
                continue

            # Insert file record
            conn.execute(
                """INSERT OR REPLACE INTO files (path, filename, size, duration, width, height, codec, fps, hash)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (vpath, fname, meta["size"], meta["duration"], meta["width"],
                 meta["height"], meta["codec"], meta["fps"], fhash)
            )
            conn.commit()
            file_id = conn.execute("SELECT id FROM files WHERE path = ?", (vpath,)).fetchone()["id"]

            # Describe frames with Ollama vision
            dur_str = _format_duration(meta["duration"])
            print(f"  {len(frames)} frames from {dur_str} of footage")

            def process_frame(frame_data):
                ts, img_path = frame_data
                host = pool.next()
                result = describe_frame(img_path, model, host)
                return ts, result, host

            completed = 0
            workers = min(MAX_WORKERS, pool.count() * 2)
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(process_frame, f): f for f in frames}
                for future in as_completed(futures):
                    ts, result, host = future.result()
                    completed += 1
                    if result:
                        conn.execute(
                            """INSERT OR REPLACE INTO frames
                               (file_id, timestamp, description, tags, shot_type, mood, model, host)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                            (file_id, ts, result["description"],
                             json.dumps(result["tags"]), result["shot_type"],
                             result["mood"], model, host)
                        )
                        ts_str = _format_duration(ts)
                        desc_short = result["description"][:60]
                        print(f"  [{completed}/{len(frames)}] {ts_str} — {desc_short}...")
                    else:
                        print(f"  [{completed}/{len(frames)}] {_format_duration(ts)} — ✗ vision failed")

            conn.commit()
            indexed += 1
            print()

    print(f"Done: {indexed} indexed, {skipped} skipped, {errors} errors")
    total_frames = conn.execute("SELECT COUNT(*) as c FROM frames").fetchone()["c"]
    total_files = conn.execute("SELECT COUNT(*) as c FROM files").fetchone()["c"]
    print(f"Library: {total_files} files, {total_frames} frames indexed")
    conn.close()
    return 0


# ── Search command ────────────────────────────────────────────────────────────

def cmd_search(args):
    query = args.query
    limit = args.limit or 20
    cfg = _load_config()
    conn = get_db()

    # Phase 1: SQLite text search (fast, no API call)
    keywords = query.lower().split()
    conditions = []
    params = []
    for kw in keywords:
        conditions.append("(LOWER(f.description) LIKE ? OR LOWER(f.tags) LIKE ? OR LOWER(f.shot_type) LIKE ? OR LOWER(f.mood) LIKE ?)")
        params.extend([f"%{kw}%"] * 4)

    where = " AND ".join(conditions)
    sql = f"""
        SELECT f.id, f.timestamp, f.description, f.tags, f.shot_type, f.mood,
               v.path, v.filename, v.duration
        FROM frames f
        JOIN files v ON f.file_id = v.id
        WHERE {where}
        ORDER BY v.filename, f.timestamp
        LIMIT ?
    """
    params.append(limit)
    results = conn.execute(sql, params).fetchall()

    if not results:
        # Phase 2: If text search fails, try semantic search via Ollama
        if not args.no_ai:
            results = _semantic_search(conn, query, limit, cfg, args)

    if not results:
        print(f"No results for: {query}")
        return 0

    if args.json:
        rows = [dict(r) for r in results]
        print(json.dumps(rows, indent=2))
    else:
        print(f"Found {len(results)} result(s) for: {query}\n")
        for r in results:
            ts_str = _format_duration(r["timestamp"])
            print(f"  {r['filename']}  @{ts_str}")
            print(f"    {r['description']}")
            tags = json.loads(r["tags"]) if r["tags"] else []
            if tags:
                print(f"    Tags: {', '.join(tags)}")
            if r["shot_type"]:
                print(f"    Shot: {r['shot_type']}  Mood: {r['mood']}")
            print(f"    → ffplay -ss {r['timestamp']:.1f} \"{r['path']}\"")
            print()

    conn.close()
    return 0


def _semantic_search(conn, query, limit, cfg, args):
    """Use Ollama to re-rank descriptions by semantic similarity."""
    model = args.model or cfg.get("search_model", cfg.get("model", "llama3.2"))
    host = args.host or cfg.get("hosts", DEFAULT_HOSTS).split(",")[0].strip()

    # Get all frame descriptions
    all_frames = conn.execute("""
        SELECT f.id, f.timestamp, f.description, f.tags, f.shot_type, f.mood,
               v.path, v.filename, v.duration
        FROM frames f JOIN files v ON f.file_id = v.id
    """).fetchall()

    if not all_frames or len(all_frames) > 500:
        return []

    # Build a ranking prompt
    descs = "\n".join(f"{i}: {r['description']}" for i, r in enumerate(all_frames))
    prompt = f"""Given these frame descriptions, return the indices (comma-separated numbers) of frames that best match the search query: "{query}"

Return ONLY comma-separated numbers, nothing else. Max {limit} results, most relevant first.

Descriptions:
{descs}"""

    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0, "num_predict": 100},
    }).encode()

    try:
        url = urllib.parse.urlparse(host)
        conn_http = http.client.HTTPConnection(url.hostname, url.port or 11434, timeout=60)
        conn_http.request("POST", "/api/generate", body=payload,
                          headers={"Content-Type": "application/json"})
        resp = conn_http.getresponse()
        if resp.status != 200:
            return []
        data = json.loads(resp.read().decode())
        indices_str = data.get("response", "").strip()
        indices = [int(x.strip()) for x in re.findall(r"\d+", indices_str)]
        return [all_frames[i] for i in indices if i < len(all_frames)][:limit]
    except Exception:
        return []


# ── List command ──────────────────────────────────────────────────────────────

def cmd_list(args):
    conn = get_db()
    sql = """
        SELECT v.path, v.filename, v.duration, v.width, v.height, v.codec,
               COUNT(f.id) as frame_count, v.indexed_at
        FROM files v
        LEFT JOIN frames f ON f.file_id = v.id
    """
    params = []
    wheres = []

    if args.path:
        wheres.append("v.path LIKE ?")
        params.append(f"%{args.path}%")

    if args.tags:
        wheres.append("f.tags LIKE ?")
        params.append(f"%{args.tags}%")

    if wheres:
        sql += " WHERE " + " AND ".join(wheres)

    sql += " GROUP BY v.id ORDER BY v.filename"
    results = conn.execute(sql, params).fetchall()

    if args.json:
        print(json.dumps([dict(r) for r in results], indent=2))
    else:
        if not results:
            print("No indexed files.")
            return 0
        print(f"{'File':<40} {'Duration':>10} {'Resolution':>12} {'Frames':>7} {'Indexed':>12}")
        print("─" * 85)
        for r in results:
            dur = _format_duration(r["duration"]) if r["duration"] else "?"
            res = f"{r['width']}x{r['height']}" if r["width"] else "?"
            print(f"{r['filename']:<40} {dur:>10} {res:>12} {r['frame_count']:>7} {r['indexed_at'][:10]:>12}")

    conn.close()
    return 0


# ── Info command ──────────────────────────────────────────────────────────────

def cmd_info(args):
    conn = get_db()
    fpath = os.path.abspath(args.file)
    row = conn.execute("SELECT * FROM files WHERE path = ?", (fpath,)).fetchone()
    if not row:
        # Try filename match
        row = conn.execute("SELECT * FROM files WHERE filename LIKE ?",
                          (f"%{os.path.basename(args.file)}%",)).fetchone()
    if not row:
        print(f"File not indexed: {args.file}")
        return 1

    print(f"File: {row['filename']}")
    print(f"Path: {row['path']}")
    print(f"Duration: {_format_duration(row['duration'])}")
    print(f"Resolution: {row['width']}x{row['height']}")
    print(f"Codec: {row['codec']}  FPS: {row['fps']}")
    print(f"Size: {_format_size(row['size'])}")
    print(f"Indexed: {row['indexed_at']}")
    print()

    frames = conn.execute(
        "SELECT * FROM frames WHERE file_id = ? ORDER BY timestamp", (row["id"],)
    ).fetchall()
    print(f"Frames ({len(frames)}):")
    for f in frames:
        ts = _format_duration(f["timestamp"])
        tags = json.loads(f["tags"]) if f["tags"] else []
        print(f"  @{ts}  [{f['shot_type']}] {f['description']}")
        if tags:
            print(f"         Tags: {', '.join(tags)}  Mood: {f['mood']}")

    conn.close()
    return 0


# ── Stats command ─────────────────────────────────────────────────────────────

def cmd_stats(args):
    conn = get_db()
    files = conn.execute("SELECT COUNT(*) as c, SUM(duration) as d, SUM(size) as s FROM files").fetchone()
    frames = conn.execute("SELECT COUNT(*) as c FROM frames").fetchone()
    models = conn.execute("SELECT DISTINCT model FROM frames").fetchall()
    shot_types = conn.execute(
        "SELECT shot_type, COUNT(*) as c FROM frames WHERE shot_type != '' GROUP BY shot_type ORDER BY c DESC"
    ).fetchall()
    moods = conn.execute(
        "SELECT mood, COUNT(*) as c FROM frames WHERE mood != '' GROUP BY mood ORDER BY c DESC LIMIT 10"
    ).fetchall()
    top_tags = conn.execute(
        "SELECT tags FROM frames WHERE tags != '[]' AND tags IS NOT NULL"
    ).fetchall()

    # Count tags
    tag_counts = {}
    for row in top_tags:
        for tag in json.loads(row["tags"]):
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    top_tags_sorted = sorted(tag_counts.items(), key=lambda x: -x[1])[:15]

    print(f"clipdex Library Stats")
    print(f"{'─' * 40}")
    print(f"  Files:     {files['c']}")
    print(f"  Frames:    {frames['c']}")
    print(f"  Duration:  {_format_duration(files['d'] or 0)} total")
    print(f"  Size:      {_format_size(files['s'] or 0)}")
    print(f"  Models:    {', '.join(m['model'] for m in models) if models else 'none'}")
    print()

    if shot_types:
        print("Shot Types:")
        for st in shot_types:
            bar = "█" * min(st["c"], 30)
            print(f"  {st['shot_type']:<20} {st['c']:>4}  {bar}")
        print()

    if moods:
        print("Top Moods:")
        for m in moods:
            print(f"  {m['mood']:<20} {m['c']:>4}")
        print()

    if top_tags_sorted:
        print("Top Tags:")
        for tag, count in top_tags_sorted:
            print(f"  {tag:<20} {count:>4}")

    conn.close()
    return 0


# ── Export command ────────────────────────────────────────────────────────────

def cmd_export(args):
    conn = get_db()
    fmt = args.format or "csv"
    results = conn.execute("""
        SELECT v.filename, v.path, v.duration, f.timestamp, f.description,
               f.tags, f.shot_type, f.mood
        FROM frames f JOIN files v ON f.file_id = v.id
        ORDER BY v.filename, f.timestamp
    """).fetchall()

    if not results:
        print("Nothing to export.")
        return 0

    output = args.output

    if fmt == "csv":
        import csv
        import io
        buf = io.StringIO() if not output else open(output, "w", newline="")
        writer = csv.writer(buf)
        writer.writerow(["file", "path", "file_duration", "timestamp", "timecode",
                         "description", "tags", "shot_type", "mood"])
        for r in results:
            writer.writerow([
                r["filename"], r["path"], f"{r['duration']:.1f}",
                f"{r['timestamp']:.1f}", _format_duration(r["timestamp"]),
                r["description"], r["tags"], r["shot_type"], r["mood"]
            ])
        if not output:
            print(buf.getvalue())
        else:
            buf.close()
            print(f"Exported {len(results)} frames to {output}")

    elif fmt == "json":
        data = [dict(r) for r in results]
        text = json.dumps(data, indent=2)
        if output:
            with open(output, "w") as f:
                f.write(text)
            print(f"Exported {len(results)} frames to {output}")
        else:
            print(text)

    elif fmt == "edl":
        # Basic EDL for NLE import
        lines = ["TITLE: clipdex export", ""]
        for i, r in enumerate(results, 1):
            tc_in = _secs_to_tc(r["timestamp"])
            tc_out = _secs_to_tc(r["timestamp"] + 5)
            lines.append(f"{i:03d}  AX  V  C  {tc_in} {tc_out} {tc_in} {tc_out}")
            lines.append(f"* FROM CLIP NAME: {r['filename']}")
            lines.append(f"* COMMENT: {r['description'][:80]}")
            lines.append("")
        text = "\n".join(lines)
        if output:
            with open(output, "w") as f:
                f.write(text)
            print(f"Exported {len(results)} frames to {output}")
        else:
            print(text)

    conn.close()
    return 0


# ── Config command ────────────────────────────────────────────────────────────

def cmd_config(args):
    cfg = _load_config()
    changed = False
    if args.db:
        cfg["db"] = os.path.abspath(args.db)
        changed = True
    if args.model:
        cfg["model"] = args.model
        changed = True
    if args.hosts:
        cfg["hosts"] = args.hosts
        changed = True
    if changed:
        _save_config(cfg)
        print("Config updated:")
    else:
        print("Current config:")
    for k, v in cfg.items():
        print(f"  {k}: {v}")
    if not cfg:
        print("  (defaults)")
        print(f"  db: {DEFAULT_DB}")
        print(f"  model: {DEFAULT_MODEL}")
        print(f"  hosts: {DEFAULT_HOSTS}")
    return 0


# ── Reindex command ───────────────────────────────────────────────────────────

def cmd_reindex(args):
    conn = get_db()
    target = args.file_or_id
    # Try as file path
    row = conn.execute("SELECT path FROM files WHERE path = ? OR filename LIKE ?",
                      (os.path.abspath(target), f"%{target}%")).fetchone()
    if row:
        # Remove and re-index
        conn.execute("DELETE FROM frames WHERE file_id = (SELECT id FROM files WHERE path = ?)", (row["path"],))
        conn.execute("DELETE FROM files WHERE path = ?", (row["path"],))
        conn.commit()
        conn.close()
        args.path = row["path"]
        args.force = True
        return cmd_index(args)
    else:
        print(f"File not found in index: {target}")
        conn.close()
        return 1


# ── Helpers ───────────────────────────────────────────────────────────────────

def _format_duration(secs):
    if not secs:
        return "0:00"
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _format_size(nbytes):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if nbytes < 1024:
            return f"{nbytes:.1f} {unit}"
        nbytes /= 1024
    return f"{nbytes:.1f} PB"


def _secs_to_tc(secs, fps=24):
    h, rem = divmod(int(secs), 3600)
    m, s = divmod(rem, 60)
    f = int((secs % 1) * fps)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        prog="clipdex",
        description="AI-powered footage search index for filmmakers",
    )
    parser.add_argument("--version", action="version", version=f"clipdex {__version__}")
    sub = parser.add_subparsers(dest="command")

    # index
    p_idx = sub.add_parser("index", help="Index video files with AI vision")
    p_idx.add_argument("path", help="File or directory to index")
    p_idx.add_argument("--model", "-m", help=f"Ollama vision model (default: {DEFAULT_MODEL})")
    p_idx.add_argument("--hosts", help="Comma-separated Ollama hosts for fleet indexing")
    p_idx.add_argument("--interval", "-i", type=int, help=f"Seconds between keyframes (default: {KEYFRAME_INTERVAL})")
    p_idx.add_argument("--force", "-f", action="store_true", help="Reindex even if unchanged")

    # search
    p_search = sub.add_parser("search", help="Search indexed footage")
    p_search.add_argument("query", help="Natural language search query")
    p_search.add_argument("--limit", "-n", type=int, help="Max results (default: 20)")
    p_search.add_argument("--json", "-j", action="store_true", help="JSON output")
    p_search.add_argument("--no-ai", action="store_true", help="Skip AI semantic search fallback")
    p_search.add_argument("--model", "-m", help="Model for semantic search")
    p_search.add_argument("--host", help="Ollama host for semantic search")

    # list
    p_list = sub.add_parser("list", help="List indexed files")
    p_list.add_argument("--path", help="Filter by path substring")
    p_list.add_argument("--tags", help="Filter by tag")
    p_list.add_argument("--json", "-j", action="store_true")

    # info
    p_info = sub.add_parser("info", help="Show details for an indexed file")
    p_info.add_argument("file", help="File path or name")

    # stats
    sub.add_parser("stats", help="Show library statistics")

    # reindex
    p_re = sub.add_parser("reindex", help="Reindex a specific file")
    p_re.add_argument("file_or_id", help="File path or name")

    # export
    p_exp = sub.add_parser("export", help="Export index data")
    p_exp.add_argument("--format", "-f", choices=["csv", "json", "edl"], default="csv")
    p_exp.add_argument("--output", "-o", help="Output file (default: stdout)")

    # config
    p_cfg = sub.add_parser("config", help="View or set configuration")
    p_cfg.add_argument("--db", help="Database path")
    p_cfg.add_argument("--model", help="Default vision model")
    p_cfg.add_argument("--hosts", help="Comma-separated Ollama hosts")

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 0

    commands = {
        "index": cmd_index,
        "search": cmd_search,
        "list": cmd_list,
        "info": cmd_info,
        "stats": cmd_stats,
        "reindex": cmd_reindex,
        "export": cmd_export,
        "config": cmd_config,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    sys.exit(main() or 0)
