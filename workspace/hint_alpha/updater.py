"""Signed, opt-in Windows updates. No install hooks or URLs from the feed."""
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(sys.executable).resolve().parent.parent
CHANNEL = "https://raw.githubusercontent.com/shentianzhen1/Huian-Mahjong/huian-updates-v1/"
PUBLIC = bytes.fromhex("20b7fd252d79ceba7a53fa14e15e840bccf2c3f780d979dbb64e843c0a757b79")
LIMIT = 32 * 1024 * 1024
INFO = "BUILD_INFO.json"


def verify(data, signature):
    """Use the runtime's OpenSSL 3 one-shot Ed25519 verifier."""
    if len(signature) != 64:
        raise ValueError("更新签名无效")
    if os.name == "nt":
        library = str(ROOT / "runtime/DLLs/libcrypto-3.dll")
    else:
        from ctypes.util import find_library
        library = find_library("crypto")
    lib = ctypes.CDLL(library)
    ptr, size, integer = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int

    def fn(name, result, *params):
        call = getattr(lib, name)
        call.restype, call.argtypes = result, params
        return call

    new = fn("EVP_PKEY_new_raw_public_key_ex", ptr, ptr, ptr, ptr, ptr, size)
    key = new(None, b"ED25519", None, PUBLIC, len(PUBLIC))
    ctx = fn("EVP_MD_CTX_new", ptr)()
    try:
        init = fn("EVP_DigestVerifyInit", integer, ptr, ptr, ptr, ptr, ptr)
        check = fn("EVP_DigestVerify", integer, ptr, ptr, size, ptr, size)
        if (not ctx or not key or init(ctx, None, None, None, key) != 1
                or check(ctx, signature, len(signature), data, len(data)) != 1):
            raise ValueError("更新签名无效")
    finally:
        fn("EVP_MD_CTX_free", None, ptr)(ctx)
        fn("EVP_PKEY_free", None, ptr)(key)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fetch(name, limit):
    from urllib.request import build_opener, HTTPRedirectHandler, Request

    class Direct(HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    with build_opener(Direct).open(Request(CHANNEL + name, headers={
            "User-Agent": "Huian-Updater/1", "Cache-Control": "no-cache"}), timeout=12) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("更新文件超过限制")
        return data


def installed(root):
    return json.loads((root / INFO).read_bytes())


def release(raw, current):
    envelope = json.loads(raw)
    body = envelope["body"].encode()
    verify(body, bytes.fromhex(envelope["signature"]))
    entry = json.loads(body)
    if (entry["product"] != "Huian-Win64-v1"
            or not re.fullmatch(r"integrated-\d{8}-\d{6}", entry["build"])
            or not re.fullmatch("[0-9a-f]{40}", entry["commit"])
            or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])
            or not 0 <= entry["size"] <= LIMIT):
        raise ValueError("更新信息不完整")
    if entry["build"] <= current["build"]:
        return None
    if current["build"] < entry["minimum"] or not entry["size"]:
        raise ValueError("请先下载新版完整包，当前版本无法使用该补丁")
    return entry


def allowed(path):
    return (path in {"TEST_RELEASE_NOTES.txt", "使用说明.txt"}
            or re.fullmatch(r"runtime/Lib/site-packages/(?:(?:workspace|huian)/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+\.py|[a-zA-Z0-9_.-]+\.dist-info/RECORD)", path)
            is not None)


def prepare(root, current, entry, payload):
    if len(payload) != entry["size"] or digest(payload) != entry["sha256"]:
        raise ValueError("补丁校验失败")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        if (len(names) != len(set(n.casefold() for n in names))
                or any(n != INFO and not allowed(n) for n in names)
                or sum(f.file_size for f in archive.infolist()) > LIMIT * 2):
            raise ValueError("补丁包含不支持的文件")
        files = {name: archive.read(name) for name in names}
    target = json.loads(files[INFO])
    old, new = current["payload_sha256"], target["payload_sha256"]
    if (target["executor_enabled"] is not False or target["build"] != entry["build"]
            or target["commit"] != entry["commit"] or set(old) - set(new)
            or set(files) - {INFO} - set(new)):
        raise ValueError("版本不兼容，请使用完整包")
    for name, expected in new.items():
        if name in files:
            path = root / name
            if (path.resolve() != path or digest(files[name]) != expected
                    or (name not in old and path.exists())):
                raise ValueError("补丁文件冲突")
        elif old.get(name) != expected:
            raise ValueError("缺少必要组件，请使用完整包")
    for name, expected in old.items():
        path = root / name
        if not path.resolve().is_relative_to(root) or digest(path.read_bytes()) != expected:
            raise ValueError("本地程序文件已变动，请使用完整包")
    return {n: data for n, data in files.items() if n != INFO and old.get(n) != new[n]} | {INFO: files[INFO]}


def replace(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, files, backup, restart):
    changed = []
    try:
        for name, data in files.items():
            path = root / name
            if path.exists():
                replace(backup / name, path.read_bytes())
            replace(path, data)
            changed.append(name)
        restart()
    except Exception:
        for name in reversed(changed):
            saved = backup / name
            if saved.exists():
                replace(root / name, saved.read_bytes())
            else:
                (root / name).unlink(missing_ok=True)
        raise


def launch(root, ready=None):
    env = os.environ.copy()
    if ready:
        env["HUIAN_READY"] = ready.name
    return subprocess.Popen([sys.executable, "-B", "launch.py"], cwd=root, env=env)


def restart_checked(root, folder):
    ready = folder / "ready"
    child = launch(root, folder)
    for _ in range(240):
        if child.poll() is not None:
            break
        if ready.is_file():
            return child
        time.sleep(.25)
    if child.poll() is None:
        child.terminate()
        child.wait(timeout=10)
    raise RuntimeError("新版启动失败")


def run_helper(folder, pid):
    if (folder.parent != ROOT.parent or folder.resolve() != folder
            or not re.fullmatch(r"huian-update-[a-z0-9_]{8}", folder.name)
            or not folder.is_dir() or (folder / "backup").exists() or (folder / "ready").exists()):
        raise ValueError("无效的更新目录")
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x100000, False, pid)
    if handle:
        try:
            if kernel.WaitForSingleObject(wintypes.HANDLE(handle), 30000) != 0:
                ctypes.windll.user32.MessageBoxW(None, "旧程序仍在运行，已取消更新", "惠安麻将", 16)
                return
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    elif ctypes.get_last_error() != 87:
        return
    backup = folder / "backup"
    lock = None
    try:
        import msvcrt
        lock = (ROOT.parent / ".huian-update.lock").open("a+b")
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            ctypes.windll.user32.MessageBoxW(None, "另一份更新正在进行中", "惠安麻将", 16)
            return
        current = installed(ROOT)
        entry = release((folder / "index.json").read_bytes(), current)
        files = prepare(ROOT, current, entry, (folder / "patch.zip").read_bytes())
        apply(ROOT, files, backup, lambda: restart_checked(ROOT, folder))
    except Exception as error:
        ctypes.windll.user32.MessageBoxW(None, f"更新未完成，请核对版本。{error}", "惠安麻将", 16)
        launch(ROOT)
    finally:
        if lock is not None:
            lock.close()
        (folder / "patch.zip").unlink(missing_ok=True)


if __name__ == "__main__":
    run_helper(Path(sys.argv[1]), int(sys.argv[2]))
