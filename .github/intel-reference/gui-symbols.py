#!/usr/bin/env python3
from pathlib import Path
import sys
from native_inputs import preserve_gui_symbols, verify_packaged_gui

action, work, *paths = sys.argv[1:]
if action == "preserve": preserve_gui_symbols(Path(work), "reference", *map(Path, paths))
elif action == "verify": verify_packaged_gui(Path(work), "reference", Path(paths[0]))
else: raise SystemExit("Unknown action")
