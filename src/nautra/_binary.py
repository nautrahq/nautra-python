# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import os
import shutil
from pathlib import Path

from ._errors import BinaryNotFound


def find(given: str | os.PathLike[str] | None) -> str:
    """The nautra to run: the one given, $NAUTRA_BIN, the one in this package, or the one on PATH."""
    named = given or os.environ.get("NAUTRA_BIN")
    if named:
        if found := shutil.which(named):
            return os.path.abspath(found)
        raise BinaryNotFound(f"{os.fspath(named)} is not a program that can be run")
    bundled = Path(__file__).parent / "_bin" / "nautra"
    if os.access(bundled, os.X_OK):
        return str(bundled)
    if found := shutil.which("nautra"):
        return os.path.abspath(found)
    raise BinaryNotFound("nautra is not installed: see https://nautrahq.github.io/nautra/get-started/install/, or say where it is with NAUTRA_BIN")
