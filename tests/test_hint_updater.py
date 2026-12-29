import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from workspace.hint_alpha import updater as u

NAME = "runtime/Lib/site-packages/workspace/hint_alpha/a.py"


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "current"
        self.path = self.root / NAME
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"old")
        self.old = dict(build="integrated-20261229-130000", payload_sha256={NAME:u.digest(b"old")})
        self.new = dict(build="integrated-20261229-150000", commit="a"*40, executor_enabled=False,
                        payload_sha256={NAME:u.digest(b"new")})
        self.info = self.root / u.INFO
        self.info.write_text(json.dumps(self.old))
        self.data = self.root.parent / "data"
        self.data.mkdir()
        (self.data / "report").write_bytes(b"private")

    def make(self, name=NAME):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, b"new")
            z.writestr(u.INFO, json.dumps(self.new))
        blob = buf.getvalue()
        self.entry = dict(build=self.new["build"], commit=self.new["commit"], size=len(blob),
                          sha256=u.digest(blob), product="Huian-Win64-v1", minimum=self.old["build"])
        return blob

    def prepare(self, blob):
        return u.prepare(self.root, self.old, self.entry, blob)

    def test_signed_verify(self):
        sig = bytes.fromhex("1980c7611732da326e61036536732cc844fe6a3b276e7965afc4b8e072d28dade75764b31994bb6085f47c371ffeb0fe6c425c85831e46597e561437be68be02")
        u.verify(b"Huian updater self-test", sig)
        with self.assertRaises(ValueError):
            u.verify(b"changed", sig)

    def test_version(self):
        self.make()
        item = json.dumps(dict(body=json.dumps(self.entry),signature="00"*64))
        with self.assertRaises(ValueError):
            u.release(item, self.old)
        with patch.object(u,"verify"):
            self.assertEqual(u.release(item, self.old), self.entry)
            self.assertIsNone(u.release(item, self.new))
            self.assertIsNone(u.release(item, dict(build="integrated-20271229-130000")))

    def test_reject_paths_and_damage(self):
        for name in ("../data/report", "data/report", "C:/bad", "runtime/python.exe", "launch.py"):
            with self.assertRaises(ValueError):
                self.prepare(self.make(name))
        with self.assertRaises(ValueError):
            self.prepare(self.make()+b"x")
        self.path.write_bytes(b"modified")
        with self.assertRaises(ValueError):
            self.prepare(self.make())

    def test_success(self):
        u.apply(self.root, self.prepare(self.make()), self.root.parent/"backup", lambda: None)
        self.assertEqual(self.path.read_bytes(), b"new")
        self.assertEqual(u.installed(self.root), self.new)
        self.assertEqual((self.data/"report").read_bytes(), b"private")

    def test_restore_on_launch_failure(self):
        def fail():
            raise RuntimeError
        with self.assertRaises(RuntimeError):
            u.apply(self.root, self.prepare(self.make()), self.root.parent/"backup", fail)
        self.assertEqual(u.installed(self.root), self.old)
        self.assertEqual(self.path.read_bytes(), b"old")

    def test_restore_on_locked_file(self):
        original = u.replace
        def locked(path,data):
            if path == self.info:
                raise PermissionError
            original(path,data)
        with patch.object(u,"replace",locked), self.assertRaises(PermissionError):
            u.apply(self.root, self.prepare(self.make()), self.root.parent/"backup", lambda: None)
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(u.installed(self.root), self.old)
