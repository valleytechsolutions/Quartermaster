/* GPL-3.0-only. Reuse the native AIR transport without its Wi-Fi scanner. */
#include <stdarg.h>
#include <stdio.h>
#include <stdatomic.h>
#include <string.h>
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "nvs.h"
#include "node.h"
#include "qm_adsbee.h"
#include "record.h"

node_t node = {.lock = portMUX_INITIALIZER_UNLOCKED};
typedef struct { qm_adsbee_record_t record; uint32_t generation; } queued_t;
static QueueHandle_t records;
static SemaphoreHandle_t state_lock, lifecycle;
static TaskHandle_t worker;
static observation_clock_t timing;
static uint32_t sequence;
static bool initialized, have_clock;
static atomic_bool enabled;
static uint32_t last_clock;
/* Exported private adaptation, leaving the main node firmware unchanged. */
void radio_dispose(void);
void air_release_init(void);
void air_retire_records(void);

uint32_t node_ms(void) { return (uint32_t)(esp_timer_get_time() / 1000); }
static uint32_t next_sequence(void) { return __atomic_fetch_add(&sequence, 1, __ATOMIC_RELAXED); }
uint32_t qm_adsbee_dropped(void) { return __atomic_load_n(&node.dropped, __ATOMIC_RELAXED); }

bool node_save(const char *key, const void *value, size_t length) {
    nvs_handle_t handle;
    if (nvs_open("qm_adsbee", NVS_READWRITE, &handle) != ESP_OK) return false;
    esp_err_t result = nvs_set_blob(handle, key, value, length);
    if (result == ESP_OK) result = nvs_commit(handle);
    nvs_close(handle);
    return result == ESP_OK;
}
size_t node_load(const char *key, void *value, size_t capacity) {
    nvs_handle_t handle;
    if (nvs_open("qm_adsbee", NVS_READONLY, &handle) != ESP_OK) return 0;
    size_t length = capacity;
    esp_err_t result = nvs_get_blob(handle, key, value, &length);
    nvs_close(handle);
    return result == ESP_OK ? length : 0;
}
void node_erase(const char *key) {
    nvs_handle_t handle;
    if (nvs_open("qm_adsbee", NVS_READWRITE, &handle) != ESP_OK) return;
    if (nvs_erase_key(handle, key) == ESP_OK) nvs_commit(handle);
    nvs_close(handle);
}
void led_blink(int mode) { (void)mode; }
void led_pulse(void) {}
void uplink_log(const char *format, ...) { (void)format; /* Never relay raw console/configuration data. */ }

void node_hello(proto_hello_t *hello) {
    memset(hello, 0, sizeof(*hello));
    uint8_t mac[6]; radio_mac(mac); wire_hexid(mac, hello->id);
    hello->fw = "adsb0.1";
    hello->board = "adsbee-s3";
    hello->caps = "adsb1+obsclock1+espnow+noled";
    memcpy(hello->country, "01", 3);
    hello->running = qm_adsbee_running();
}
void uplink_hello(void) {
    proto_hello_t hello; char line[PROTO_LINE_MAX + 1]; node_hello(&hello);
    int length = proto_hello(line, sizeof(line), &hello);
    if (length > 0) air_line(line, length);
}
static void acknowledge(const char *command, bool accepted, const char *detail) {
    char line[PROTO_LINE_MAX + 1];
    int length = proto_ack(line, sizeof(line), next_sequence(), command, accepted, detail);
    if (length > 0) air_line(line, length);
}
void node_run(bool on) {
    /* WA_RUN controls Wi-Fi leaves. Aircraft uses its own bounded CLOCK lease,
     * so opening an aircraft viewer cannot start unrelated Wi-Fi scanners. */
    (void)on;
}
void node_remote(const char *line, size_t length) {
    proto_cmd_t command;
    if (proto_parse(line, length, &command) != PROTO_CMD) return;
    if (!strcmp(command.name, "CLOCK")) {
        observation_sample_t sample; char reply[PROTO_LINE_MAX + 1];
        xSemaphoreTake(state_lock, portMAX_DELAY);
        uint32_t generation = timing.generation;
        bool valid = observation_clock_request(&timing, &command, node_ms(), &sample);
        if (valid && timing.generation != generation) {
            xQueueReset(records);
            air_retire_records();
        }
        if (valid) { last_clock = node_ms(); have_clock = true; }
        xSemaphoreGive(state_lock);
        int count = valid ? observation_clock_reply(reply, sizeof(reply), &sample) : -1;
        if (count > 0 && air_line(reply, count)) air_clock_queued();
    } else if (!strcmp(command.name, "HELLO")) {
        acknowledge("HELLO", true, ""); uplink_hello();
    } else {
        /* An aircraft receiver is never a Wi-Fi scanner or a flash target. */
        acknowledge(command.name, false, "unsupported");
    }
}

