"""Build the self-contained Windows x64 ZIP from source and npm's lockfile."""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "CS2-Float-Master"
PYTHON_VERSION = "3.14.10"
PYTHON_ARCHIVE = f"python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_SHA256 = "90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
NODE_VERSION = "24.23.0"
NODE_FOLDER = f"node-v{NODE_VERSION}-win-x64"
NODE_ARCHIVE = f"{NODE_FOLDER}.zip"
NODE_SHA256 = "7f8cb5585b380e593928948c25f94dedea987f5f5a8d51fbbf3b2a1511cc8772"

APP_FILES = (
    ".gitignore",
    "config.py",
    "Start CS2 Float Master.cmd",
    "README.md",
    "README.en.md",
    "requirements.txt",
    "buff_auto_buy/cookie_capture.js",
    "data/database/CSGO-API-LICENSE.txt",
    "data/database/gc_skin_keys.json",
    "data/database/skin_wear_ranges.json",
    "docs/screenshots/buff-materials.png",
    "docs/screenshots/inventory-materials.png",
    "docs/screenshots/skin-catalog.png",
    "docs/screenshots/target-float-tradeup.png",
    "gc_bridge/package.json",
    "gc_bridge/package-lock.json",
    "scripts/__init__.py",
    "scripts/update_skin_ranges.py",
    "web/index.html",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def runtime_archive(cache: Path, filename: str, url: str, expected: str) -> Path:
    destination = cache / filename
    if destination.is_file() and sha256(destination) == expected:
        return destination
    with tempfile.TemporaryDirectory(dir=cache) as download:
        candidate = Path(download) / filename
        with urlopen(url, timeout=60) as response, candidate.open("wb") as output:
            shutil.copyfileobj(response, output)
        if sha256(candidate) != expected:
            raise ValueError(f"SHA-256 mismatch for {filename}")
        candidate.replace(destination)
    return destination


def copy_app(destination: Path) -> None:
    sources = [ROOT / name for name in APP_FILES]
    sources.extend((ROOT / "src").glob("*.py"))
    sources.extend((ROOT / "buff_auto_buy").glob("*.py"))
    sources.extend(path for path in (ROOT / "gc_bridge").glob("*.js") if not path.name.endswith(".test.js"))
    sources.extend(path for path in (ROOT / "web" / "assets").iterdir() if path.suffix in {".css", ".js"})
    for source in sources:
        target = destination / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def build(version: str, output: Path, cache: Path, npm: str) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    python_archive = runtime_archive(
        cache, PYTHON_ARCHIVE, f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{PYTHON_ARCHIVE}", PYTHON_SHA256
    )
    node_archive = runtime_archive(
        cache, NODE_ARCHIVE, f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE}", NODE_SHA256
    )
    filename = f"{APP_NAME}-v{version}-windows-x64.zip"
    destination = output / filename
    with tempfile.TemporaryDirectory(prefix="cs2-float-master-build-") as build_dir:
        root = Path(build_dir)
        bundle = root / APP_NAME
        copy_app(bundle)
        with ZipFile(python_archive) as archive:
            archive.extractall(bundle / "python")
        # The embeddable interpreter resolves these entries from its own folder.
        (bundle / "python" / "python314._pth").write_text("python314.zip\n.\n..\n", encoding="ascii")
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "--only-binary=:all:", "--no-compile", "--target", str(bundle / "python"),
                        "-r", str(ROOT / "requirements.txt")], check=True)

        bridge = bundle / "gc_bridge"
        with ZipFile(node_archive) as archive:
            for original, name in (("node.exe", "node.exe"), ("LICENSE", "NODE-LICENSE.txt")):
                with archive.open(f"{NODE_FOLDER}/{original}") as source, (bridge / name).open("wb") as target:
                    shutil.copyfileobj(source, target)
        subprocess.run([npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
                       cwd=bridge, check=True)

        with tempfile.TemporaryDirectory(dir=output) as archive_dir:
            archive_path = Path(archive_dir) / filename
            with ZipFile(archive_path, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
                for file in sorted(bundle.rglob("*")):
                    if file.is_file():
                        archive.write(file, file.relative_to(root).as_posix())
            archive_path.replace(destination)
    destination.with_suffix(".zip.sha256").write_text(f"{sha256(destination)}  {filename}\n", encoding="ascii")
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="1.0.1")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "float-master-v1-runtimes")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("--version must be a version such as 1.0.0")
    npm = shutil.which("npm.cmd")
    if not npm:
        parser.error("Building the Windows package requires npm.cmd on PATH")
    print(build(args.version, args.output.resolve(), args.cache.resolve(), npm))


if __name__ == "__main__":
    main()
