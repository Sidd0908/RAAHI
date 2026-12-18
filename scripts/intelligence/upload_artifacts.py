"""Gzip the compiled delay distributions and upload them to the stack's artifacts bucket.

Usage (from the repository root, after build_delay_distributions.py and sam deploy):

    python scripts/intelligence/upload_artifacts.py --bucket <ArtifactsBucket output>

It writes data/compiled/upload/<name>.gz (gitignored with data/compiled) and copies each file
to s3://<bucket>/v<ARTIFACT_VERSION>/<name>.gz with the AWS CLI, using whatever credentials
the CLI already has (for example from `aws login`). Use --dry-run to only build the files.
The evaluate_trips Lambda reads them on its next cold start, or on its next run if an
earlier load failed.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.distributions import ARTIFACT_VERSION  # noqa: E402
from raahi.intelligence.evaluator import ARTIFACT_FILES  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--bucket", help="ArtifactsBucket name from the stack outputs")
    parser.add_argument("--compiled-dir", type=Path, default=REPO_ROOT / "data/compiled")
    parser.add_argument("--region", default="ap-southeast-2")
    parser.add_argument("--dry-run", action="store_true", help="build the .gz files but do not upload")
    args = parser.parse_args(argv)
    if not args.dry_run and not args.bucket:
        parser.error("--bucket is required unless --dry-run")

    meta = json.loads((args.compiled_dir / "delay_quantiles.json").read_text(encoding="utf-8"))["meta"]
    version = meta.get("artifact_version")
    if version != ARTIFACT_VERSION:
        print(f"Compiled artifacts are version {version}, code expects {ARTIFACT_VERSION}. "
              "Rebuild with scripts/intelligence/build_delay_distributions.py first.", file=sys.stderr)
        return 1

    out_dir = args.compiled_dir / "upload"
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"v{ARTIFACT_VERSION}/"
    aws = shutil.which("aws")
    if not args.dry_run and aws is None:
        print("AWS CLI not found on PATH.", file=sys.stderr)
        return 1

    for name in ARTIFACT_FILES:
        src = args.compiled_dir / name
        raw = src.read_bytes()
        gz = out_dir / f"{name}.gz"
        gz.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))
        print(f"{name}: {len(raw) / 1e6:.1f} MB -> {gz.stat().st_size / 1e6:.1f} MB gz, "
              f"sha256 {hashlib.sha256(raw).hexdigest()[:12]}")
        if args.dry_run:
            continue
        dest = f"s3://{args.bucket}/{prefix}{name}.gz"
        subprocess.run([aws, "s3", "cp", str(gz), dest, "--region", args.region,
                        "--content-type", "application/gzip", "--only-show-errors"], check=True)
        print(f"  uploaded to {dest}")
    if not args.dry_run:
        print(f"Done. The Lambda reads s3://{args.bucket}/{prefix} (ArtifactsPrefix parameter).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
