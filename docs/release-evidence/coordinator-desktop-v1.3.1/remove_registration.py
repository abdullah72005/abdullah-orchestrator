#!/usr/bin/env python3
"""Remove only the desktop-trial MCP registration from a Codex config.

Never rewrites unrelated settings. Prints the block by default; ``--apply``
writes the file atomically after verifying exactly one trial table exists.
Works on Linux/WSL paths and preserves CRLF line endings.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

HEADER = "[mcp_servers.abdullah-desktop-trial]"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args()
    path = Path(options.config).expanduser().resolve()
    original = path.read_bytes()
    text = original.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines)
              if line.strip() == HEADER]
    if len(starts) != 1:
        raise SystemExit("expected exactly one %s table, found %d"
                         % (HEADER, len(starts)))
    start = starts[0]
    end = start + 1
    while end < len(lines) and not lines[end].lstrip().startswith("["):
        end += 1
    block = "".join(lines[start:end])
    print("Removing:\n" + block, end="")
    if not options.apply:
        print("\nDry run. Re-run with --apply to write the change.")
        return 0
    remaining = "".join(lines[:start] + lines[end:])
    if not remaining.endswith(newline):
        remaining += newline
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            stream.write(remaining)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print("\nUpdated %s (unrelated settings preserved)." % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
