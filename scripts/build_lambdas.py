#!/usr/bin/env python3
"""Build the Lambda deployment package.

    build/tools.zip   the contact_tools package. Pure Python, nothing beyond the boto3
                      the runtime provides, so one zip serves every function and
                      either architecture.

The zip is reproducible: entries are sorted and timestamps and permissions are fixed,
so the same source gives the same bytes and `terraform plan` shows a change only when
the code changed.

Usage: build_lambdas.py [--out build]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "contact_tools"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "build")
    args = parser.parse_args()

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    target = out / "tools.zip"
    sources = sorted(path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sources:
            info = zipfile.ZipInfo(f"contact_tools/{path.relative_to(PACKAGE).as_posix()}", date_time=FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())

    data = target.read_bytes()
    manifest = {"tools.zip": {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "files": len(sources)}}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"tools.zip  {len(data):,} bytes  {len(sources)} files  sha256 {manifest['tools.zip']['sha256'][:16]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
