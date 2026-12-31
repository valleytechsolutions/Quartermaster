"""Export optional ADSBee component with reviewed native AIR transport sources.

Pairing and encryption code are reused unchanged. Lifecycle and SDK callback
adaptations are exact-match checked before writing. A manifest records hashes.
"""
import argparse
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
NATIVE = HERE.parent / "quartermaster-node" / "main"
SOURCES = ("air.c", "radio.c", "wire.c", "proto.c", "observation_clock.c",
           "node.h", "wire.h", "proto.h", "profile.h", "observation_clock.h")

def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("Native transport changed; review component adaptation")
    return text.replace(old, new, 1)

def adapt(name, text):
    if name == "node.h":
        text = replace_once(text, "void air_init(size_t outbox);", "bool air_init(size_t outbox);")
    if name == "air.c":
        text = replace_once(text, '#include "node.h"', '#include "node.h"\nextern void qm_adsbee_link_lost(void);')
        text = replace_once(text, '    node_erase("air");', '    node_erase("air");\n    qm_adsbee_link_lost();')
        text = replace_once(text, "    radio_stop();\n    led_blink(BLINK_OFF);", "    radio_stop();\n    have_kp = false;\n    led_blink(BLINK_OFF);")
        text = replace_once(text, "void air_init(size_t cap)", "bool air_init(size_t cap)")
        text = replace_once(text, "    assert(out_lock && radio_lock);", """    if (!out_lock || !radio_lock) {
        if (out_lock) vSemaphoreDelete(out_lock);
        if (radio_lock) vSemaphoreDelete(radio_lock);
        out_lock = radio_lock = NULL;
        return false;
    }""")
        text = replace_once(text, "    wire_air_init(&st, paired, pair.home);\n}\n\nvoid air_begin", """    wire_air_init(&st, paired, pair.home);
    return true;
}

void air_release_init(void)
{
    if (task) return;
    if (out_lock) vSemaphoreDelete(out_lock);
    if (radio_lock) vSemaphoreDelete(radio_lock);
    out_lock = radio_lock = NULL;
}

void air_retire_records(void)
{
    xSemaphoreTake(out_lock, portMAX_DELAY);
    if (out.len) ++node.dropped;
    out.len = out.sent = out.sent_n = out.tries = 0;
    ++out.seq;
    xSemaphoreGive(out_lock);
}

void air_begin""")
        text = replace_once(text, """        xSemaphoreTake(radio_lock, portMAX_DELAY);
        if (!paired) {""", """        xSemaphoreTake(radio_lock, portMAX_DELAY);
        if (node.role != ROLE_AIR) {
            xSemaphoreGive(radio_lock);
            continue;
        }
        if (!paired) {""")
    if name == "radio.c":
        text = replace_once(text, '#include "esp_now.h"', '#include "esp_now.h"\n#include "esp_idf_version.h"')
        text = replace_once(text, "static void on_sent(const esp_now_send_info_t *info, esp_now_send_status_t status)", """#if ESP_IDF_VERSION < ESP_IDF_VERSION_VAL(5, 5, 0)
static void on_sent(const uint8_t *info, esp_now_send_status_t status)
#else
static void on_sent(const esp_now_send_info_t *info, esp_now_send_status_t status)
#endif""")
        text += """
/* AIR has stopped and the sender relinquished its lifecycle lock. */
void radio_dispose(void)
{
    listening = false;
    if (!started) return;
    esp_now_unregister_recv_cb();
    esp_now_unregister_send_cb();
    esp_now_deinit();
    radio_drain();
    started = false;
    if (rx) vRingbufferDeleteWithCaps(rx);
    if (sent) vSemaphoreDelete(sent);
    rx = NULL;
    sent = NULL;
    memset(&tx, 0, sizeof(tx));
    frame_max = WIRE_FRAME_MAX;
    radio_kp_free();
}
"""
    return text

def export(destination):
    destination = Path(destination).resolve()
    data, origin = {}, {}
    for name in SOURCES:
        raw = (NATIVE / name).read_bytes()
        text = raw.decode("utf-8").replace("\r\n", "\n")
        data[name] = adapt(name, text).encode()
        origin[name] = hashlib.sha256(raw).hexdigest()
    for name in ("adapter.c", "record.c", "record.h", "include/qm_adsbee.h", "CMakeLists.txt", "Kconfig"):
        data[name] = (HERE / name).read_text(encoding="utf-8").encode()
    data["LICENSE"] = (HERE.parent.parent / "LICENSE").read_bytes()
    for name, raw in data.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    receipt = {"origin": "Quartermaster native AIR implementation; GPL-3.0-only",
               "native_source_sha256": origin,
               "component_sha256": {name: hashlib.sha256(raw).hexdigest() for name, raw in data.items()}}
    (destination / "SOURCE.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return receipt

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    export(parser.parse_args().destination)
