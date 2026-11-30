"""Launch the unchanged common adapter with an owned reader import path."""
import hashlib
from pathlib import Path
import runpy
import sys

ADAPTER_SHA256 = "4b1edf74b9ae26fb222d363d29686d2c802bb66afe5cd28cb45124ef03937f33"


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: run-normal-harness.py ADAPTER FROZEN_READERS [adapter arguments]")
    owned_root = Path(__file__).resolve(strict=True).parent
    adapter = Path(sys.argv[1]).resolve(strict=True)
    readers = Path(sys.argv[2]).resolve(strict=True)
    for path in (adapter, readers):
        if not path.is_relative_to(owned_root):
            raise RuntimeError("Harness inputs must stay in this launcher-owned directory")
    with adapter.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != ADAPTER_SHA256:
            raise RuntimeError("Canonical adapter SHA-256 mismatch")
    if not readers.is_dir():
        raise RuntimeError("Reader directory is not a directory")
    sys.path.insert(0, str(readers))
    sys.argv = [str(adapter), *sys.argv[3:]]
    runpy.run_path(str(adapter), run_name="__main__")


if __name__ == "__main__":
    main()
