"""Emit hashed requirements for the Linux mobile image from the monorepo lock."""

import tomllib
from pathlib import Path

packages = tomllib.loads(Path("/tmp/uv.lock").read_text(encoding="utf-8"))["package"]
locked = {p["name"]: p for p in packages}
if len(locked) != len(packages):
    raise ValueError("The dependency lock has multiple versions. Review the Linux selection.")

# The image uses the four local packages' sources directly, with no optional extras.
pending = [
    "cryptography",
    "fastapi",
    "uvicorn",
    "pydantic-settings",
    "python-multipart",
    "httpx",
    "openai",
    "psutil",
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
        if marker not in ("", "python_full_version < '3.13'", "implementation_name != 'PyPy'", "platform_python_implementation != 'PyPy'"):
            raise ValueError(f"Review Linux 3.12 dependency marker for {name}: {marker}")
        pending.append(dep["name"])
    if "editable" in package["source"]:
        continue
    hashes = " ".join("--hash=" + wheel["hash"] for wheel in package["wheels"])
    print(f"{name}=={package['version']} {hashes}")

# Cloud-only driver. cryptography supports MySQL 8 authentication.
print("pymysql==1.1.2 --hash=sha256:e6b1d89711dd51f8f74b1631fe08f039e7d76cf67a42a323d3178f0f25762ed9")
