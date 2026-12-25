#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Makes a wheel for each platform in dist/, with nautra in it. Needs the packages build and wheel.

    scripts/wheels.py [linux-x86_64 | linux-aarch64 | macos-aarch64 ...]
"""
import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

NAUTRA = "0.9.1"
PLATFORMS = {
    "linux-x86_64": "manylinux2014_x86_64.musllinux_1_1_x86_64",  # linked against nothing
    "linux-aarch64": "manylinux2014_aarch64.musllinux_1_1_aarch64",
    "macos-aarch64": "macosx_11_0_arm64",
}
ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "src" / "nautra" / "_bin"


def fetch(name: str) -> bytes:
    with urllib.request.urlopen(f"https://github.com/nautrahq/nautra/releases/download/v{NAUTRA}/{name}") as r:
        return r.read()


sums = {name: digest for digest, name in (line.split() for line in fetch("nautra-checksums.sha256").decode().splitlines())}
for platform in sys.argv[1:] or PLATFORMS:
    archive = f"nautra-{platform}.tar.gz"
    data = fetch(archive)
    if hashlib.sha256(data).hexdigest() != sums[archive]:
        sys.exit(f"{archive} is not what the release says")
    try:
        BIN.mkdir(exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for part in ("nautra", "LICENSE", "NOTICE"):
                (BIN / part).write_bytes(tar.extractfile(f"nautra-{platform}/{part}").read())
        (BIN / "nautra").chmod(0o755)
        subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", "dist", "."], cwd=ROOT, check=True)
    finally:
        shutil.rmtree(BIN, ignore_errors=True)
    pure = next((ROOT / "dist").glob("nautra-*-py3-none-any.whl"))
    subprocess.run([sys.executable, "-m", "wheel", "tags", "--remove", "--platform-tag", PLATFORMS[platform], str(pure)], check=True)
