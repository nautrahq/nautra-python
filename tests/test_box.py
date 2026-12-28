# SPDX-License-Identifier: Apache-2.0
import asyncio
import http.server
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from nautra import BinaryNotFound, Box, RunRefused, Secret, Terminated, Volume

IMAGE = "mirror.gcr.io/library/busybox:1.37"


def sh(script, **grants):
    return Box(IMAGE, **grants).run("sh", "-c", script)


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Box(IMAGE, timeout=60).run("true")  # fetches the image, and compiles the kernel as a run with a deadline has it
        Box(IMAGE).run("true")

    def test_gives_variables_as_they_are(self):
        env = {"PLAIN": "nautra", "ODD": " a \"b\" $HOME #c ", "EMPTY": "", "LINES": "one\ntwo\r\n", "KANJI": "潮"}
        r = sh("".join(f'printf "%s|" "${k}";' for k in env), env=env)
        self.assertEqual(r.text, "".join(f"{v}|" for v in env.values()))

    def test_gives_the_exit_code_and_standard_error(self):
        r = sh("echo leaving >&2; exit 7")
        self.assertEqual((r.exit_code, r.stdout, r.stderr), (7, b"", b"leaving\n"))
        self.assertEqual([sh(f"exit {n}").exit_code for n in (124, 125)], [124, 125])  # nautra's own codes, but the program's here
        self.assertEqual(Box(IMAGE).run("/bin/none").exit_code, 127)

    def test_takes_a_large_input_whole(self):
        data = bytes(range(256)) * 12000
        self.assertEqual(Box(IMAGE).run("cat", input=data).stdout, data)

    def test_holds_no_more_output_than_it_is_told(self):
        write = "head -c 5000000 /dev/zero; head -c 10 /dev/zero >&2; exit 3"
        box = Box(IMAGE, max_output=1000)
        with box.start("sh", "-c", write) as p:
            waited = p.wait()
        for r in (box.run("sh", "-c", write), waited, asyncio.run(box.run_async("sh", "-c", write))):
            self.assertEqual((len(r.stdout), len(r.stderr), r.truncated, r.exit_code), (1000, 10, True, 3))  # it went on to its end
        r = box.run("sh", "-c", "head -c 1000 /dev/zero")
        self.assertEqual((len(r.stdout), r.truncated), (1000, False))
        data = bytes(range(256)) * 12000
        self.assertEqual(Box(IMAGE, max_output=len(data)).run("cat", input=data).stdout, data)
        self.assertEqual(box.run("true", input=data).exit_code, 0)  # and an input nobody reads

    def test_waits_for_nautra_once_its_output_has_ended(self):
        # Between the end of its output and its own end nautra is not to be killed. This one takes its time there.
        with tempfile.TemporaryDirectory() as d:
            slow = Path(d, "nautra")
            slow.write_text("""#!/bin/sh
for a; do case $a in --audit=*) audit=${a#--audit=};; esac; done
exec >&- 2>&-; sleep 0.5; echo '{"kind":"run","decision":"allow"}' > "$audit"; exit 3
""")
            slow.chmod(0o700)
            for box in (Box(IMAGE, nautra=slow), Box(IMAGE, nautra=slow, max_output=10)):
                self.assertEqual((box.run("x").exit_code, asyncio.run(box.run_async("x")).exit_code), (3, 3))

    def test_says_what_was_used(self):
        u = sh("i=0; while [ $i -lt 100000 ]; do i=$((i+1)); done").usage
        self.assertTrue(0.01 < u.cpu <= u.wall and u.memory_peak > 1 << 20, u)

    def test_gives_nautra_only_the_variables_it_reads(self):
        with tempfile.TemporaryDirectory() as d:
            binary, said = Path(d, "nautra"), Path(d, "said")
            binary.write_text(f"#!/bin/sh\nenv > {said}\n")
            binary.chmod(0o700)
            with mock.patch.dict(os.environ, {"DATABASE_PASSWORD": "kept here", "NAUTRA_NO_CACHE": "1"}):
                with self.assertRaises(RunRefused):
                    Box(IMAGE, nautra=binary, secrets=[Secret("TOKEN", "a.example", "given")]).run("true")
            text = said.read_text()
        self.assertNotIn("kept here", text)
        for given in ("NAUTRA_NO_CACHE=1", "TOKEN=given", "HOME="):
            self.assertIn(given, text)

    def test_talks_while_it_runs(self):
        with Box(IMAGE).start("sh", "-c", 'while read l; do echo "<$l>"; done') as p:
            for word in (b"one", b"two"):
                p.stdin.write(word + b"\n")
                self.assertEqual(p.stdout.readline(), b"<" + word + b">\n")
            self.assertTrue(p.is_running)
            self.assertEqual(p.wait().exit_code, 0)
            self.assertFalse(p.is_running)

    def test_wait_takes_what_was_not_read(self):
        with Box(IMAGE).start("sh", "-c", "cat; head -c 1000000 /dev/zero; head -c 1000000 /dev/zero >&2") as p:  # and closes the input
            r = p.wait()
            self.assertEqual((len(r.stdout), len(r.stderr)), (1_000_000, 1_000_000))
            self.assertIs(p.wait(), r)
        with Box(IMAGE).start("sh", "-c", "exit 5") as p:
            p.stdout.read()
            time.sleep(0.2)
            p.terminate()  # too late
            self.assertEqual(p.wait().exit_code, 5)

    def test_mounts_to_read_unless_said(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "f").write_text("here")
            self.assertEqual(sh("cat f; echo x > new", volumes=[Volume(d, "/data")], workdir="/data").text, "here")
            self.assertFalse(Path(d, "new").exists())
            sh("echo x > /data/new", volumes=[Volume(d, "/data", writable=True)])
            self.assertEqual(Path(d, "new").read_text(), "x\n")

    def test_ends_at_its_deadline(self):
        r = sh("echo a; sleep 20", timeout=0.5)
        self.assertEqual((r.exit_code, r.timed_out, r.stdout), (124, True, b"a\n"))

    def test_says_why_a_run_is_refused(self):
        with self.assertRaisesRegex(RunRefused, "nowhere"):
            sh("true", volumes=[Volume("/nowhere", "/data")])
        with self.assertRaises(RunRefused):
            Box("/nowhere.wasm", wasm=True).run()

    def test_reaches_only_what_it_is_granted(self):
        r = sh("wget -qO- http://example.com/")
        self.assertEqual(r.exit_code, 1)
        self.assertIn(("lookup", "example.com"), [(x.kind, x.target) for x in r.refusals])
        with server() as (port, seen):
            name, address = f"inside.test:{port}", f"127.0.0.1:{port}"
            fetch = f'wget -qO- --header "Authorization: $TOKEN" http://{name}/'
            self.assertEqual(sh(fetch, network=[name, address], env={"TOKEN": "a"}).text, "pong\n")
            self.assertEqual(seen, ["a"])
            self.assertNotEqual(sh(fetch, network=[name]).exit_code, 0)  # a name alone does not lead to this machine
            # the program does not hold a secret, and it does not go out unencrypted
            secret = Secret("TOKEN", name, "the value")
            r = sh("echo $TOKEN; " + fetch, network=[name, address], secrets=[secret])
            self.assertRegex(r.text, r"\Anautra-secret-\w+\n\Z")
            self.assertIn("unencrypted", r.refusals[-1].reason)
            self.assertEqual(seen, ["a"])
            self.assertNotIn("the value", repr(secret))

    def test_can_be_ended_and_runs_several_at_once(self):
        with Box(IMAGE).start("sleep", "60") as held:
            with ThreadPoolExecutor(8) as pool:
                self.assertEqual(list(pool.map(lambda n: sh(f"exit {n}").exit_code, range(16))), list(range(16)))
            self.assertTrue(held.is_running)
            held.terminate()
            with self.assertRaises(Terminated):
                held.wait()

    def test_async(self):
        async def main():
            box = Box(IMAGE)
            results = await asyncio.gather(*(box.run_async("cat", input=str(n)) for n in range(4)))
            self.assertEqual([r.text for r in results], ["0", "1", "2", "3"])
            began = time.monotonic()
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(box.run_async("sleep", "60"), 0.5)
            self.assertLess(time.monotonic() - began, 5)
        asyncio.run(main())

    def test_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(tempfile, "tempdir", d):
            with Box(IMAGE).start("sleep", "60"):
                self.assertEqual(len(list(Path(d).iterdir())), 1)
            sh("exit 1", env={"A": "b"})
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_says_what_is_wrong(self):
        for wrong in ({"image": "--privileged"}, {"image": ""}, {"env": {"A B": "c"}}, {"env": {"A": "\0"}}, {"volumes": [Volume("/a", "/b:rw")]}, {"volumes": [Volume("/a", "b")]},
                      {"network": [""]}, {"secrets": [Secret("NAUTRA_HOME", "a.example", "x")]}, {"memory_mib": 0}, {"timeout": 0}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                Box(**{"image": IMAGE, **wrong})
        with self.assertRaises(TypeError):
            Box(IMAGE, env={"A": 5})
        with self.assertRaises(BinaryNotFound):
            Box(IMAGE, nautra="/nowhere/nautra").run("true")


class server:
    """A server on this machine, which nautra finds by the name inside.test."""

    def __enter__(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers["Authorization"])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"pong\n")

            def log_message(self, *_):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.names = mock.patch.dict(os.environ, NAUTRA_TEST_RESOLVE="inside.test=127.0.0.1")  # nautra's own hook for tests
        self.names.start()
        return self.http.server_port, seen

    def __exit__(self, *_):
        self.names.stop()
        self.http.shutdown()
        self.http.server_close()


if __name__ == "__main__":
    unittest.main()
