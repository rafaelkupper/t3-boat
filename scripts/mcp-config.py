"""Print the local arguments for T3's t3_mcp_server_update tool."""
import json
import os
from pathlib import Path
import shutil
import sys


def executable(name):
    path = shutil.which(name)
    if not path:
        sys.exit(f"Missing {name} on PATH.")
    return Path(path).absolute()


node = executable("node")
bridge = Path(__file__).resolve().parents[1] / "bin/boat-mcp.mjs"
tools = [node, *(executable(name) for name in ("python3.13", "git", "t3", "boat"))]
folders = dict.fromkeys([*(str(tool.parent) for tool in tools), *os.defpath.split(os.pathsep)])
server = {"command": str(node), "args": [str(bridge)], "env": {"PATH": os.pathsep.join(folders)}, "enabled": True}
for key in ("T3_BOAT_AGENT_CONFIG", "T3_BOAT_MAX_JOBS"):
    if key in os.environ:
        server["env"][key] = os.environ[key]
print(json.dumps({"name": "boat", "server": server}, indent=2))
