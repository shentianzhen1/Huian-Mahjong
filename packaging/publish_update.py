"""Prepare a signed channel from verified Windows artifact ZIPs.

Run after the Windows installer workflow passes. Pass current artifact first,
then all previous compatible installers, oldest first. Publish ONLY the output
patch and index.json to huian-updates-v1, patch first. No delta if a full
upgrade is necessary. Requires cryptography on the publisher only.
"""
import argparse
import io
import importlib.util
import json
from pathlib import Path
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def read(path):
    with zipfile.ZipFile(path) as bundle:
        setup, = [n for n in bundle.namelist() if n.endswith("_Setup.exe")]
        data = bundle.read(setup)
        if core.digest(data) not in bundle.read(setup+".sha256").decode().lower():
            raise ValueError("Installer digest mismatch")
    payload = zipfile.ZipFile(io.BytesIO(data))
    meta = json.loads(payload.read(core.INFO))
    if meta["executor_enabled"] is not False or meta["installation_layout"] != "shared-data-current-v1":
        raise ValueError("Wrong product")
    return meta, payload


def publish(args):
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    if key.public_key().public_bytes_raw() != core.PUBLIC:
        raise ValueError("Wrong publisher key")
    target, files = read(args.current)
    changes = set()
    floor = target["build"]
    for previous in args.previous:
        old, archive = read(previous)
        archive.close()
        if old["build"] >= target["build"]:
            raise ValueError("Expected an older installer")
        floor = min(floor, old["build"])
        before, after = old["payload_sha256"], target["payload_sha256"]
        if set(before) - set(after):
            raise ValueError("File removal needs a full release")
        changes.update(n for n in after if after[n] != before.get(n))
    patch = io.BytesIO()
    if args.previous:
        with zipfile.ZipFile(patch, "w", zipfile.ZIP_DEFLATED) as out:
            for n in sorted(changes):
                if not core.allowed(n):
                    raise ValueError("Full installer required: " + n)
                data = files.read(n)
                if core.digest(data) != target["payload_sha256"][n]:
                    raise ValueError(n)
                out.writestr(n, data)
            out.writestr(core.INFO, files.read(core.INFO))
    data = patch.getvalue()
    if len(data) > core.LIMIT:
        raise ValueError("Patch too large")
    sha = core.digest(data)
    body = json.dumps(dict(product="Huian-Win64-v1", build=target["build"],
                           commit=target["commit"], sha256=sha, size=len(data),
                           minimum=floor, notes=args.notes), ensure_ascii=False, sort_keys=True)
    envelope = json.dumps(dict(body=body, signature=key.sign(body.encode()).hex()), ensure_ascii=False)
    if len(envelope.encode()) > 32768:
        raise ValueError("Notes too long")
    args.output.mkdir(parents=True, exist_ok=True)
    if data:
        (args.output / (sha+".zip")).write_bytes(data)
    (args.output / "index.json").write_bytes(envelope.encode())
    print(target["build"], target["commit"], len(data), sorted(changes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current", type=Path)
    parser.add_argument("previous", nargs="*", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--key", type=Path, default=Path.home()/".config/huian-publisher/signing.key")
    config = parser.parse_args()
    code = Path(__file__).resolve().parents[1]/"workspace/hint_alpha/updater.py"
    spec = importlib.util.spec_from_file_location("core", code)
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    publish(config)
