"""Build the local, framework-dependent C3.1 experience. No distribution or publish step."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from importlib import metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BUILDS = ROOT / "desktop/bin/C31-Dev"
PYTHON = ROOT / ".venv/Scripts/python.exe"


def output(*cmd: str) -> str:
    return subprocess.check_output(cmd, cwd=ROOT, encoding="utf-8").strip()


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def inputs(folder: Path) -> dict[str, str]:
    tracked = output("git", "ls-files", "-z", "--", "backend", "desktop", "frontend",
                     "README.md", "快速开始.html", "scripts/build_desktop_preview.py")
    paths = {ROOT / name for name in tracked.split("\0") if name and "tests" not in Path(name).parts}
    paths.update([PYTHON, ROOT / "frontend/dist/index.html"])
    for name in ("mermaid/dist/mermaid.min.js", "echarts/dist/echarts.min.js",
                 "katex/dist/katex.min.js", "playwright-core/package.json"):
        paths.add(ROOT / "frontend/node_modules" / name)
    paths.update(p for p in (ROOT / "frontend/dist").rglob("*") if p.is_file())
    paths.update(p for p in folder.rglob("*") if p.is_file() and p.name != "build.json")
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(paths)}


def dependencies() -> dict[str, str]:
    versions = {}
    for line in (ROOT / "backend/requirements.txt").read_text("utf-8").splitlines():
        if "==" not in line or line.startswith("#"):
            continue
        name, expected = line.split(";", 1)[0].strip().split("==", 1)
        actual = metadata.version(name)
        if actual != expected:
            raise SystemExit(f"{name} 应为 {expected}，当前为 {actual}。请核对项目虚拟环境。")
        versions[name] = actual
    return versions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Check an existing preview against this checkout")
    args = parser.parse_args()
    if Path(sys.executable).resolve() != PYTHON.resolve() or sys.platform != "win32":
        raise SystemExit("请在 Windows 下使用项目 .venv/Scripts/python.exe 运行。")
    revision = output("git", "rev-parse", "HEAD")
    versions = dependencies()
    if args.verify:
        folder = args.verify.resolve()
        if folder.parent != BUILDS.resolve():
            raise SystemExit("请选择 desktop/bin/C31-Dev 下的构建目录。")
        previous = json.loads((folder / "build.json").read_text("utf-8"))
        current = inputs(folder)
        changed = [p for p in current.keys() | previous["sha256"].keys()
                   if current.get(p) != previous["sha256"].get(p)]
        if changed or previous["revision"] != revision or previous["dependencies"] != versions:
            raise SystemExit(f"版本、依赖或文件摘要不匹配，请重新构建。差异文件 {sorted(changed)[:8]}")
        print(f"Verified {revision} · {len(current)} SHA-256 · {len(versions)} Python dependencies")
        return

    if output("git", "status", "--porcelain"):
        raise SystemExit("请先核对工作区并提交需要交付的改动，以便准确标记构建版本。")
    # Use a new output for every build and never overwrite an older preview.
    folder = BUILDS / revision[:7]
    if folder.exists():
        folder = BUILDS / f"{revision[:7]}-{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True)
    subprocess.run(["npm.cmd", "--prefix", "frontend", "run", "build"], cwd=ROOT, check=True)
    subprocess.run(["dotnet", "build", "desktop/ExamNotebook.csproj", "-c", "Release", "--no-restore",
                    "-p:C31Preview=true", "-p:DebugType=None", "-p:SourceRevisionId=" + revision,
                    "-o", str(folder)], cwd=ROOT, check=True)
    help_file = "快速开始.html"
    shutil.copyfile(ROOT / help_file, folder / help_file)
    guide = (ROOT / "desktop/preview/README.md").read_text("utf-8")
    guide = guide.replace("../../" + help_file, help_file).replace("版本目录", folder.name)
    (folder / "README.md").write_text(guide, encoding="utf-8")
    if output("git", "rev-parse", "HEAD") != revision or output("git", "status", "--porcelain"):
        raise SystemExit("构建期间工作区已变化，请重新构建。")
    manifest = {
        "product": "ExamNotebook C3.1 开发体验版",
        "revision": revision,
        "workspace": str(ROOT),
        "branch": output("git", "branch", "--show-current"),
        "builtUtc": datetime.now(timezone.utc).isoformat(),
        "python": sys.version.split()[0],
        "dependencies": versions,
        "dotnetSdk": output("dotnet", "--version"),
        "dotnetDesktop": [line.split()[1] for line in output("dotnet", "--list-runtimes").splitlines()
                          if line.startswith("Microsoft.WindowsDesktop.App ")],
        "node": output("node", "--version"),
        "sha256": inputs(folder),
    }
    (folder / "build.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(folder / "ExamNotebook.exe")


if __name__ == "__main__":
    main()
