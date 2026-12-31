"""An aircraft leaf cannot certify an unrelated bridge or invent clock readiness."""
import shutil
import subprocess

import pytest

from quartermaster.nodes import aircraft
from tests.test_aircraft_nodes import BOOT, LEAF, frame, setup
from tests.test_aircraft_node_ui import app_for
from tests.test_node_startup import MAIN, function
from quartermaster.ui.screens import hardware


@pytest.mark.parametrize("missing", ["adsbrelay1", "obsclock1", "espnow"])
def test_wireless_aircraft_requires_explicit_bridge_contract(missing):
    manager, leaf, hub, clock = setup(air=True)
    hub.hello["capabilities"] = tuple(cap for cap in hub.hello["capabilities"] if cap != missing)
    hub.hello["firmware"] = "99.0.0"
    assert not manager.aircraft_available()
    assert manager.node(LEAF)["error"] == aircraft.BRIDGE_FIRMWARE
    assert manager.aircraft_status()["unsupported"] == 1
    feed = manager.aircraft_feed(object())
    assert leaf._observation_clock.session is None
    assert feed.status()["sources"] == feed.status()["ready"] == 0
    feed.close()


@pytest.mark.parametrize("board,transport", [
    ("c3", ""), ("c6", ""), ("s3", ""), ("scout-c5", ""),
    ("scout-c5", "scout-gpio-sync2w-v1"), ("c5", "scout-gpio-poll-v2"),
])
def test_unverified_bridge_profiles_cannot_become_ready(board, transport):
    manager, leaf, hub, clock = setup(air=True)
    hub.hello["board"], hub.transport = board, transport
    assert not manager.aircraft_available()
    expected = aircraft.SCOUT_UNSUPPORTED if board == "scout-c5" or transport else aircraft.BRIDGE_FIRMWARE
    assert manager.aircraft_status()["detail"] == expected
    assert manager.node(LEAF)["error"] == expected


def test_supported_link_can_request_first_clock_but_is_not_ready_from_hello():
    manager, leaf, hub, clock = setup(air=True)
    assert manager.aircraft_available()
    assert manager.aircraft_status()["ready"] == 0
    assert manager.aircraft_status()["detail"] == aircraft.CLOCK_IDLE
    feed = manager.aircraft_feed(object())
    assert feed.status()["detail"] == aircraft.CLOCK_WAIT
    assert feed.status()["ready"] == 0
    for stamp, uptime in ((100.0, 100000), (102.1, 102100)):
        clock.now = stamp
        hub._timing_tick(stamp)
        command = hub._outbox.popleft()
        assert b",CLOCK," in command
        hub._timing_sent(command, stamp)
        session, token, _, written = leaf._observation_clock.pending
        assert written
        clock.now += .01
        hub._line(frame(["R", LEAF, "@T", "1", session, token, BOOT, "%08x" % uptime]), clock())
    assert feed.status()["ready"] == 1 and manager.aircraft_status()["detail"] == ""
    clock.now += 6
    assert feed.status()["ready"] == 0 and feed.status()["detail"] == aircraft.CLOCK_WAIT
    feed.close()
    assert manager.aircraft_status()["ready"] == 0


@pytest.mark.parametrize("detail,sources", [(aircraft.BRIDGE_FIRMWARE, 0),
    (aircraft.SCOUT_UNSUPPORTED, 0), (aircraft.CLOCK_IDLE, 1), (aircraft.CLOCK_WAIT, 1)])
def test_hardware_never_labels_unconfirmed_aircraft_bridge_ready(detail, sources):
    app = app_for()
    app.nodes.aircraft_status = lambda: {"present": 1, "sources": sources, "ready": 0, "detail": detail}
    card = hardware.Hardware.aircraft_card(app, None)
    assert card["tag"] == "NODE" and str(card["detail"]) == detail
    assert not hardware.aircraft_nodes_ready(app)
    assert hardware.sky_ready(app) == (bool(sources), detail)


@pytest.mark.parametrize("c5,scout,clock", [(1, 0, 1), (0, 0, 1), (1, 1, 1), (1, 0, 0)])
def test_native_hello_advertises_relay_only_for_reviewed_profile(tmp_path, c5, scout, clock):
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("A native C compiler is required for capability validation")
    source = r'''
#include <assert.h>
#include <stdbool.h>
#include <string.h>
#include "proto.h"
#define NODE_FW "test-only"
#define CHIP_CAPS "wifi24+wifi5"
typedef struct {unsigned revision;} esp_chip_info_t;
static void esp_chip_info(esp_chip_info_t *c) {c->revision=100;}
static struct {bool no_ble,running;} node;
static const char node_id[13]="a0b1c2d3e402",legacy_node_id[13]="a0b1c2d3e402";
static unsigned flash_mb=8,psram_mb=0;
static const char *board="c5";
static void node_plan(proto_plan_t *p) {memset(p,0,sizeof(*p));memcpy(p->country,"US",3);}
'''
    source += function("main.c", "void node_hello(")
    source += r'''
int main(void) {
    proto_hello_t h;
    for (int disabled=0;disabled<2;disabled++) {
        node.no_ble=disabled;node_hello(&h);
        bool relay=strstr(h.caps,"+adsbrelay1")!=NULL;
        assert(relay==(CONFIG_IDF_TARGET_ESP32C5 && NODE_OBSERVATION_CLOCK && !NODE_SCOUT_BOARD));
        assert((strstr(h.caps,"+ble")!=NULL)==!disabled);
        assert(strstr(h.caps,"+espnow")!=NULL);
    }
    return 0;
}
'''
    path, binary = tmp_path / "hello.c", tmp_path / "hello"
    path.write_text(source)
    subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(MAIN),
                    "-DCONFIG_IDF_TARGET_ESP32C5=" + str(c5), "-DNODE_SCOUT_BOARD=" + str(scout),
                    "-DNODE_OBSERVATION_CLOCK=" + str(clock), "-DNODE_SCOUT_GPIO_FLOW=0",
                    str(path), "-o", str(binary)], check=True, capture_output=True, timeout=30)
    subprocess.run([str(binary)], check=True, capture_output=True, timeout=10)
