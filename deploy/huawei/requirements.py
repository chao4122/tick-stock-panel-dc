"""Emit hashed requirements for the Linux mobile image from the monorepo lock."""

import tomllib
from pathlib import Path

packages = tomllib.loads(Path("/tmp/uv.lock").read_text(encoding="utf-8"))["package"]
locked = {p["name"]: p for p in packages}
if len(locked) != len(packages):
    raise ValueError("The dependency lock has multiple versions. Review the Linux selection.")

# The image uses the four local packages' sources directly, with no optional extras.
pending = [
    "fastapi",
    "uvicorn",
    "pydantic-settings",
    "python-multipart",
    "httpx",
    "pyyaml",
    "tivelo-backtest",
    "tzdata",
    "sniffio",
]
seen = set()
while pending:
    name = pending.pop()
    if name in seen:
        continue
    seen.add(name)
    package = locked[name]
    for dep in package.get("dependencies", []):
        marker = dep.get("marker", "")
        if marker == "sys_platform == 'win32'":
            continue
        if marker not in ("", "python_full_version < '3.13'"):
            raise ValueError(f"Review Linux 3.12 dependency marker for {name}: {marker}")
        pending.append(dep["name"])
    if "editable" in package["source"]:
        continue
    hashes = " ".join("--hash=" + wheel["hash"] for wheel in package["wheels"])
    print(f"{name}=={package['version']} {hashes}")
