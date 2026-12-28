# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from . import _binary
from ._errors import RunRefused, Terminated

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# A secret's value goes to nautra in its own environment, so it may not take the place of what nautra or the system reads there.
_TAKEN = re.compile(r"(HOME|PATH|TMPDIR|NAUTRA_.*|LD_.*|DYLD_.*)\Z")


@dataclass(frozen=True)
class Volume:
    """A directory of this machine, where the program sees it. Only to be read, unless ``writable``."""

    host: str | os.PathLike[str]
    guest: str
    writable: bool = False


@dataclass(frozen=True)
class Secret:
    """A value put on HTTPS requests to ``host`` only, which may end with a port. The program finds a placeholder in the variable ``name``, never the value."""

    name: str
    host: str
    value: str = field(repr=False)


@dataclass(frozen=True)
class Refusal:
    """Something the program tried and was not allowed to do, or an address of a name that was left out. ``target`` is a name or an address."""

    kind: str
    target: str
    port: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Usage:
    """What a program used, as nautra measured it. Nautra's own work, such as translating a Linux program, is not in it."""

    #: Seconds of the thread that ran it.
    cpu: float = 0.0
    #: Seconds with compiling or loading it: what ``timeout`` counts.
    wall: float = 0.0
    #: The most bytes it held at once. A Linux program's kernel is in it, so it may be more than ``memory_mib``.
    memory_peak: int = 0


@dataclass(frozen=True)
class Result:
    exit_code: int
    stdout: bytes
    stderr: bytes
    #: Whether the box's ``timeout`` ended it. The exit code is then 124.
    timed_out: bool = False
    refusals: tuple[Refusal, ...] = ()
    #: Whether it wrote more than the box's ``max_output``.
    truncated: bool = False
    usage: Usage = Usage()

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", "replace")


