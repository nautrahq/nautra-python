# SPDX-License-Identifier: Apache-2.0
"""Runs Linux programs (arm64) and WebAssembly with exactly what they are given.

>>> box = Box("docker.io/library/python:3.13-alpine")
>>> box.run("python3", "-c", "print(6 * 7)").text
'42\\n'
"""

from ._box import Box, Process, Refusal, Result, Secret, Usage, Volume
from ._errors import BinaryNotFound, NautraError, RunRefused, Terminated

__all__ = ["BinaryNotFound", "Box", "NautraError", "Process", "Refusal", "Result", "RunRefused", "Secret", "Terminated", "Usage", "Volume"]
