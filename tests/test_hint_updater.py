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
        sig = bytes.fromhex("d519c1e232c12e3d378a1341640a2f869a93d380d3462df8a10ed976ddc75197c6fe45e243e33f2ac034bc71d8c909878758178e3c5802f73d748b7a7f2f4c0e")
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

class UpdatePanelCheckTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        from workspace.hint_alpha import update_ui
        self.ui = update_ui
        self.panel = update_ui.UpdatePanel.__new__(update_ui.UpdatePanel)
        self.panel.app = Mock()
        self.panel.button = Mock()
        self.panel.busy = False
        self.panel.build = {"build": "integrated-20261229-142951"}
        self.panel.label = "PR207"
        self.panel.pending = (b"old-index", {"build": "older-offer"})
        self.panel.supported = Mock(return_value=True)
        self.panel.offer = Mock()
        self.panel.worker = lambda task, done, quiet=False: done(task())

    def test_manual_check_replaces_previously_declined_offer(self):
        new = {"build": "integrated-20261229-155938"}
        with patch.object(u, "fetch", return_value=b"fresh-index") as fetch, patch.object(u, "release", return_value=new):
            self.panel.check()
        fetch.assert_called_once()
        self.assertTrue(fetch.call_args.args[0].startswith("index.json?check="))
        self.assertEqual(self.panel.pending, (b"fresh-index", new))
        self.panel.offer.assert_called_once_with()

    def test_manual_check_clears_obsolete_offer(self):
        with patch.object(u, "fetch", return_value=b"fresh-index") as fetch, patch.object(u, "release", return_value=None), patch.object(self.ui.messagebox, "showinfo") as info:
            self.panel.check()
        fetch.assert_called_once()
        self.assertIsNone(self.panel.pending)
        self.panel.offer.assert_not_called()
        info.assert_called_once()
        self.panel.button.configure.assert_called_with(text="检查更新")

    def test_quiet_check_does_not_prompt_when_offer_pending(self):
        with patch.object(u, "fetch") as fetch:
            self.panel.check(quiet=True)
        fetch.assert_not_called()
        self.panel.offer.assert_not_called()

    def test_failed_manual_refresh_never_offers_cached_release(self):
        with patch.object(u, "fetch", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.panel.check()
        self.assertIsNone(self.panel.pending)
        self.panel.offer.assert_not_called()
