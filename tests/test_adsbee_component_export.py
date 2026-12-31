"""Check the optional component export and retired transport-record lifetime."""

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "adsbee-node"
NATIVE = ROOT / "firmware" / "quartermaster-node" / "main"


def exporter():
    spec = importlib.util.spec_from_file_location("adsbee_component_export", FIRMWARE / "export_component.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def function(source, prefix):
    start = source.index(prefix)
    brace = source.index("{", start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[start:end]


def test_component_manifest_matches_export_and_native_origins(tmp_path):
    module = exporter()
    destination = tmp_path / "component"
    result = module.export(destination)
    assert json.loads((destination / "SOURCE.json").read_text()) == result
    for name, digest in result["native_source_sha256"].items():
        assert hashlib.sha256((NATIVE / name).read_bytes()).hexdigest() == digest
    for name, digest in result["component_sha256"].items():
        assert hashlib.sha256((destination / name).read_bytes()).hexdigest() == digest
    for name in set(module.SOURCES) - {"air.c", "radio.c", "node.h"}:
        assert (destination / name).read_text() == (NATIVE / name).read_text()
    assert (destination / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert not any(path.suffix in {".bin", ".elf"} for path in destination.rglob("*"))


def test_export_refuses_ambiguous_or_missing_adaptation_anchors():
    module = exporter()
    with pytest.raises(ValueError):
        module.replace_once("anchor anchor", "anchor", "new")
    with pytest.raises(ValueError):
        module.replace_once("different", "anchor", "new")


def test_retired_outbox_rejects_late_ack_and_preserves_new_session_data(tmp_path):
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        pytest.skip("A C compiler is required for portable firmware validation")
    module = exporter()
    adapted = module.adapt("air.c", (NATIVE / "air.c").read_text())
    retire = function(adapted, "void air_retire_records(void)")
    source = r'''
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "wire.h"
static wire_out_t out;
static struct { uint32_t dropped; } node;
static int out_lock, held;
#define portMAX_DELAY 100
static int xSemaphoreTake(int lock, unsigned wait) {
    assert(lock == out_lock && wait == portMAX_DELAY && !held); held = 1; return 1;
}
static void xSemaphoreGive(int lock) { assert(lock == out_lock && held); held = 0; }
'''
    source += retire
    source += r'''
int main(void) {
    uint8_t storage[1024], frame[1400];
    const char old[] = "@D,old", fresh[] = "@D,fresh";
    wire_data_t header = {.now=1000,.session=1};
    wire_out_init(&out, storage, sizeof(storage), UINT32_MAX);
    assert(wire_out_add(&out, 1000, old, sizeof(old)-1) == 0);
    assert(wire_out_frame(&out, frame, sizeof(frame), &header) > 0);
    assert(out.sent && out.len);
    air_retire_records();
    assert(!held && !out.len && !out.sent && !out.sent_n && !out.tries);
    assert(out.seq == 0 && out.buf == storage && out.cap == sizeof(storage) && node.dropped == 1);
    assert(wire_out_add(&out, 1000, fresh, sizeof(fresh)-1) == 0);
    assert(wire_out_frame(&out, frame, sizeof(frame), &header) > 0);
    size_t retained = out.len;
    wire_out_ack(&out, UINT32_MAX, 0);
    assert(out.len == retained && out.sent);
    wire_out_ack(&out, 0, 0);
    assert(!out.len);
    air_retire_records();
    assert(node.dropped == 1 && out.seq == 2);
    return 0;
}
'''
    source_path, output = tmp_path / "retire.c", tmp_path / "retire-test"
    source_path.write_text(source)
    # Existing native wire.c uses a fallthrough attribute unsupported by older
    # host GCCs. Keep strict warnings on the new adaptation while compiling that
    # unchanged dependency separately.
    wire_object = tmp_path / "wire.o"
    subprocess.run([compiler, "-std=c11", "-Wall", "-Wextra", "-I", str(NATIVE),
                    "-c", str(NATIVE / "wire.c"), "-o", str(wire_object)],
                   check=True, capture_output=True, timeout=30)
    subprocess.run([compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(NATIVE),
                    str(source_path), str(wire_object), str(NATIVE / "proto.c"), "-o", str(output)],
                   check=True, capture_output=True, timeout=30)
    subprocess.run([str(output)], check=True, capture_output=True, timeout=10)
