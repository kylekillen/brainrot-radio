#!/usr/bin/env python3
"""improvements_feed.py — what changed in our system since the last episode.

Source: ~/house/ops/changes.md (written by the House session after it reviews the show's
research findings). Blocks start with "## ". New blocks go to .tmp/improvements.md; they are
marked aired only by `--commit`, which the pipeline runs after the episode publishes.
Never raises; always exits 0.
"""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

SRC = Path(os.environ.get("HOUSE_CHANGES", Path.home() / "house/ops/changes.md"))
ROOT = Path(__file__).resolve().parent
AIRED = ROOT / ".improvements-aired.json"
OUT = ROOT / ".tmp/improvements.md"
PENDING = ROOT / ".tmp/improvements-pending.json"
MAX_ENTRIES = 6


def blocks(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return [b.strip() for b in re.split(r"(?m)^(?=## )", text) if b.startswith("## ")]


def key(block):
    return hashlib.sha1(block.encode()).hexdigest()[:16]


def _aired():
    return set(json.loads(AIRED.read_text())) if AIRED.exists() else set()


def main(argv=()):
    try:
        if "--commit" in argv:
            if PENDING.exists():
                AIRED.write_text(json.dumps(sorted(_aired() | set(json.loads(PENDING.read_text())))))
                PENDING.unlink()
            return 0
        OUT.parent.mkdir(exist_ok=True)
        OUT.unlink(missing_ok=True)
        PENDING.unlink(missing_ok=True)
        if not SRC.exists():
            return 0
        text = SRC.read_text()
        found = blocks(text)
        if text.strip() and not found:
            print("improvements_feed: LOUD: changes.md has text but no '## ' entries", file=sys.stderr)
        new = [b for b in found if key(b) not in _aired()][-MAX_ENTRIES:]
        if not new:
            return 0
        OUT.write_text("# CHANGES TO OUR SYSTEM since the last episode\n\n" + "\n\n".join(new) + "\n")
        PENDING.write_text(json.dumps([key(b) for b in new]))
        print(f"improvements_feed: {len(new)} new")
    except Exception as e:  # noqa: BLE001
        print(f"improvements_feed: skipped ({e})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
