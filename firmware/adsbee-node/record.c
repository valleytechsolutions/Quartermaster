/* GPL-3.0-only. Atomic D records keep aircraft validity separate from Wi-Fi. */
#include "record.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

static int session_valid(const char *session)
{
    unsigned nonzero = 0;
    if (!session) {
        return 0;
    }
    for (unsigned i = 0; i < 16; i++) {
        unsigned char c = (unsigned char)session[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return 0;
        }
        nonzero |= c != '0';
    }
    return nonzero && session[16] == '\0';
}

static int callsign_hex(char out[17], const char callsign[9])
{
    static const char hex[] = "0123456789abcdef";
    size_t length = 0;
    while (length < 9 && callsign[length]) {
        unsigned char c = (unsigned char)callsign[length];
        if (length == 8 || c < 0x20 || c > 0x7e) {
            return 0;
        }
        out[length * 2] = hex[c >> 4];
        out[length * 2 + 1] = hex[c & 15];
        length++;
    }
    out[length * 2] = '\0';
    return 1;
}

int qm_adsbee_record_line(char *out, size_t cap, uint32_t seq,
                         const char *session, uint32_t boot,
                         const qm_adsbee_record_t *record)
{
    char line[QM_ADSBEE_RECORD_MAX + 1];
    char position[9] = "", latitude[12] = "", longitude[13] = "";
    char altitude[12] = "", speed[8] = "", track[6] = "", rate[8] = "", callsign[17];
    unsigned altitude_flags;
    uint8_t checksum = 0;
    int length;

    if (out && cap) {
        out[0] = '\0';
    }
    if (!out || !cap || !record || !session_valid(session) || !boot ||
        record->icao > UINT32_C(0xffffff) || (record->flags & ~15u)) {
        return -1;
    }
    altitude_flags = record->flags & 6u;
    if (altitude_flags == 6u || ((record->flags & 8u) && altitude_flags) ||
        (altitude_flags && (record->altitude_ft < -2000 || record->altitude_ft > 100000)) ||
        (record->has_speed && record->ground_speed_tenths > 20000u) ||
        (record->has_track && record->track_tenths > 3599u) ||
        (record->has_vertical_rate && (record->vertical_rate_fpm < -20000 || record->vertical_rate_fpm > 20000)) ||
        !callsign_hex(callsign, record->callsign)) {
        return -1;
    }
    if (record->flags & 1u) {
        if (record->lat_e7 < -900000000 || record->lat_e7 > 900000000 ||
            record->lon_e7 < -1800000000 || record->lon_e7 > 1800000000 ||
            (uint32_t)(record->observed_ms - record->position_ms) >= UINT32_C(0x80000000)) {
            return -1;
        }
        snprintf(position, sizeof(position), "%08" PRIx32, record->position_ms);
        snprintf(latitude, sizeof(latitude), "%" PRId32, record->lat_e7);
        snprintf(longitude, sizeof(longitude), "%" PRId32, record->lon_e7);
    }
    if (altitude_flags) {
        snprintf(altitude, sizeof(altitude), "%" PRId32, record->altitude_ft);
    }
    if (record->has_speed) {
        snprintf(speed, sizeof(speed), "%u", (unsigned)record->ground_speed_tenths);
    }
    if (record->has_track) {
        snprintf(track, sizeof(track), "%u", (unsigned)record->track_tenths);
    }
    if (record->has_vertical_rate) {
        snprintf(rate, sizeof(rate), "%d", (int)record->vertical_rate_fpm);
    }
    length = snprintf(line, sizeof(line), "@D,%" PRIu32 ",1,%s,%08" PRIx32 ",%08" PRIx32
                      ",%s,%06" PRIx32 ",%x,%s,%s,%s,%s,%s,%s,%s,%" PRIu32,
                      seq, session, boot, record->observed_ms, position, record->icao,
                      (unsigned)record->flags, latitude, longitude, altitude, speed, track,
                      rate, callsign, record->messages);
    if (length < 0 || (size_t)length + 4 > QM_ADSBEE_RECORD_MAX || (size_t)length + 5 > cap) {
        return -1;
    }
    for (int i = 1; i < length; i++) {
        checksum ^= (uint8_t)line[i];
    }
    snprintf(line + length, sizeof(line) - (size_t)length, "*%02X\n", checksum);
    memcpy(out, line, (size_t)length + 5);
    return length + 4;
}
