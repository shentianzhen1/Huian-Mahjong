"""Check in the background. Require explicit consent before staging an update."""
import hashlib
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from tkinter import ttk, messagebox

from . import updater as core


def release_label(root, build):
    """Use only the current release footer, never a folder or historical PR."""
    fallback = build.get("build") or "开发版"
    try:
        notes = (root / "TEST_RELEASE_NOTES.txt").read_bytes()
        if hashlib.sha256(notes).hexdigest() != build.get("testing_release_notes_sha256"):
            return fallback
        footer = notes.decode("utf-8-sig").rstrip().splitlines()[-1]
    except (OSError, UnicodeError, IndexError):
        return fallback
    match = re.fullmatch(r"发布版本 (PR[1-9][0-9]*)", footer)
    return match.group(1) if match else fallback


class UpdatePanel:
    def __init__(self, app, parent, build):
        self.app = app
        self.build = build
        self.label = release_label(core.ROOT, build)
        self.button = ttk.Button(parent, text="检查更新", command=self.check)
        self.button.grid(row=0, column=9, padx=2)
        self.pending = None
        self.busy = False
        marker = os.environ.pop("HUIAN_READY", "")
        if re.fullmatch(r"huian-update-[a-z0-9_]{8}", marker):
            def confirm_start():
                (core.ROOT.parent / marker / "ready").touch()
                app.title("更新成功 · " + app.title())
            app.after(1200, confirm_start)
            return
        if self.supported() and Path(sys.argv[0]).name == "launch.py":
            app.after(6000, lambda: self.check(quiet=True))

    def supported(self):
        return (os.name == "nt" and core.ROOT.name.lower() == "current"
                and self.build.get("installation_layout") == "shared-data-current-v1"
                and (core.ROOT / "launch.py").is_file())

    def worker(self, task, done, quiet=False):
        self.busy = True
        results = queue.Queue()

        def run():
            try:
                results.put((task(), None))
            except Exception as exc:
                results.put((None, exc))

        def poll():
            if results.empty():
                self.app.after(150, poll)
                return
            self.busy = False
            value, error = results.get()
            self.button.configure(state="normal", text="有新版本" if self.pending else "检查更新")
            if error:
                if not quiet:
                    reason = str(error) if isinstance(error, ValueError) else f"无法完成更新（{type(error).__name__}），请检查网络或文件权限。"
                    messagebox.showwarning("更新未完成", reason, parent=self.app)
            else:
                done(value)

        self.button.configure(state="disabled", text="检查中" if not self.pending else "下载中")
        threading.Thread(target=run, daemon=True).start()
        self.app.after(150, poll)

    def check(self, quiet=False):
        if self.busy:
            return
        if not self.supported():
            messagebox.showinfo("检查更新", "请使用安装版或完整解压的 Windows 免安装版。", parent=self.app)
            return
        if quiet and self.pending:
            return

        # A declined or previously discovered offer is not a fresh channel check.
        # Discard it before a manual refresh, including when the request fails.
        self.pending = None

        def read():
            name = "index.json" if quiet else f"index.json?check={time.time_ns()}"
            raw = core.fetch(name, 32768)
            return raw, core.release(raw, self.build)

        def show(result):
            raw, entry = result
            if entry:
                self.pending = (raw, entry)
                self.button.configure(text="有新版本")
                if not quiet:
                    self.offer()
            elif not quiet:
                self.button.configure(text="检查更新")
                messagebox.showinfo("检查更新", "已是当前发布的最新版本\n" + self.label + "\n" + self.build["build"], parent=self.app)

        self.worker(read, show, quiet)

    def idle(self):
        if (self.app.session or self.app.auto_recorder or self.app.video_test_running
                or self.app.manual_active):
            messagebox.showinfo("稍后更新", "请先停止内测、录制或复盘，并退出人工录牌。", parent=self.app)
            return False
        return True

    def offer(self):
        raw, entry = self.pending
        if not self.idle():
            return
        prompt = (f"当前  {self.label}  {self.build['build']}\n新版  {entry['build']}\n"
                  f"下载  {entry['size']/1024:.1f} KB\n\n{entry['notes']}\n\n"
                  "将关闭并重启软件。请先保存当前工作。\n立即下载并更新吗？")
        if not messagebox.askyesno("发现新版本", prompt, parent=self.app):
            return

        def stage():
            payload = core.fetch(entry["sha256"] + ".zip", entry["size"])
            core.prepare(core.ROOT, self.build, entry, payload)
            folder = Path(tempfile.mkdtemp(prefix="huian-update-", dir=core.ROOT.parent))
            (folder / "index.json").write_bytes(raw)
            (folder / "patch.zip").write_bytes(payload)
            return folder

        def install(folder):
            if not self.idle():
                shutil.rmtree(folder, ignore_errors=True)
                return
            try:
                subprocess.Popen([sys.executable, "-I", "-B", "-S", core.__file__, str(folder),
                                  str(os.getpid())], cwd=core.ROOT.parent)
            except OSError:
                messagebox.showerror("更新失败", "无法启动更新程序，原版本未变动。", parent=self.app)
                return
            self.app.close()

        self.worker(stage, install)
