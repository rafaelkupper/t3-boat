"""Swap the web root on macOS without breaking lazy imports in existing tabs."""
import ctypes
import os
import shutil
import sys
import tempfile
from pathlib import Path


def swap(runtime, build):
    client = runtime / "client"
    original = runtime / "client.bundled"
    if not (build / "index.html").is_file() or not (client / "index.html").is_file():
        raise SystemExit("Missing web client")
    with tempfile.TemporaryDirectory(dir=runtime) as tmp:
        staging = Path(tmp) / "client"
        shutil.copytree(build, staging)
        # Hashed chunks from already open tabs must stay available until the next T3 version.
        assets = client / "assets"
        for asset in assets.rglob("*"):
            target = staging / asset.relative_to(client)
            if asset.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.link(asset, target)
        if not original.exists():
            backup = Path(tmp) / "original"
            shutil.copytree(client, backup, copy_function=os.link)
            backup.rename(original)
        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        if rename(os.fsencode(staging), os.fsencode(client), 2):  # RENAME_SWAP
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))


if __name__ == "__main__":
    swap(Path(sys.argv[1]), Path(sys.argv[2]))
