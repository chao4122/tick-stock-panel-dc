"""Build the Linux H5 image from an explicit, reproducible source snapshot."""

import argparse
import io
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
IMAGE = "tsp-portfolio:1.4.0"


def context() -> bytes:
    # The dedicated ignore file uses deny-all, then inclusive file globs, then exclusions.
    # Stream only regular build inputs. Never archive the working tree or a desktop .env.
    rules = (HERE / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    paths = {HERE / "Dockerfile", HERE / "Dockerfile.dockerignore"}
    for rule in rules:
        if rule.startswith("!"):
            paths.update(ROOT.glob(rule[1:]))
        elif rule and not rule.startswith("#") and rule != "**":
            paths = {
                p
                for p in paths
                if not p.match(rule) and not any(parent.match(rule) for parent in p.parents)
            }

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(paths):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(f"Unexpected link: {rel}")
            if any(part.startswith(".env") for part in rel.parts):
                raise ValueError(f"Unexpected credentials file: {rel}")
            contents = path.read_bytes()
            entry = tarfile.TarInfo(rel.as_posix())
            entry.size = len(contents)
            tar.addfile(entry, io.BytesIO(contents))
    return buffer.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cn", action="store_true", help="Use npm and PyPI mirrors in China")
    args = parser.parse_args()
    subprocess.run(
        [sys.executable, "scripts/check_distribution.py", "--sources"], cwd=ROOT, check=True
    )
    cmd = [
        "docker",
        "build",
        "--platform",
        "linux/amd64",
        "--progress",
        "plain",
        "--file",
        "deploy/huawei/Dockerfile",
        "--tag",
        IMAGE,
    ]
    if args.cn:
        cmd += [
            "--build-arg",
            "NPM_REGISTRY=https://registry.npmmirror.com",
            "--build-arg",
            "PYPI_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple",
        ]
    subprocess.run([*cmd, "-"], input=context(), cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
