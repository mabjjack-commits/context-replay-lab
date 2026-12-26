"""Offline packaging smoke test. Run from a clean checkout with build tools installed."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "context_replay_lab"
EXAMPLES = {"examples/adapter.py", "examples/handoff.json"}


def run(cwd, *args, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, timeout=120, **kwargs).stdout


def build(source, output, kind):
    # Separate processes keep setuptools state from one build out of the next.
    output.mkdir()
    run(source, sys.executable, "-I", "-c",
        f"import setuptools.build_meta as b, sys; b.build_{kind}(sys.argv[1])", output)
    artifact, = output.glob("*.tar.gz" if kind == "sdist" else "*.whl")
    return artifact


def check_files(label, actual, required, optional=()):
    missing = required - actual
    extra = actual - required - set(optional)
    if missing or extra:
        raise ValueError(f"{label}: missing {sorted(missing)}, unexpected {sorted(extra)}")


def unpack(sdist, dest, package):
    required = package | EXAMPLES | {
        "README.md", "LICENSE", "pyproject.toml", "MANIFEST.in",
        "tests/browser_check.py", "tests/check_distribution.py",
    } | {f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py")}
    generated = {"setup.cfg", "PKG-INFO"} | {
        f"{PACKAGE}.egg-info/{name}" for name in (
            "PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "top_level.txt"
        )
    }
    prefix = sdist.name.removesuffix(".tar.gz") + "/"
    with tarfile.open(sdist) as archive:
        members = {}
        for item in archive:
            if item.isdir():
                continue
            name = item.name.removeprefix(prefix)
            if not item.isfile() or not item.name.startswith(prefix) or name in members:
                raise ValueError(f"Invalid source member: {item.name}")
            members[name] = item
        check_files("sdist", set(members), required, generated)
        # Only materialize allowlisted regular files, including generated metadata.
        for name, item in members.items():
            data = archive.extractfile(item).read()
            if name in required and data != (ROOT / name).read_bytes():
                raise ValueError(f"Changed source file: {name}")
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)


def wheel_files(path, package):
    with zipfile.ZipFile(path) as wheel:
        files = {name: wheel.read(name) for name in wheel.namelist()}
        if len(files) != len(wheel.namelist()):
            raise ValueError("Duplicate wheel member")
    info = path.name.split("-py3-")[0] + ".dist-info/"
    metadata = {info + name for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt")}
    license_files = set(files) & {info + "LICENSE", info + "licenses/LICENSE"}
    if len(license_files) != 1 or files[next(iter(license_files))] != (ROOT / "LICENSE").read_bytes():
        raise ValueError("Missing or changed wheel license")
    check_files("wheel", set(files), package | metadata | license_files)
    for name in package:
        if files[name] != (ROOT / name).read_bytes():
            raise ValueError(f"Changed wheel file: {name}")
    return files


def check(work):
    package = {f"{PACKAGE}/{p.name}" for p in (ROOT / PACKAGE).glob("*.py")}
    package.update({f"{PACKAGE}/viewer.css", f"{PACKAGE}/viewer.js"})
    source = work / "unpacked"
    unpack(build(ROOT, work / "source", "sdist"), source, package)
    run(source, sys.executable, "-m", "unittest", "discover", "-s", "tests")
    direct = build(ROOT, work / "direct", "wheel")
    rebuilt = build(source, work / "rebuilt", "wheel")
    if direct.name != rebuilt.name or wheel_files(direct, package) != wheel_files(rebuilt, package):
        raise ValueError("The checkout and source distribution produced different wheels")

    run(work, sys.executable, "-m", "venv", "env")
    bin_dir = work / "env" / ("Scripts" if os.name == "nt" else "bin")
    run(work, bin_dir / "python", "-I", "-m", "pip", "--isolated", "install",
        "--no-index", "--no-deps", rebuilt)
    cli = bin_dir / "context-replay"
    raw = run(work, cli, "budget", "replay", "--format", "json", stdout=subprocess.PIPE)
    if json.loads(raw)["summary"]["exact"]["pass"] != 4:
        raise ValueError("Unexpected installed budget replay result")
    report = run(work, cli, "run", "--suite", source / "examples/handoff.json",
                 "--window", "1", "--format", "json", stdout=subprocess.PIPE)
    run(work, cli, "view", "-", input=report, stdout=subprocess.DEVNULL)
    print(f"Verified source distribution, matching wheel contents and installed CLI: {rebuilt.name}")


if __name__ == "__main__":
    os.environ.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