static void send_status(void) {
    proto_status_t status = {.uptime = node_ms(), .heap = esp_get_free_heap_size(),
        .dropped = qm_adsbee_dropped(), .running = qm_adsbee_running()};
    char line[PROTO_LINE_MAX + 1];
    int length = proto_status(line, sizeof(line), next_sequence(), &status);
    if (length > 0) air_line(line, length);
}
static void sender(void *argument) {
    (void)argument; uint32_t said = 0, greeted = 0;
    for (;;) {
        if (!enabled) { vTaskDelay(pdMS_TO_TICKS(100)); continue; }
        xSemaphoreTake(lifecycle, portMAX_DELAY);
        if (!enabled) { xSemaphoreGive(lifecycle); continue; }
        xSemaphoreTake(state_lock, portMAX_DELAY);
        if (have_clock && node_ms() - last_clock > 5000u) {
            observation_clock_reset(&timing);
            have_clock = false;
            xQueueReset(records);
            air_retire_records();
        }
        xSemaphoreGive(state_lock);
        queued_t queued; char line[PROTO_LINE_MAX + 1];
        for (unsigned batch = 0; batch < 8 && xQueueReceive(records, &queued, 0) == pdTRUE; ++batch) {
            xSemaphoreTake(state_lock, portMAX_DELAY);
            bool valid = have_clock && node_ms() - last_clock <= 5000u &&
                         queued.generation == timing.generation && timing.session[0] &&
                         node_ms() - queued.record.observed_ms <= 15000u;
            int count = valid ? qm_adsbee_record_line(line, sizeof(line), next_sequence(), timing.session,
                                                      timing.boot, &queued.record) : -1;
            if (count > 0) air_line(line, count);
            xSemaphoreGive(state_lock);
        }
        uint32_t now = node_ms();
        if (now - greeted >= 10000u) { uplink_hello(); greeted = now; }
        if (now - said >= 2000u) { send_status(); said = now; }
        air_handover();
        xSemaphoreGive(lifecycle);
        vTaskDelay(pdMS_TO_TICKS(qm_adsbee_running() ? 50 : 100));
    }
}
bool qm_adsbee_init(void) {
    if (initialized) return true;
    state_lock = xSemaphoreCreateMutex(); lifecycle = xSemaphoreCreateMutex();
    records = xQueueCreate(32, sizeof(queued_t));
    if (!state_lock || !lifecycle || !records) goto failed;
    observation_clock_init(&timing, esp_random());
    if (!air_init(4096)) goto failed;
    if (xTaskCreate(sender, "adsb-air", 4096, NULL, 3, &worker) != pdPASS) goto failed;
    initialized = true;
    return true;
failed:
    air_release_init();
    if (records) vQueueDelete(records);
    if (state_lock) vSemaphoreDelete(state_lock);
    if (lifecycle) vSemaphoreDelete(lifecycle);
    records = NULL; state_lock = lifecycle = NULL;
    return false;
}
bool qm_adsbee_start(void) {
    if (!initialized) return false;
    xSemaphoreTake(lifecycle, portMAX_DELAY);
    if (!enabled) { air_begin(); enabled = node.role == ROLE_AIR; }
    bool result = enabled;
    xSemaphoreGive(lifecycle);
    return result;
}
void qm_adsbee_stop(void) {
    if (!initialized) return;
    xSemaphoreTake(lifecycle, portMAX_DELAY);
    enabled = false;
    air_end(); radio_dispose();
    xSemaphoreTake(state_lock, portMAX_DELAY);
    observation_clock_reset(&timing);
    have_clock = false;
    xQueueReset(records);
    air_retire_records();
    xSemaphoreGive(state_lock);
    xSemaphoreGive(lifecycle);
}
bool qm_adsbee_running(void) {
    if (!initialized || !enabled || xSemaphoreTake(state_lock, 0) != pdTRUE) return false;
    bool live = have_clock && timing.session[0] && node_ms() - last_clock <= 5000u;
    xSemaphoreGive(state_lock);
    return live;
}
bool qm_adsbee_submit(const qm_adsbee_record_t *record) {
    if (!record || !initialized || !enabled || xSemaphoreTake(state_lock, 0) != pdTRUE) return false;
    queued_t queued = {.record = *record, .generation = timing.generation};
    bool accepted = have_clock && node_ms() - last_clock <= 5000u && timing.session[0] &&
                    xQueueSend(records, &queued, 0) == pdTRUE;
    xSemaphoreGive(state_lock);
    if (!accepted) __atomic_add_fetch(&node.dropped, 1, __ATOMIC_RELAXED);
    return accepted;
}
void qm_adsbee_unpair(void) {
    if (!initialized) return;
    xSemaphoreTake(lifecycle, portMAX_DELAY);
    air_unpair();
    xSemaphoreTake(state_lock, portMAX_DELAY);
    observation_clock_reset(&timing);
    have_clock = false;
    xQueueReset(records);
    air_retire_records();
    xSemaphoreGive(state_lock);
    xSemaphoreGive(lifecycle);
}

/* Native AIR also invokes this after an authenticated hub forgets the leaf. */
void qm_adsbee_link_lost(void) {
    xSemaphoreTake(state_lock, portMAX_DELAY);
    observation_clock_reset(&timing);
    have_clock = false;
    xQueueReset(records);
    air_retire_records();
    xSemaphoreGive(state_lock);
}
