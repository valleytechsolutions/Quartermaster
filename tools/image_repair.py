#!/usr/bin/env python3
"""Apply a constrained image-builder repair and record immutable package provenance."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
TAG = re.compile(r"pi-v([0-9]+\.[0-9]+\.[0-9]+)\Z")
TOOLS = frozenset(("tools/build_image.sh", "tools/image_repair.py", "tools/release_status.py",
                   ".github/workflows/pi-images.yml"))
HATS = {"st7735-128": "1.44inch-lcd-hat", "st7789-240": "1.3inch-lcd-hat"}


def git(*args):
    return subprocess.check_output(["git", *args]).decode().strip()


def checked_source(builder):
    if not SHA.fullmatch(builder):
        raise ValueError("The image builder must be an exact commit")
    app = git("rev-parse", "HEAD")
    if git("rev-parse", builder + "^{commit}") != builder:
        raise ValueError("The builder commit does not match")
    changed = git("diff", "--no-renames", "--name-only", app, builder).splitlines()
    forbidden = [path for path in changed if path not in TOOLS and not path.startswith(("tests/", "docs/"))]
    if forbidden:
        raise ValueError("Image repair changes tagged inputs: " + ", ".join(forbidden))
    return app


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def package_name(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError("Invalid Pi release tag")
    return "quartermaster-pi_%s_all.deb" % match[1]


def image_name(tag, hat):
    package_name(tag)
    if hat not in HATS:
        raise ValueError("Unknown Waveshare image")
    return "quartermaster-pi-%s-waveshare-%s.img.xz" % (tag[4:], HATS[hat])


def capture(builder, tag, run, package, image, hat):
    app = checked_source(builder)
    if git("rev-parse", "refs/tags/" + tag + "^{commit}") != app:
        raise ValueError("The checked-out app does not match the requested tag")
    if run <= 0 or Path(package).name != package_name(tag) or Path(image).name != image_name(tag, hat):
        raise ValueError("Unexpected package, image or workflow run")
    version = subprocess.check_output(["dpkg-deb", "-f", str(package), "Version"], text=True).strip()
    if version != tag[4:]:
        raise ValueError("The package version does not match the requested tag")
    return dict(schema=1, repaired=True, app_tag=tag, app_commit=app, builder_commit=builder,
                workflow_commit=builder, workflow_run_id=run, package_name=Path(package).name,
                package_sha256=digest(package), images={Path(image).name: digest(image)})


def combine(parts, *, builder, tag, run):
    app = checked_source(builder)
    if git("rev-parse", "refs/tags/" + tag + "^{commit}") != app:
        raise ValueError("Publication checkout does not match the app tag")
    if len(parts) != 2:
        raise ValueError("Both image provenance records are required")
    result, images = None, {}
    for part in parts:
        path = Path(part)
        row = json.loads(path.read_text())
        proposed = row.pop("images", None)
        if not isinstance(proposed, dict) or len(proposed) != 1:
            raise ValueError("Each image must have one provenance record")
        if result is None:
            result = row
        if row != result:
            raise ValueError("Image provenance disagrees")
        for name, sha in proposed.items():
            if name in images or name not in {image_name(tag, hat) for hat in HATS}:
                raise ValueError("Duplicate or unexpected image")
            if not isinstance(sha, str) or not DIGEST.fullmatch(sha) or digest(path.with_name(name)) != sha:
                raise ValueError("Image provenance checksum differs")
            images[name] = sha
    expected = dict(schema=1, repaired=True, app_tag=tag, app_commit=app, builder_commit=builder,
                    workflow_commit=builder, workflow_run_id=run, package_name=package_name(tag))
    if set(result) != set(expected) | {"package_sha256"} or any(result[k] != v for k, v in expected.items()):
        raise ValueError("Image provenance has a different source or workflow")
    if not isinstance(result["package_sha256"], str) or not DIGEST.fullmatch(result["package_sha256"]):
        raise ValueError("Missing immutable package checksum")
    return dict(result, images=images)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "capture", "combine"))
    parser.add_argument("--builder", required=True)
    parser.add_argument("--tag")
    parser.add_argument("--run", type=int)
    parser.add_argument("--package", type=Path)
    parser.add_argument("--image", type=Path)
    parser.add_argument("--hat")
    parser.add_argument("--out", type=Path)
    parser.add_argument("parts", nargs="*")
    args = parser.parse_intermixed_args(argv)
    if args.action == "prepare":
        checked_source(args.builder)
        script = subprocess.check_output(["git", "show", args.builder + ":tools/build_image.sh"])
        Path("tools/build_image.sh").write_bytes(script)
        return
    if args.action == "capture":
        row = capture(args.builder, args.tag, args.run, args.package, args.image, args.hat)
    else:
        row = combine(args.parts, builder=args.builder, tag=args.tag, run=args.run)
    args.out.write_text(json.dumps(row, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
