"""Build an independent install tree from a managed CPython + pinned wheel records."""
import base64
import hashlib
from importlib import metadata
from pathlib import Path
import shutil
import subprocess
import sys

PROJECT = Path(__file__).resolve().parents[1]


def copy(source: Path, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def copy_python(dest: Path, base: Path):
    if sys.version_info[:3] != (3, 12, 14) or sys.maxsize <= 2**32:
        raise RuntimeError("Require CPython 3.12.14 x64")
    # Never copy a venv, pyvenv.cfg, a site directory, or console-script launchers.
    for filename in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll",
                     "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        copy(base / filename, dest / filename)
    for directory in ("DLLs", "Lib", "tcl"):
        shutil.copytree(base / directory, dest / directory,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages", "sitecustomize.py",
                                                     "usercustomize.py", "test", "idlelib", "ensurepip"))
    packages = dest / "Lib/site-packages"
    for line in (PROJECT / "backend/requirements.txt").read_text("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        name, version = line.split(";")[0].strip().split("==")
        dist = metadata.distribution(name)
        if dist.version != version or not dist.files:
            raise RuntimeError(f"Install the locked wheel for {name}=={version}")
        for entry in dist.files:
            if (".." in entry.parts or entry.is_absolute() or "__pycache__" in entry.parts
                    or entry.suffix in {".pyc", ".pyo"} or entry.name in {"direct_url.json", "uv_cache.json"}):
                continue
            if entry.suffix == ".pth" and entry.name != "pywin32.pth":
                raise RuntimeError(f"Unexpected startup file in {name}")
            source = Path(dist.locate_file(entry))
            if entry.hash:
                with source.open("rb") as f:
                    digest = hashlib.file_digest(f, entry.hash.mode).digest()
                if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != entry.hash.value:
                    raise RuntimeError(f"Wheel checksum mismatch: {name} {entry}")
            elif entry.name != "RECORD":
                raise RuntimeError(f"Unverified wheel file: {name} {entry}")
            copy(source, packages / entry)


def package(out: Path, base: Path, node: Path):
    if not out.is_dir() or (out / "runtime").exists():
        raise RuntimeError("Use a fresh staging directory")
    copy_python(out / "runtime/python", base)
    copy(node, out / "runtime/node/node.exe")
    if (node.parent / "LICENSE").is_file():
        copy(node.parent / "LICENSE", out / "runtime/node/LICENSE")
    for file in ("sidecar.py", "personal_host.py", "system-browser.cjs"):
        copy(PROJECT / "desktop" / file, out / "desktop" / file)
    # Do not collect local experiments, settings or synthetic fixtures.
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "backend"], cwd=PROJECT)
    for path in tracked.decode("utf-8").split("\0"):
        rel = Path(path)
        if "tests" not in rel.parts and rel.suffix in {".py", ".ps1", ".md", ".css", ".mjs", ".txt"}:
            copy(PROJECT / rel, out / rel)
    shutil.copytree(PROJECT / "frontend/dist", out / "frontend/dist")
    # Offline HTML verification and slide graphics import these exact paths.
    modules = Path("frontend/node_modules")
    for folder in ("playwright-core", "katex/dist"):
        shutil.copytree(PROJECT / modules / folder, out / modules / folder,
                        ignore=shutil.ignore_patterns(".local-browsers", ".cache"))
    for file in ("mermaid/dist/mermaid.min.js", "echarts/dist/echarts.min.js"):
        copy(PROJECT / modules / file, out / modules / file)
    for lib in ("mermaid", "echarts", "katex"):
        for license_file in (PROJECT / modules / lib).glob("LICENSE*"):
            target = out / license_file.relative_to(PROJECT)
            if license_file.is_file():
                copy(license_file, target)
            else:
                shutil.copytree(license_file, target)
    (out / "portable.json").write_text('{"python":"3.12.14","platform":"win-x64"}\n', "ascii")


if __name__ == "__main__":
    package(*(Path(a).resolve() for a in sys.argv[1:]))
