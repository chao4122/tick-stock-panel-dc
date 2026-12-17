"""Package the two local Linux images and server-only files for private offline deployment."""

import hashlib
import io
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "build" / "tsp-huawei-1.3.0-ip-linux-amd64.tar.gz"
FILES = (
    "compose.yaml",
    "compose.https.yaml",
    "Caddyfile",
    "Caddyfile.ip",
    ".env.example",
    "start.sh",
    "README.md",
)
IMAGES = ("tsp-portfolio:1.3.0", "tsp-huawei-caddy:1.3.0")


def write_bundle(target, files, images=None):
    with tarfile.open(target, "x:gz", compresslevel=2) as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo("tsp-huawei-ip/" + name)
            entry.mode = 0o755 if name == "start.sh" else 0o644
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
        if images is not None:
            entry = tarfile.TarInfo("tsp-huawei-ip/images.tar")
            entry.size = images.seek(0, 2)
            if not entry.size:
                raise RuntimeError("Docker returned an empty archive")
            images.seek(0)
            tar.addfile(entry, images)
    with target.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    target.with_suffix(".gz.sha256").write_bytes(f"{checksum}  {target.name}\n".encode())
    print(target, target.stat().st_size, checksum)


def main():
    for image in IMAGES:
        platform = subprocess.check_output(
            ["docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image],
            text=True,
        ).strip()
        if platform != "linux/amd64":
            raise ValueError(f"Wrong platform: {image} {platform}")

    files = {name: (HERE / name).read_text(encoding="utf-8").encode() for name in FILES}
    OUT.parent.mkdir(exist_ok=True)
    config = OUT.with_name("tsp-huawei-1.3.0-ip-config.tar.gz")
    for target in (OUT, config):
        if target.exists() or target.with_suffix(".gz.sha256").exists():
            raise FileExistsError(f"Please archive the previous release first: {target}")
    with tempfile.TemporaryFile(dir=OUT.parent) as images:
        subprocess.run(["docker", "image", "save", *IMAGES], stdout=images, check=True)
        write_bundle(OUT, files, images)
    write_bundle(config, files)


if __name__ == "__main__":
    main()