class Box:
    """What a program runs in: an image and the grants. Without a grant there is no directory, no network and no variable.

    :param image: a Linux image such as ``docker.io/library/python:3.13-alpine``, fetched when it is not stored yet;
        with ``wasm``, a ``.wasm`` file or an image of one.
    :param network: the destinations that can be reached, as ``host:port``. A name does not lead to this machine or a
        private network unless its address is given too: ``["wiki.internal:80", "10.0.0.7:80"]``. From a Linux image only
        HTTP and HTTPS leave, and only to names. In the box, ``localhost`` is the box.
    :param memory_mib: the most memory the program may use.
    :param timeout: the most seconds a run may take, not counting the time to fetch the image. The first run with one on a
        machine may spend a few of them compiling nautra's kernel.
    :param max_output: how many bytes of ``stdout``, and as many of ``stderr``, a :class:`Result` holds. The program goes
        on, and what it writes beyond that is let go. Without it a program that never stops writing fills this process's memory.
    :param nautra: the nautra to run, if not the one found by itself.
    """

    def __init__(
        self,
        image: str | os.PathLike[str],
        *,
        wasm: bool = False,
        env: Mapping[str, str] | None = None,
        volumes: Sequence[Volume] = (),
        network: Sequence[str] = (),
        secrets: Sequence[Secret] = (),
        memory_mib: int | None = None,
        timeout: float | None = None,
        workdir: str | None = None,
        max_output: int | None = None,
        nautra: str | os.PathLike[str] | None = None,
    ) -> None:
        if isinstance(network, str):
            raise TypeError("network is a list of destinations")
        self._image = os.fspath(image)
        self._env = dict(env or {})
        self._secrets = tuple(secrets)
        self._binary = nautra
        self._max_output = max_output
        self._options = [] if wasm else ["--linux"]
        if not self._image or self._image.startswith("-"):
            raise ValueError(f"not an image: {self._image!r}")
        for name, value in [*self._env.items(), *((s.name, s.value) for s in self._secrets)]:
            if not _NAME.match(name):
                raise ValueError(f"not the name of a variable: {name!r}")
            if not isinstance(value, str):
                raise TypeError(f"the value of {name} is not a string")
            if "\0" in value:
                raise ValueError(f"the value of {name} has a NUL in it")
        for v in volumes:
            host = os.path.abspath(v.host)
            if ":" in host or ":" in v.guest or not v.guest.startswith("/"):
                raise ValueError(f"cannot mount {host!r} at {v.guest!r}: the place in the box is absolute, and neither path has a colon")
            self._options.append(f"--volume={host}:{v.guest}" + ("" if v.writable else ":ro"))
        for to in network:
            if not to:
                raise ValueError("an empty destination")
            self._options.append(f"--allow-net={to}")
        for s in self._secrets:
            if _TAKEN.match(s.name):
                raise ValueError(f"a secret cannot be named {s.name}")
            self._options.append(f"--secret={s.name}@{s.host}")
        if memory_mib is not None:
            if memory_mib <= 0:
                raise ValueError("memory_mib is more than 0")
            self._options.append(f"--memory={memory_mib}m")
        if timeout is not None:
            if not (0 < timeout < math.inf):
                raise ValueError("timeout is more than 0")
            self._options.append(f"--timeout={math.ceil(timeout * 1000)}ms")
        if max_output is not None and max_output < 0:
            raise ValueError("max_output is not less than 0")
        if workdir is not None:
            self._options.append(f"--workdir={workdir}")

    def run(self, *arguments: str, input: bytes | str = b"") -> Result:
        """Runs a program to its end and collects what it wrote. An exit code other than 0 is no error."""
        with self.start(*arguments) as process:
            return process._collect(_bytes(input))

    async def run_async(self, *arguments: str, input: bytes | str = b"") -> Result:
        """The same as :meth:`run`. Cancelling it ends the program."""
        run = _Run(self, arguments)
        try:
            process = await asyncio.create_subprocess_exec(*run.line, env=run.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert process.stdin and process.stdout and process.stderr
            try:
                (out, err), _ = await asyncio.gather(
                    asyncio.gather(_head_async(process.stdout, self._max_output), _head_async(process.stderr, self._max_output)),
                    _feed_async(process.stdin, _bytes(input)),
                )
                await process.wait()  # it may go on after it has closed its output
            finally:
                if process.returncode is None:
                    process.kill()
                code = await process.wait()
            return run.result(code, out, err)
        finally:
            run.close()

    def start(self, *arguments: str) -> Process:
        """Starts a program and returns at once. Its input stays open until ``stdin`` is closed."""
        return Process(_Run(self, arguments))


class Process:
    """A running program. Read ``stdout`` and ``stderr`` as it writes them; what is not read may hold it up until :meth:`wait`.

    As a context manager it ends the program at the end of the block, if it still runs.
    """

    stdin: IO[bytes]
    stdout: IO[bytes]
    stderr: IO[bytes]

    def __init__(self, run: _Run) -> None:
        self._run = run
        self._terminated = False
        self._ended: Result | None = None
        try:
            self._popen = subprocess.Popen(run.line, env=run.env, bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except BaseException:
            run.close()
            raise
        assert self._popen.stdin and self._popen.stdout and self._popen.stderr
        self.stdin, self.stdout, self.stderr = self._popen.stdin, self._popen.stdout, self._popen.stderr

    @property
    def is_running(self) -> bool:
        return self._popen.poll() is None

    def wait(self) -> Result:
        """Closes the input and waits for the end. The result holds what was not read yet."""
        if self._ended is None:
            self._collect(b"")
        assert self._ended
        return self._ended

    def terminate(self) -> None:
        """Ends the program now."""
        if self._ended is None and self._popen.poll() is None:
            self._terminated = True
            self._popen.kill()

    def __enter__(self) -> Process:
        return self

    def __exit__(self, *_: object) -> None:
        self.terminate()
        self._popen.wait()
        for pipe in (self.stdin, self.stdout, self.stderr):
            try:
                pipe.close()
            except OSError:
                pass
        self._run.close()

    def _collect(self, data: bytes) -> Result:
        most = self._run.max_output
        if most is None:
            all_out, all_err = self._popen.communicate(data)
            return self._result((all_out, False), (all_err, False))
        with ThreadPoolExecutor(3) as pool:
            fed = pool.submit(_feed, self.stdin, data)
            out, err = pool.map(lambda pipe: _head(pipe, most), (self.stdout, self.stderr))
            self._popen.wait()
            fed.result()
        return self._result(out, err)

    def _result(self, out: tuple[bytes, bool], err: tuple[bytes, bool]) -> Result:
        try:
            if self._terminated:
                raise Terminated("terminated")
            self._ended = self._run.result(self._popen.returncode, out, err)
            return self._ended
        finally:
            self._run.close()


class _Run:
    """One run's command line, and the private directory with its variables and its audit record."""

    def __init__(self, box: Box, arguments: Sequence[str]) -> None:
        binary = _binary.find(box._binary)
        self._directory = Path(tempfile.mkdtemp(prefix="nautra-"))  # for this user alone
        try:
            self._audit = self._directory / "audit.jsonl"
            self.max_output = box._max_output
            self.env = {**_environment(), **{s.name: s.value for s in box._secrets}}
            self.line = [binary, "run", "--quiet", "--interactive", f"--audit={self._audit}", *box._options]
            # Other users of the machine can read a command line, so the variables go by a file. It cannot say a line break, or a space at the end.
            by_file = {k: v for k, v in box._env.items() if v == v.strip() and "\n" not in v and "\r" not in v}
            if by_file:
                file = self._directory / "env"
                file.write_text("".join(f"{k}={v}\n" for k, v in by_file.items()), "utf-8", newline="")
                self.line.append(f"--env-file={file}")
            self.line += [f"--env={k}={v}" for k, v in box._env.items() if k not in by_file]
            self.line += [box._image, *arguments]
        except BaseException:
            self.close()
            raise

    def result(self, code: int, out_: tuple[bytes, bool], err_: tuple[bytes, bool]) -> Result:
        (out, more_out), (err, more_err) = out_, err_
        ended, refusals = None, []
        if self._audit.exists():
            for line in self._audit.read_bytes().splitlines():
                entry = json.loads(line)
                if entry.get("kind") == "run":
                    ended = entry
                elif entry.get("decision") == "deny":
                    target = next((entry[k] for k in ("name", "host", "address", "path") if entry.get(k)), "")
                    refusals.append(Refusal(entry["kind"], target, entry.get("port"), entry.get("reason")))
        # The guest may exit with any of nautra's own codes. That it ran is in the record alone.
        if ended is None or ended.get("decision") == "deny":
            said = [line.removeprefix("nautra: ") for line in err.decode("utf-8", "replace").splitlines() if line.startswith("nautra: ")]
            raise RunRefused("\n".join(said) or err.decode("utf-8", "replace").strip() or f"nautra ended with {code}")
        usage = Usage(ended.get("cpu_us", 0) / 1e6, ended.get("wall_us", 0) / 1e6, ended.get("memory_peak_bytes", 0))
        return Result(code, out, err, bool(ended.get("timeout_hit")), tuple(refusals), more_out or more_err, usage)

    def close(self) -> None:
        shutil.rmtree(self._directory, ignore_errors=True)


def _environment() -> dict[str, str]:
    """What nautra itself reads of this process's variables. The others stay here: they may be secrets, and nautra has no use for them."""
    return {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "TMPDIR") or k.startswith("NAUTRA_")}


def _head(pipe: IO[bytes], most: int) -> tuple[bytes, bool]:
    """The first of what comes, and whether there was more. All of it is read."""
    kept, more = bytearray(), False
    while piece := pipe.read(1 << 16):
        room = most - len(kept)
        kept += piece[:room]
        more = more or len(piece) > room
    return bytes(kept), more


async def _head_async(pipe: asyncio.StreamReader, most: int | None) -> tuple[bytes, bool]:
    if most is None:
        return await pipe.read(), False
    kept, more = bytearray(), False
    while piece := await pipe.read(1 << 16):
        room = most - len(kept)
        kept += piece[:room]
        more = more or len(piece) > room
    return bytes(kept), more


def _feed(pipe: IO[bytes], data: bytes) -> None:
    try:
        view = memoryview(data)
        while view:
            view = view[pipe.write(view) :]
    except (BrokenPipeError, ConnectionResetError):
        pass  # the program need not read everything
    finally:
        try:
            pipe.close()
        except OSError:
            pass


async def _feed_async(pipe: asyncio.StreamWriter, data: bytes) -> None:
    try:
        pipe.write(data)
        await pipe.drain()
        pipe.close()
        await pipe.wait_closed()
    except (BrokenPipeError, ConnectionResetError):
        pass


def _bytes(data: bytes | str) -> bytes:
    return data.encode() if isinstance(data, str) else data
