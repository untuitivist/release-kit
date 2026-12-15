"""Example host: atomically publish a static index to a local web root."""
import os
from pathlib import Path
import sys

action, directory = sys.argv[1:]
source = Path(directory) / "index.html"
live = Path(".runtime/public/index.html")
if action == "validate":
    sys.exit(0 if source.is_file() and source.stat().st_size else 1)
elif action == "activate":
    live.parent.mkdir(parents=True, exist_ok=True)
    temp = live.with_suffix(".tmp")
    temp.write_bytes(source.read_bytes())
    os.replace(temp, live)
elif action == "health":
    sys.exit(0 if live.read_bytes() == source.read_bytes() else 1)
elif action == "stop":
    try:
        live.unlink()
    except FileNotFoundError:
        pass
else:
    sys.exit("Unknown operation")
