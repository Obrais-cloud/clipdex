import subprocess
import sys

from clipdex import cli


def test_parse_vision_json():
    r = cli._parse_vision_response('{"description": "Horse at sunset", "tags": ["horse"], "shot_type": "wide", "mood": "calm"}')
    assert r == {"description": "Horse at sunset", "tags": ["horse"], "shot_type": "wide", "mood": "calm"}


def test_parse_vision_markdown_fence():
    r = cli._parse_vision_response('```json\n{"description": "Close-up hands", "tags": ["hands"]}\n```')
    assert r["description"] == "Close-up hands"
    assert r["tags"] == ["hands"]


def test_parse_vision_tags_as_string():
    r = cli._parse_vision_response('{"description": "x", "tags": "horse, field"}')
    assert r["tags"] == ["horse", "field"]


def test_parse_vision_non_object_falls_back():
    r = cli._parse_vision_response('["not", "an", "object"]')
    assert r["tags"] == []
    assert r["description"].startswith("[")


def test_parse_vision_plain_text_falls_back():
    r = cli._parse_vision_response("A wide shot of a beach")
    assert r["description"] == "A wide shot of a beach"


def test_parse_fps():
    assert cli._parse_fps("24000/1001") == 23.98
    assert cli._parse_fps("25/1") == 25
    assert cli._parse_fps("0/0") == 0
    assert cli._parse_fps("garbage") == 0


def test_timecode():
    assert cli._secs_to_tc(3661.5, fps=24) == "01:01:01:12"
    assert cli._format_duration(65) == "1:05"
    assert cli._format_duration(3725) == "1:02:05"


def test_cli_version():
    out = subprocess.run([sys.executable, "-m", "clipdex", "--version"], capture_output=True, text=True,
                         env={"PYTHONPATH": "src"})
    assert out.returncode == 0
    assert cli.__version__ in out.stdout
