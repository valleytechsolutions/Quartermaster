"""Run the real aircraft adapter with bounded RTOS and transport substitutes."""

from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "adsbee-node"
NATIVE = ROOT / "firmware" / "quartermaster-node" / "main"

STUBS = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <setjmp.h>
#include "proto.h"
#include "observation_clock.h"
#include "qm_adsbee.h"
#define pdTRUE 1
#define pdPASS 1
#define portMAX_DELAY 0xffffffff
#define pdMS_TO_TICKS(x) (x)
#define portMUX_INITIALIZER_UNLOCKED 0
#define ESP_OK 0
#define NVS_READWRITE 1
#define NVS_READONLY 0
typedef int nvs_handle_t;
typedef int esp_err_t;
typedef void *TaskHandle_t;
typedef struct { unsigned held; } *SemaphoreHandle_t;
typedef struct { unsigned capacity, size, count; unsigned char data[32768]; } *QueueHandle_t;
typedef struct { int lock; uint8_t role; bool running; uint32_t dropped; } node_t;
enum { ROLE_USB, ROLE_HUB, ROLE_AIR };
extern node_t node;
static unsigned created, freed, fail_allocation, fail_air_init, fail_task;
static unsigned air_starts, air_stops, radio_stops, air_releases, handovers, unpairs;
static unsigned clocks, aircraft_count, retired;
static uint32_t fake_ms = 10000;
static char aircraft_line[256];
static jmp_buf iteration;
static void *allocate(size_t size) {
    created++;
    if (created == fail_allocation) return NULL;
    return calloc(1, size);
}
static SemaphoreHandle_t xSemaphoreCreateMutex(void) { return allocate(sizeof(*((SemaphoreHandle_t)0))); }
static int xSemaphoreTake(SemaphoreHandle_t lock, uint32_t wait) {
    assert(lock);
    if (lock->held && !wait) return 0;
    assert(!lock->held); lock->held = 1; return pdTRUE;
}
static void xSemaphoreGive(SemaphoreHandle_t lock) { assert(lock && lock->held); lock->held = 0; }
static void vSemaphoreDelete(SemaphoreHandle_t lock) { assert(lock && !lock->held); free(lock); freed++; }
static QueueHandle_t xQueueCreate(unsigned count, unsigned size) {
    QueueHandle_t q = allocate(sizeof(*q));
    if (q) { q->capacity = count; q->size = size; assert(count * size <= sizeof(q->data)); }
    return q;
}
static int xQueueSend(QueueHandle_t q, const void *item, unsigned wait) {
    assert(q && !wait);
    if (q->count >= q->capacity) return 0;
    memcpy(q->data + q->count++ * q->size, item, q->size); return pdTRUE;
}
static int xQueueReceive(QueueHandle_t q, void *item, unsigned wait) {
    assert(q && !wait); if (!q->count) return 0;
    memcpy(item, q->data, q->size); q->count--;
    memmove(q->data, q->data + q->size, q->count * q->size); return pdTRUE;
}
static void xQueueReset(QueueHandle_t q) { assert(q); q->count = 0; }
static void vQueueDelete(QueueHandle_t q) { assert(q); free(q); freed++; }
static int xTaskCreate(void (*entry)(void *), const char *name, unsigned stack,
                       void *argument, unsigned priority, TaskHandle_t *task) {
    (void)entry; (void)name; (void)argument; assert(stack == 4096 && priority == 3);
    if (fail_task) return 0;
    *task = (void *)1; return pdPASS;
}
static void vTaskDelay(unsigned delay) { assert(delay == 50 || delay == 100); longjmp(iteration, 1); }
static int64_t esp_timer_get_time(void) { return (int64_t)fake_ms * 1000; }
static uint32_t esp_random(void) { return 0x12345678; }
static uint32_t esp_get_free_heap_size(void) { return 200000; }
static int nvs_open(const char *name, int mode, nvs_handle_t *handle) {
    (void)mode; assert(!strcmp(name, "qm_adsbee")); *handle = 1; return ESP_OK;
}
static int nvs_set_blob(nvs_handle_t h, const char *k, const void *v, size_t n) {
    (void)h;(void)k;(void)v;(void)n; return ESP_OK;
}
static int nvs_get_blob(nvs_handle_t h, const char *k, void *v, size_t *n) {
    (void)h;(void)k;(void)v;(void)n; return 1;
}
static int nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
static int nvs_erase_key(nvs_handle_t h, const char *k) { (void)h;(void)k; return ESP_OK; }
static void nvs_close(nvs_handle_t h) { (void)h; }
static void radio_mac(uint8_t mac[6]) { memset(mac, 0xab, 6); }
static void wire_hexid(const uint8_t *mac, char *out) { (void)mac; memcpy(out, "abababababab", 13); }
static bool air_init(size_t capacity) { assert(capacity == 4096); return !fail_air_init; }
static void air_begin(void) { air_starts++; node.role = ROLE_AIR; }
static void air_end(void) { air_stops++; node.role = ROLE_USB; }
void radio_dispose(void) { radio_stops++; }
void air_release_init(void) { air_releases++; }
void air_retire_records(void) { retired++; }
static void air_clock_queued(void) { clocks++; }
static bool air_line(const char *line, size_t size) {
    assert(size < sizeof(aircraft_line));
    if (!strncmp(line, "@D,", 3)) {
        aircraft_count++; memcpy(aircraft_line, line, size); aircraft_line[size] = 0;
    }
    return true;
}
static void air_handover(void) { handovers++; }
static void air_unpair(void) { unpairs++; }
'''

CHECKS = r'''
static void tick(void) {
    if (!setjmp(iteration)) sender(NULL);
    assert(!state_lock->held && !lifecycle->held);
}
static void clock_command(const char *session) {
    char line[256];
    int n = proto_put(line, sizeof(line), 0, "#CLOCK,%s,0000000000000001", session);
    n = proto_end(line, sizeof(line), n); assert(n > 0);
    node_remote(line, (size_t)n);
}
static qm_adsbee_record_t sample(void) {
    qm_adsbee_record_t r = {0};
    r.icao = 0xabcdef; r.messages = 7; r.observed_ms = fake_ms; return r;
}
int main(int argc, char **argv) {
    assert(argc == 2);
    unsigned mode = (unsigned)strtoul(argv[1], NULL, 10);
    if (mode >= 1 && mode <= 5) {
        if (mode <= 3) fail_allocation = mode;
        if (mode == 4) fail_air_init = 1;
        if (mode == 5) fail_task = 1;
        assert(!qm_adsbee_init());
        assert(!initialized && !records && !state_lock && !lifecycle);
        assert(freed == (mode <= 3 ? created - 1 : created));
        fail_allocation = fail_air_init = fail_task = 0;
        assert(qm_adsbee_init());
        return 0;
    }
    assert(qm_adsbee_init());
    unsigned allocations = created;
    assert(qm_adsbee_init() && created == allocations);
    qm_adsbee_record_t r = sample();
    assert(!qm_adsbee_submit(&r));
    assert(qm_adsbee_start() && !qm_adsbee_running());
    assert(!qm_adsbee_submit(&r));
    clock_command("0123456789abcdef");
    assert(qm_adsbee_running() && clocks == 1 && retired == 1);
    if (mode == 6) {
        for (unsigned i = 0; i < 32; i++) assert(qm_adsbee_submit(&r));
        assert(!qm_adsbee_submit(&r) && qm_adsbee_dropped() == 2);
        tick(); assert(aircraft_count == 8 && records->count == 24 && handovers == 1);
        fake_ms += 5001;
        assert(!qm_adsbee_running() && !qm_adsbee_submit(&r));
        tick(); assert(aircraft_count == 8 && !records->count && retired == 2);
    } else if (mode == 7) {
        assert(qm_adsbee_submit(&r));
        clock_command("fedcba9876543210");
        tick(); assert(aircraft_count == 0 && !records->count && retired == 2);
        assert(qm_adsbee_submit(&r));
        tick(); assert(aircraft_count == 1);
        assert(strstr(aircraft_line, "fedcba9876543210"));
    } else if (mode == 8) {
        assert(qm_adsbee_submit(&r));
        qm_adsbee_stop();
        assert(!qm_adsbee_running() && !qm_adsbee_submit(&r) && !records->count);
        assert(air_stops == 1 && radio_stops == 1 && retired == 2);
        assert(qm_adsbee_start() && !qm_adsbee_running());
        tick(); assert(aircraft_count == 0);
    } else if (mode == 9) {
        assert(qm_adsbee_submit(&r));
        qm_adsbee_unpair();
        assert(unpairs == 1 && !qm_adsbee_running() && !records->count && retired == 2);
        assert(!qm_adsbee_submit(&r));
    } else assert(0);
    return 0;
}
'''


@pytest.fixture(scope="module")
def adapter_binary(tmp_path_factory):
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        pytest.skip("A C compiler is required for portable firmware validation")
    stage = tmp_path_factory.mktemp("adsbee-adapter")
    original = (FIRMWARE / "adapter.c").read_text()
    original = re.sub(r'^#include "(?:esp_[^"]+|freertos/[^"]+|nvs.h|node.h)"\s*$', "",
                      original, flags=re.MULTILINE)
    source = stage / "adapter-test.c"
    source.write_text(STUBS + original + CHECKS)
    output = stage / "adapter-test"
    subprocess.run([compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-I", str(FIRMWARE), "-I", str(FIRMWARE / "include"), "-I", str(NATIVE),
                    str(source), str(FIRMWARE / "record.c"),
                    str(NATIVE / "observation_clock.c"), str(NATIVE / "proto.c"),
                    "-o", str(output)], check=True, timeout=30, capture_output=True)
    return output


@pytest.mark.parametrize("failure", [1, 2, 3, 4, 5])
def test_partial_initialization_releases_resources_and_can_retry(adapter_binary, failure):
    subprocess.run([str(adapter_binary), str(failure)], check=True, timeout=10, capture_output=True)


@pytest.mark.parametrize("scenario", [6, 7, 8, 9])
def test_queue_lease_session_stop_and_unpair_lifecycle(adapter_binary, scenario):
    subprocess.run([str(adapter_binary), str(scenario)], check=True, timeout=10, capture_output=True)
