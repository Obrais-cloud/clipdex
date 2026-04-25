# clipdex

AI-powered footage search index for filmmakers. Index your entire video library with local Ollama vision models, then search with natural language.

```
clipdex index ./footage
clipdex search "horse galloping"
clipdex search "close-up hands"
```

## Why

You have hours of footage. You need to find "that shot of the horse at sunset" or "all the close-ups from day 2." Instead of scrubbing through timelines, `clipdex` extracts keyframes, describes them with AI vision models, and builds a searchable SQLite index. Entirely local, entirely private.

## Requirements

- Python 3.10+
- ffmpeg / ffprobe
- Ollama with a vision model (e.g., `ollama pull llama3.2-vision`)

Zero Python dependencies. Stdlib only.

## Install

```bash
# Clone and symlink
git clone https://github.com/YOUR_USER/clipdex.git
ln -s $(pwd)/clipdex/clipdex /usr/local/bin/clipdex

# Or just copy
cp clipdex /usr/local/bin/
```

## Usage

### Index footage

```bash
# Index a directory (recursive)
clipdex index ./footage

# Index a single file
clipdex index ./footage/day1_001.mov

# Use a different vision model
clipdex index ./footage --model gemma3:4b

# Fleet indexing across multiple Ollama nodes
clipdex index ./footage --hosts "http://mac-studio:11434,http://alienware:11434,http://corsair:11434"

# Adjust keyframe interval (default: 30s)
clipdex index ./footage --interval 15

# Force reindex (skip hash check)
clipdex index ./footage --force
```

### Search

```bash
# Text search across all indexed descriptions, tags, moods, shot types
clipdex search "horse running"
clipdex search "close-up"
clipdex search "dramatic"

# JSON output for scripting
clipdex search "aerial shot" --json

# Limit results
clipdex search "sunset" --limit 5

# Skip AI-powered semantic search fallback
clipdex search "horse" --no-ai
```

Each result includes an `ffplay` command to jump directly to that moment:

```
day1_001.mov  @0:30
  Group of wild horses galloping across green hillside
  Tags: horses, galloping, nature
  Shot: wide  Mood: energetic
  -> ffplay -ss 30.0 "footage/day1_001.mov"
```

### Other commands

```bash
# List all indexed files
clipdex list
clipdex list --tags "horse"
clipdex list --path "day1"

# Detailed info for a file
clipdex info day1_001.mov

# Library statistics
clipdex stats

# Reindex a specific file
clipdex reindex day1_001.mov

# Export to CSV, JSON, or EDL (for NLE import)
clipdex export --format csv --output shots.csv
clipdex export --format edl --output timeline.edl
clipdex export --format json

# Configure defaults
clipdex config --model gemma3:4b
clipdex config --hosts "http://mac-studio:11434,http://alienware:11434"
clipdex config --db ~/projects/fillos/index.db
```

## How it works

1. **Discover** video files by extension (.mp4, .mov, .mxf, .r3d, .braw, etc.)
2. **Extract** keyframes at regular intervals using ffmpeg
3. **Describe** each frame with an Ollama vision model (structured JSON: description, tags, shot type, mood)
4. **Store** everything in a local SQLite database with WAL mode
5. **Search** with keyword matching, falling back to AI-powered semantic ranking

### Fleet-aware indexing

When given multiple `--hosts`, clipdex distributes frame analysis across your Ollama fleet using a round-robin pool with health checking. Unhealthy nodes are automatically excluded.

### Change detection

Files are tracked by a fast partial hash (blake2b over head + middle + tail). Re-running `clipdex index` skips unchanged files unless `--force` is used.

## Config

Defaults stored in `~/.clipdex/config.json`. Database at `~/.clipdex/index.db`.

| Setting | Default | Description |
|---------|---------|-------------|
| `db` | `~/.clipdex/index.db` | SQLite database path |
| `model` | `llama3.2-vision` | Ollama vision model |
| `hosts` | `http://localhost:11434` | Comma-separated Ollama endpoints |
| `interval` | `30` | Seconds between keyframes |

## Supported formats

All common video formats: MP4, MOV, AVI, MKV, WebM, M4V, MXF, MPEG, WMV, FLV, TS, MTS, 3GP, OGV, R3D, BRAW, ARRIRAW, DNG.

## Part of the Ollama Fleet Toolkit

Works alongside [ollaroute](../ollaroute), [olladash](../olladash), [ollabench](../ollabench), and the rest of the olla* ecosystem.

## License

MIT
