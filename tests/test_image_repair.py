"""Image-only repairs preserve the immutable application and both publication gates."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from tools import image_repair


ROOT = Path(__file__).resolve().parents[1]
APP, BUILDER = "a" * 40, "b" * 40
TAG, RUN = "pi-v1.5.14", 123


@pytest.fixture
def repository(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("needs git")
    monkeypatch.chdir(tmp_path)
    def command(*args):
        return subprocess.check_output(["git", *args], text=True).strip()
    command("init", "-q")
    command("config", "user.name", "Test")
    command("config", "user.email", "test@example.invalid")
    command("config", "core.autocrlf", "false")
    Path("tools").mkdir()
    Path("tools/build_image.sh").write_text("original builder\n")
    Path("quartermaster").mkdir()
    Path("quartermaster/app.py").write_text("unchanged runtime\n")
    command("add", ".")
    command("commit", "-qm", "tagged app")
    app = command("rev-parse", "HEAD")
    command("tag", TAG)
    return tmp_path, command, app


@pytest.mark.parametrize("path", ["quartermaster/app.py", "packaging/image/boot_config.py",
                                   "tools/build_deb.py", "tools/boot_image.sh", "app-builder.json",
                                   ".github/workflows/release.yml"])
def test_repair_refuses_changed_app_or_other_image_inputs(repository, path):
    directory, command, app = repository
    target = directory / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("changed input\n")
    command("add", ".")
    command("commit", "-qm", "unsafe repair")
    builder = command("rev-parse", "HEAD")
    command("checkout", "-q", app)
    with pytest.raises(ValueError, match="changes tagged inputs"):
        image_repair.main(["prepare", "--builder", builder])
    assert Path("tools/build_image.sh").read_text() == "original builder\n"


def test_prepare_copies_only_the_validated_builder_and_never_changes_head(repository):
    directory, command, app = repository
    Path("tools/build_image.sh").write_text("repaired builder\n")
    Path("docs").mkdir()
    Path("docs/repair.md").write_text("repair documentation\n")
    command("add", ".")
    command("commit", "-qm", "builder repair")
    builder = command("rev-parse", "HEAD")
    command("checkout", "-q", app)
    image_repair.main(["prepare", "--builder", builder])
    assert command("rev-parse", "HEAD") == app
    assert command("diff", "--name-only") == "tools/build_image.sh"
    assert Path("tools/build_image.sh").read_text() == "repaired builder\n"
    assert not Path("docs/repair.md").exists()
    with pytest.raises(ValueError, match="exact commit"):
        image_repair.checked_source("HEAD")


def test_repair_cannot_hide_a_removed_runtime_file_as_a_documentation_rename(repository):
    directory, command, app = repository
    (directory / "docs").mkdir()
    command("mv", "quartermaster/app.py", "docs/app.py")
    command("commit", "-qm", "move runtime into documentation")
    builder = command("rev-parse", "HEAD")
    command("checkout", "-q", app)
    with pytest.raises(ValueError, match="changes tagged inputs"):
        image_repair.checked_source(builder)


def parts(tmp_path, monkeypatch):
    monkeypatch.setattr(image_repair, "checked_source", lambda builder: APP)
    monkeypatch.setattr(image_repair, "git", lambda *args: APP)
    result = []
    for hat in image_repair.HATS:
        name = image_repair.image_name(TAG, hat)
        (tmp_path / name).write_bytes(hat.encode())
        row = dict(schema=1, repaired=True, app_tag=TAG, app_commit=APP, builder_commit=BUILDER,
                   workflow_commit=BUILDER, workflow_run_id=RUN,
                   package_name=image_repair.package_name(TAG), package_sha256="d" * 64,
                   images={name: hashlib.sha256(hat.encode()).hexdigest()})
        path = tmp_path / (name + ".provenance")
        path.write_text(json.dumps(row))
        result.append(path)
    return result


def test_receipt_combines_only_matching_images_and_records_the_package(tmp_path, monkeypatch):
    records = parts(tmp_path, monkeypatch)
    row = image_repair.combine(records, builder=BUILDER, tag=TAG, run=RUN)
    assert len(row["images"]) == 2 and row["package_sha256"] == "d" * 64
    assert row["builder_commit"] == row["workflow_commit"] == BUILDER
    assert row["app_commit"] == APP and row["workflow_run_id"] == RUN


def test_combine_cli_accepts_the_exact_workflow_argument_order(tmp_path, monkeypatch):
    records = parts(tmp_path, monkeypatch)
    output = tmp_path / "image-build.json"
    image_repair.main(["combine", "--builder", BUILDER, "--tag", TAG, "--run", str(RUN),
                       "--out", str(output), *map(str, records)])
    assert len(json.loads(output.read_text())["images"]) == 2


@pytest.mark.parametrize("field", ["app_commit", "builder_commit", "workflow_commit", "workflow_run_id",
                                   "package_name", "package_sha256", "app_tag"])
def test_receipt_rejects_mixed_provenance(tmp_path, monkeypatch, field):
    records = parts(tmp_path, monkeypatch)
    row = json.loads(records[1].read_text())
    row[field] = "different"
    records[1].write_text(json.dumps(row))
    with pytest.raises(ValueError, match="disagrees"):
        image_repair.combine(records, builder=BUILDER, tag=TAG, run=RUN)


def test_receipt_rejects_missing_duplicate_or_changed_image(tmp_path, monkeypatch):
    records = parts(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="Both image"):
        image_repair.combine(records[:1], builder=BUILDER, tag=TAG, run=RUN)
    with pytest.raises(ValueError, match="Duplicate"):
        image_repair.combine([records[0], records[0]], builder=BUILDER, tag=TAG, run=RUN)
    records[0].with_name(image_repair.image_name(TAG, "st7735-128")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum differs"):
        image_repair.combine(records, builder=BUILDER, tag=TAG, run=RUN)


def test_dispatch_repair_keeps_the_paired_gates_and_tagged_package_path():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pi-images.yml").read_text())
    jobs = workflow["jobs"]
    assert jobs["publish"]["needs"] == ["release", "image", "boot"]
    assert jobs["boot"]["needs"] == ["release", "image"]
    pick = jobs["release"]["steps"][0]["run"]
    assert '[ "$EVENT" = workflow_dispatch ]' in pick and '[ "$PRACTICE" != true ]' in pick
    assert '[ -n "$REQUESTED" ]' in pick
    image_steps = {step.get("name"): step for step in jobs["image"]["steps"]}
    assert image_steps["Build the Pi package from this branch"]["if"] == "inputs.practice"
    assert "sha256sum --check --ignore-missing --strict SHA256SUMS" in image_steps["Wait for the Pi package"]["run"]
    assert image_steps["Apply the constrained image-builder repair"]["if"] == "inputs.repair_builder"
    assert "*.provenance" in str(jobs["image"]["steps"])


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs Unix notification FIFOs")
@pytest.mark.parametrize("fails", [False, True])
def test_gpio_probe_private_fifo_and_cleanup_on_success_or_import_failure(tmp_path, fails):
    text = (ROOT / "tools/build_image.sh").read_text()
    probe = re.search(r'-- python3 -c \'\n(import atexit.*?)\' 2>&1 \| tail -n 1\)" ok', text, re.S).group(1)
    # Execute the real probe setup, then emulate lgpio's import-time FIFO side effect.
    setup = probe.split("import gpiod\n", 1)[0]
    runtime, launch = tmp_path / "runtime", tmp_path / "launch"
    runtime.mkdir()
    launch.mkdir()
    receipt = tmp_path / "receipt"
    script = setup + '''
from pathlib import Path
import stat
assert Path.cwd().parent == Path(os.environ["TMPDIR"])
assert stat.S_IMODE(Path.cwd().stat().st_mode) == 0o700
assert "LG_WD" not in os.environ
os.mkfifo(".lgd-nfy-3")
Path(os.environ["RECEIPT"]).write_text(str(Path.cwd()))
if os.environ["FAIL"] == "1":
    raise ImportError("required GPIO module unavailable")
print("ok")
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=launch,
                            env=dict(os.environ, TMPDIR=str(runtime), LG_WD=str(launch),
                                     RECEIPT=str(receipt), FAIL=str(int(fails))),
                            capture_output=True, text=True, timeout=15)
    assert receipt.is_file(), result.stderr
    assert not Path(receipt.read_text()).exists()
    assert not list(runtime.iterdir()) and not list(launch.iterdir())
    assert (result.returncode != 0) is fails
    assert (result.stdout.strip() == "ok") is not fails
