"""Node status and assignments share the same physical ESP32 band boundary."""

from copy import deepcopy

import pytest

from quartermaster.nodes import esp32
from quartermaster.radio import planner
from tests.test_wireless_channel_shares import rig


@pytest.mark.parametrize("board,dual", [("c5", True), ("c5-8mb", True), ("stamp-c5", True),
    ("scout-c5", True), ("c3", False), ("c6", False), ("s3", False),
    ("unknown", False), ("c5-s3", False), ("", False)])
@pytest.mark.parametrize("selected", ["auto", "2.4", "5"])
def test_advertised_bands_cannot_overstate_status_or_bypass_saved_scope(board, dual, selected):
    manager, _, _, _, leaves = rig((board,))
    leaf = leaves[0]
    manager._entry(leaf.node_id)["wifi_band"] = selected
    saved, hello = deepcopy(manager.configured), deepcopy(leaf.hello)
    manager._key = None
    manager._replan()
    physical = {"wifi24", "wifi5"} if dual else {"wifi24"}
    shown = set(manager.node(leaf.node_id)["capabilities"])
    assert shown & {"wifi24", "wifi5", "wifi6"} == physical
    assert {"ble", "espnow", "coord1"} <= shown
    allowed = {"2.4", "5"} if dual else {"2.4"}
    if selected != "auto":
        allowed &= {selected}
    plan = manager.plans[leaf.node_id]
    assert {band for band, _ in planner.share_of(plan)} == allowed
    assert {cap for cap in manager.scan_capabilities(leaf.node_id) if cap.startswith("wifi")} == {
        "wifi24" if band == "2.4" else "wifi5" for band in allowed}
    assert manager.configured == saved and leaf.hello == hello
    assert leaf.node_id in manager._members()  # Other ESP32 families remain supported.


@pytest.mark.parametrize("hello", [None, {}, {"board": "c5", "capabilities": None},
    {"board": "c5", "capabilities": "wifi24+wifi5"}, {"board": "c5", "capabilities": ("wifi5", {})}])
def test_malformed_capability_shapes_cannot_invent_native_radio_support(hello):
    assert esp32.native_capabilities(hello) == ()


@pytest.mark.parametrize("board", [None, [], 5, {"chip": "c5"}])
def test_malformed_family_never_inherits_the_legacy_c5_led_default(board):
    hello = {"board": board, "capabilities": ("wifi24", "wifi5", "wifi6", "ble")}
    assert set(esp32.native_capabilities(hello)) == {"wifi24", "ble"}


@pytest.mark.parametrize("board,advertised,expected", [
    ("c5", ("wifi24", "ble"), {"wifi24", "ble"}),
    ("c5", ("wifi5",), {"wifi5"}),
    ("unknown", ("wifi5", "wifi6", "ble"), {"ble"}),
    ("s3", ("wifi6",), set()),
])
def test_family_ceiling_never_adds_unadvertised_bands(board, advertised, expected):
    assert set(esp32.native_capabilities({"board": board, "capabilities": advertised})) == expected


def test_external_six_ghz_receiver_status_stays_independent_of_native_esp32_policy():
    manager, owner, _, _, leaves = rig()
    leaf = leaves[0]
    leaf.hello.update(firmware="jcmk6g", capabilities=("wifi6", "block"))
    manager._key = None
    manager._replan()
    assert manager.node(leaf.node_id)["capabilities"] == ["wifi6", "block"]
    assert "wifi6" not in manager.scan_capabilities(leaf.node_id)
    assert manager.channel_participants(owner) == ()
    assert manager._entry(leaf.node_id) is not None
