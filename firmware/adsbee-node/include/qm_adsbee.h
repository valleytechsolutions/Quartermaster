/* GPL-3.0-only. Aircraft-only adapter for the native Quartermaster AIR link. */
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t observed_ms, position_ms, icao, messages;
    uint8_t flags; /* 1 position, 2 barometric altitude, 4 geometric altitude, 8 ground */
    int32_t lat_e7, lon_e7, altitude_ft;
    uint16_t ground_speed_tenths, track_tenths;
    int16_t vertical_rate_fpm;
    char callsign[9];
    bool has_speed, has_track, has_vertical_rate;
} qm_adsbee_record_t;

/* The upstream owner initializes/runs STA Wi-Fi only after checking conflicts.
 * These functions never initialize, connect or deinitialize the Wi-Fi driver.
 * Activation is volatile; only the existing native AIR pairing is persisted. */
bool qm_adsbee_init(void);
bool qm_adsbee_start(void);
void qm_adsbee_stop(void);
bool qm_adsbee_running(void);
bool qm_adsbee_submit(const qm_adsbee_record_t *record);
void qm_adsbee_unpair(void);
uint32_t qm_adsbee_dropped(void);

#ifdef __cplusplus
}
#endif
