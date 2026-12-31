"""Build an allowlisted source ZIP without local metadata. Never publish."""

import argparse
import hashlib
import re
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import local_paths

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".github/workflows/checks.yml",
    ".gitignore",
    "LICENSE",
    "README.md",
    "SKILL.md",
    "agents/openai.yaml",
    "github-tidy",
    "references/operation.md",
    "scripts/change.py",
    "scripts/demo.py",
    "scripts/inspect_history.py",
    "scripts/local_paths.py",
    "scripts/package_release.py",
    "scripts/plan.py",
    "scripts/service.py",
    "scripts/test_tidy.py",
    "scripts/tidy.py",
)


def build(root, out):
    root = root.resolve()
    files = {}
    for name in FILES:
        path = root / name
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"Expected a regular, unlinked source file at {name}")
        files[name] = path.read_bytes()
    match = re.search(
        rb'version="%\(prog\)s (\d+\.\d+\.\d+)"', files["scripts/tidy.py"]
    )
    if not match:
        raise ValueError("CLI version missing")
    out = local_paths.writable_directory(out)
    out.mkdir(parents=True, mode=0o700, exist_ok=True)
    archive = out / ("github-tidy-" + match[1].decode() + ".zip")
    check = archive.with_suffix(".zip.sha256")
    if check.exists() or check.is_symlink():
        raise FileExistsError(check)
    with ZipFile(archive, "x") as z:
        for name, data in sorted(files.items()):
            info = ZipInfo("github-tidy/" + name)
            info.create_system = 3
            mode = 0o755 if name == "github-tidy" else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            z.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=9)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with check.open("x", encoding="ascii") as f:
        f.write(f"{digest}  {archive.name}\n")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="new or empty output directory")
    print(build(ROOT, parser.parse_args().directory))
