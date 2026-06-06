#!/usr/bin/env python3
"""Strip WebVTT to plain text (one cue per line, timestamps removed)."""
import re
import sys


def vtt_to_text(path: str) -> str:
    raw = open(path, encoding="utf-8", errors="replace").read()
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("WEBVTT") or line.startswith("NOTE"):
            continue
        if "-->" in line:
            continue
        if re.match(r"^\d+$", line):
            continue
        # strip inline VTT tags
        line = re.sub(r"<[^>]+>", "", line)
        if line:
            lines.append(line)
    return "\n".join(lines)


def main():
    if len(sys.argv) != 3:
        print("Usage: vtt-to-txt.py <input.vtt> <output.txt>", file=sys.stderr)
        sys.exit(1)
    text = vtt_to_text(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
