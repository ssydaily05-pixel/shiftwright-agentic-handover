"""Fetch the shared libraries chrome-headless-shell needs into a local sysroot.

The sandbox has no root, so the .deb payloads are downloaded from the Ubuntu
archive and extracted with `dpkg-deb -x` into ~/.local/sysroot, which is then put
on LD_LIBRARY_PATH for the demo verification run.  Nothing is installed
system-wide.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

BASE = "http://archive.ubuntu.com/ubuntu"
ROOT = Path("/workspace/.local/sysroot")
CACHE = Path("/workspace/.local/debs")
PACKAGES = [
    "libnspr4", "libnss3", "libxcomposite1", "libxdamage1", "libxfixes3",
    "libxrandr2", "libasound2t64", "libatk1.0-0t64", "libatk-bridge2.0-0t64",
    "libatspi2.0-0t64", "libdbus-1-3", "libxkbcommon0", "libxi6", "libxrender1",
]


def resolve() -> dict[str, str]:
    found: dict[str, str] = {}
    for comp in ("main", "universe"):
        url = f"{BASE}/dists/noble/{comp}/binary-amd64/Packages.gz"
        data = gzip.decompress(urllib.request.urlopen(url, timeout=120).read()).decode("utf-8", "replace")
        for block in data.split("\n\n"):
            m = re.search(r"^Package: (.+)$", block, re.M)
            if not m or m.group(1).strip() not in PACKAGES:
                continue
            f = re.search(r"^Filename: (.+)$", block, re.M)
            if f:
                found[m.group(1).strip()] = f"{BASE}/{f.group(1).strip()}"
    return found


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    urls = resolve()
    missing = [p for p in PACKAGES if p not in urls]
    print("resolved:", len(urls), "missing:", missing)
    for name, url in urls.items():
        target = CACHE / url.split("/")[-1]
        if not target.exists():
            urllib.request.urlretrieve(url, target)
        subprocess.run(["dpkg-deb", "-x", str(target), str(ROOT)], check=True)
    lib_dir = ROOT / "usr/lib/x86_64-linux-gnu"
    print("libraries:", len(list(lib_dir.glob("*.so*"))))


if __name__ == "__main__":
    main()
