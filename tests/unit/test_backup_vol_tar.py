"""backup.sh's vol_tar: the Python it runs in a container to tar an app's volume. A running app creates and
deletes files while the backup walks its volume (Prowlarr's logs.db-shm, 2026-12-21 and 12-23): a file that is
gone by the time it is read is left out and the backup goes on; skipped names are never opened at all."""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def vol_tar_python() -> str:
    src = (ROOT / "backup.sh").read_text()
    fn = src[src.index("vol_tar() {"):]
    start = fn.index("python3 -c '") + len("python3 -c '")
    return fn[start:fn.index("' \"$skip\" \"$@\"", start)]


# Runs the real snippet with os.listdir and open() wrapped so that chosen files vanish at the worst moment:
# listed, then deleted before they are read.
HARNESS = """
import builtins, os, sys
vanish_after_list = set(os.environ["VANISH_LIST"].split(",")) - {""}
vanish_before_open = set(os.environ["VANISH_OPEN"].split(",")) - {""}
_listdir, _open = os.listdir, builtins.open
def listdir(p):
    names = _listdir(p)
    for n in names:
        if os.path.join(p, n) in vanish_after_list: os.remove(os.path.join(p, n))
    return names
def opener(f, *a, **k):
    if isinstance(f, str) and f in vanish_before_open: os.remove(f)
    return _open(f, *a, **k)
os.listdir, builtins.open = listdir, opener
sys.argv = ["-c"] + sys.argv[1:]
exec(compile(os.environ["SNIPPET"], "vol_tar", "exec"))
"""


class VolTar(unittest.TestCase):
    def run_snippet(self, vol, skip="(?!)", vanish_list=(), vanish_open=(), dbs=()):
        env = dict(os.environ, VOL_ROOT=vol, SNIPPET=vol_tar_python(),
                   VANISH_LIST=",".join(vanish_list), VANISH_OPEN=",".join(vanish_open))
        out = subprocess.run([sys.executable, "-I", "-c", HARNESS, skip, *dbs], env=env, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr.decode())
        with tarfile.open(fileobj=io.BytesIO(out.stdout)) as t:
            return {m.name: (t.extractfile(m).read() if m.isfile() else None) for m in t.getmembers()}

    def volume(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", d])
        for rel, data in files.items():
            p = Path(d, rel); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
        return d

    def test_keeps_files_and_directories(self):
        v = self.volume({"config.xml": b"<c/>", "sub/a.txt": b"a"})
        got = self.run_snippet(v)
        self.assertEqual(got["config.xml"], b"<c/>")
        self.assertEqual(got["sub/a.txt"], b"a")
        self.assertIn("sub", got)

    def test_file_gone_after_listing_is_left_out(self):
        # Prowlarr: logs.db-shm listed, then removed when SQLite closed the connection
        v = self.volume({"config.xml": b"<c/>", "zz.db-shm": b"x", "zz.txt": b"after"})
        got = self.run_snippet(v, vanish_list=[f"{v}/zz.db-shm"])
        self.assertNotIn("zz.db-shm", got)
        self.assertEqual(got["zz.txt"], b"after")   # and the walk went on

    def test_file_gone_before_reading_is_left_out(self):
        v = self.volume({"a.tmp": b"x", "b.txt": b"b"})
        got = self.run_snippet(v, vanish_open=[f"{v}/a.tmp"])
        self.assertNotIn("a.tmp", got)
        self.assertEqual(got["b.txt"], b"b")

    def test_file_gone_inside_a_subdirectory(self):
        v = self.volume({"data/x.db-journal": b"j", "data/y.txt": b"y"})
        got = self.run_snippet(v, vanish_list=[f"{v}/data/x.db-journal"])
        self.assertNotIn("data/x.db-journal", got)
        self.assertEqual(got["data/y.txt"], b"y")

    def test_skipped_names_are_never_opened(self):
        # the exclusion is decided before any stat or read, so a vanishing skipped file can't matter
        v = self.volume({"logs.db-shm": b"x", "logs/old.txt": b"o", "keep.txt": b"k"})
        got = self.run_snippet(v, skip=r"^(logs|logs\.db)", vanish_open=[f"{v}/logs.db-shm"])
        self.assertEqual(set(got), {"keep.txt"})

    def test_database_files_left_to_the_copy(self):
        # a listed SQLITE and its -wal/-shm/-journal are not tarred raw (the snippet adds its own copy)
        v = self.volume({"app.db-wal": b"w", "app.db-shm": b"s", "other.txt": b"o"})
        got = self.run_snippet(v, dbs=["app.db"])        # app.db itself absent: no copy, nothing raw
        self.assertEqual(set(got), {"other.txt"})


if __name__ == "__main__":
    unittest.main()
