"""Snapshot an explicitly selected, self-contained agent directory on the controller."""
import gzip
import io
import os
from pathlib import Path
import re
import stat
import tarfile

LIMIT = 32 * 1024 * 1024
INSTRUCTIONS = {"AGENTS.md", "CLAUDE.md"}
PRIVATE = {"auth.json", "credentials.json", "id_rsa", "id_ed25519", "secrets.json", "token.json"}
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def snapshot():
    value = os.getenv("T3_BOAT_AGENT_CONFIG")
    if value is None:
        return None
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise ValueError("T3_BOAT_AGENT_CONFIG must be an absolute directory.")
    buf = io.BytesIO()
    count = size = 0

    def visit(folder, prefix, archive):
        nonlocal count, size
        names = sorted(os.listdir(folder))
        if prefix == "skills" and not names:
            raise ValueError("Empty skills directory.")
        if prefix.startswith("skills/") and prefix.count("/") == 1 and "SKILL.md" not in names:
            raise ValueError("Each skill needs a SKILL.md file.")
        for name in names:
            if name == ".DS_Store":
                continue
            path = f"{prefix}/{name}" if prefix else name
            if not prefix and name not in INSTRUCTIONS | {"skills"}:
                raise ValueError("Expected only AGENTS.md, CLAUDE.md and skills/ in the agent directory.")
            if (name.startswith(".") or "\\" in name or not name.isprintable()
                    or name.lower() in PRIVATE or name.lower().endswith((".key", ".pem", ".p12", ".pfx"))):
                raise ValueError("Hidden, private or invalid file in the agent directory.")
            if prefix == "skills" and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
                raise ValueError("Use letters, numbers, hyphens and underscores for skill folders.")
            info = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if path == "skills" or prefix == "skills" or stat.S_ISDIR(info.st_mode):
                if path in INSTRUCTIONS or name == "SKILL.md" or not stat.S_ISDIR(info.st_mode):
                    raise ValueError("Invalid agent directory structure.")
                child = os.open(name, DIRECTORY, dir_fd=folder)
                try:
                    visit(child, path, archive)
                finally:
                    os.close(child)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Only regular, unlinked agent files are allowed.")
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder), "rb") as file:
                meta = os.fstat(file.fileno())
                if not os.path.samestat(info, meta) or meta.st_nlink != 1:
                    raise ValueError("Agent configuration changed during packaging.")
                count += 1
                size += meta.st_size
                if count > 4096 or size > LIMIT:
                    raise ValueError("Agent configuration exceeds 4096 files or 32 MiB.")
                item = tarfile.TarInfo(path)
                item.size = meta.st_size
                item.mode = 0o700 if meta.st_mode & 0o111 else 0o600
                archive.addfile(item, file)

    try:
        fd = os.open(root, DIRECTORY)
        try:
            with tarfile.open(fileobj=buf, mode="w") as archive:
                visit(fd, "", archive)
        finally:
            os.close(fd)
    except OSError:
        raise ValueError("Cannot read T3_BOAT_AGENT_CONFIG. Use a dedicated directory without links.") from None
    if not count:
        raise ValueError("Empty agent configuration.")
    return gzip.compress(buf.getvalue(), mtime=0)
