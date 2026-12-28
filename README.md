# nautra-python

Run Linux programs (arm64) and WebAssembly from Python with [Nautra](https://github.com/nautrahq/nautra), with exactly what you grant them. No container daemon, no root.

**Pre-release.** It is not on PyPI yet: `pip install git+https://github.com/nautrahq/nautra-python`.

```python
from nautra import Box, Secret, Volume

box = Box(
    "docker.io/library/python:3.13-alpine",
    volumes=[Volume("./work", "/work")],                     # only to be read
    network=["api.example.com:443"],                         # nothing else can be reached
    secrets=[Secret("API_KEY", "api.example.com", key)],     # the program never holds it
    memory_mib=512,
    timeout=30,
)

result = box.run("python3", "/work/job.py", input="...")     # to the end
print(result.exit_code, result.text, result.refusals)

result = await box.run_async("python3", "/work/job.py")      # the same with asyncio

with box.start("python3", "-i") as process:                  # or talk to it
    process.stdin.write(b"print(6 * 7)\n")
    print(process.stdout.readline())
```

## What it needs

It runs the `nautra` program, tested with 0.9.1: install it [as its documentation says](https://nautrahq.github.io/nautra/get-started/install/), or name it with `NAUTRA_BIN` or `Box(nautra=...)`. The wheels that `scripts/wheels.py` makes hold it. Python 3.10 or newer.

- macOS on Apple silicon, or Linux on x86-64 or arm64.
- Linux images are the `linux/arm64` ones on every machine. A WebAssembly program is run with `Box("app.wasm", wasm=True)`.

## What a grant opens

- **Volumes**: a directory, only to be read unless you say it is writable. A Linux program sees it as it was when the run began.
- **Network**: `host:port`. A name that leads to this machine, a private network or cloud metadata is refused. To reach such a host, give its address too: `network=["wiki.internal:80", "10.0.0.7:80"]`. From a Linux image only HTTP and HTTPS leave, and only to names. In the box, `localhost` is the box.
- **Secrets**: a value put on HTTPS requests to one host. The program holds a placeholder.
- **Variables**: only what is given. They go to nautra by a private file, apart from values with a line break or with a space at either end, which are on its command line, where other users of the machine can see them.

`result.refusals` tells what the program tried and was not allowed to do, and `result.usage` what it used: processor time, and memory at its most.

`max_output` is how much of its output is held. Set it for a program you do not trust: one that never stops writing would fill your memory.

Nautra itself is given `HOME`, `PATH`, `TMPDIR` and `NAUTRA_*` of your process's variables, and no others.

An exit code other than 0 is not an error. `RunRefused` says that nautra did not start the program, and why.

## Development

`PYTHONPATH=src python3 -m unittest discover -s tests` runs the tests, with the `nautra` on `PATH` or in `NAUTRA_BIN`. `scripts/wheels.py` makes a wheel for each platform, with nautra in it.

To release, set the version in `pyproject.toml` and push the tag `vX.Y.Z`. `.github/workflows/release.yml` tests, packs and, once a person has approved it, publishes to PyPI.

The same box for other places: [nautra-ts](https://github.com/nautrahq/nautra-ts), [nautra-swift](https://github.com/nautrahq/nautra-swift) and [nautra-kotlin](https://github.com/nautrahq/nautra-kotlin) run inside an application, without the program; [nautra-ruby](https://github.com/nautrahq/nautra-ruby) and [nautra-go](https://github.com/nautrahq/nautra-go) run the program, as this does.

Licensed under Apache-2.0, see `LICENSE` and `NOTICE`.
