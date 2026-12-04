# clipdex

[![CI](https://github.com/Obrais-cloud/clipdex/actions/workflows/ci.yml/badge.svg)](https://github.com/Obrais-cloud/clipdex/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/clipdex)](https://pypi.org/project/clipdex/)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

**Search your footage like you search your email.** clipdex indexes a video library with a local vision model, then lets you find shots in plain language: "horse at sunset", "close-up hands", "all the wides from day 2".

Built by a working director/DP for real post-production: it runs entirely on your machines, so unreleased footage never leaves the building.

```bash
pipx install clipdex
clipdex index ./footage
clipdex search "horse galloping"
```

```
day1_001.mov  @0:30
  Group of wild horses galloping across green hillside
  Tags: horses, galloping, nature
  Shot: wide  Mood: energetic
  -> ffplay -ss 30.0 "footage/day1_001.mov"
```

## Why

Editors and assistant editors lose hours scrubbing timelines to find "that shot". Commercial tools that solve this upload your media to a cloud, which is a non-starter for client work under NDA, documentary sources, or anything pre-release.

clipdex extracts keyframes, describes each one with an Ollama vision model (description, tags, shot type, mood), and stores it in a local SQLite index. No API keys, no uploads, no subscription.

## Who it's for

- **Editors and AEs** logging dailies or digging through a documentary archive
- **Directors and DPs** pulling selects and references from past shoots
- **Small post houses** that want AI search without sending media to a third party

## Requirements

- Python 3.10+
- [ffmpeg](https://ffmpeg.org/) (ffmpeg and ffprobe on your PATH)
- [Ollama](https://ollama.com/) with a vision model, for example `ollama pull llama3.2-vision`

Zero Python dependencies. Standard library only.

## Install

```bash
# Recommended
pipx install clipdex

# Or with pip
pip install clipdex

# Or run straight from a checkout, no install
git clone https://github.com/Obrais-cloud/clipdex.git
ln -s "$(pwd)/clipdex/clipdex" /usr/local/bin/clipdex
```

## Usage

### Index footage

```bash
clipdex index ./footage                      # directory, recursive
clipdex index ./footage/day1_001.mov         # single file
clipdex index ./footage --model gemma3:4b    # different vision model
clipdex index ./footage --interval 15        # keyframe every 15s (default 30)
clipdex index ./footage --force              # reindex unchanged files too
```

### Index across several machines

Point clipdex at more than one Ollama host and it spreads frame analysis across them, skipping any node that fails a health check. Useful when a single workstation would take all night.

```bash
clipdex index ./footage --hosts "http://mac-studio:11434,http://edit-bay-2:11434,http://render-node:11434"
```

### Search

```bash
clipdex search "horse running"
clipdex search "close-up" --limit 5
clipdex search "aerial shot" --json    # for scripts
clipdex search "horse" --no-ai         # keyword match only, skip AI re-ranking
```

Keyword matching runs first across descriptions, tags, moods and shot types. If it finds nothing, clipdex asks the model to rank frames semantically.

### Export to your NLE

```bash
clipdex export --format edl --output selects.edl   # import into Premiere, Resolve, Avid
clipdex export --format csv --output shots.csv
clipdex export --format json
```

### Other commands

```bash
clipdex list                     # every indexed file
clipdex list --tags "horse"
clipdex list --path "day1"
clipdex info day1_001.mov        # details for one file
clipdex stats                    # library totals
clipdex reindex day1_001.mov
clipdex config --model gemma3:4b
clipdex config --db ~/projects/my-doc/index.db   # one index per project
```

## How it works

1. **Discover** video files by extension (.mp4, .mov, .mxf, .r3d, .braw and more)
2. **Extract** keyframes at a fixed interval with ffmpeg
3. **Describe** each frame with an Ollama vision model as structured JSON
4. **Store** everything in SQLite (WAL mode)
5. **Search** with keyword matching, falling back to AI ranking

Files are tracked by a fast partial hash (blake2b over head, middle and tail), so re-running `clipdex index` only processes new or changed media.

## Config

Defaults live in `~/.clipdex/config.json`.

| Setting | Default | Description |
|---------|---------|-------------|
| `db` | `~/.clipdex/index.db` | SQLite database path |
| `model` | `llama3.2-vision` | Ollama vision model |
| `hosts` | `http://localhost:11434` | Comma-separated Ollama endpoints |
| `interval` | `30` | Seconds between keyframes |

## Supported formats

MP4, MOV, AVI, MKV, WebM, M4V, MXF, MPEG, WMV, FLV, TS, MTS, M2TS, 3GP, OGV, R3D, BRAW, ARI, DNG. Camera-raw formats depend on your ffmpeg build.

## Part of an open toolkit for film production

clipdex is one of a set of local-first, open-source tools for production and post, all running on Ollama with no API keys:

| Tool | What it does |
|------|--------------|
| **clipdex** | Natural-language search across a footage library |
| [cliplog](https://github.com/Obrais-cloud/cliplog) | Automatic shot log: detects cuts and describes every shot |
| [dailies](https://github.com/Obrais-cloud/dailies) | Dailies reports from a folder of footage: scenes, palettes, captions |
| [clipvault](https://github.com/Obrais-cloud/clipvault) | Semantic clip library with embeddings |
| [chromacut](https://github.com/Obrais-cloud/chromacut) | Color analysis: extracts the color narrative of a film |
| [scriptbreak](https://github.com/Obrais-cloud/scriptbreak) | Script breakdown from Fountain: cast, props, wardrobe, VFX per scene |
| [shotgen](https://github.com/Obrais-cloud/shotgen) | Shot list to animatic: storyboards and motion previews |

## Contributing

Issues and pull requests are welcome, especially from editors and AEs with real workflows to support. Run the tests with:

```bash
pip install pytest
pytest
```

## License

MIT
