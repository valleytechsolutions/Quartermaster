/* GPL-3.0-only. Independent wire fixtures and boundary checks for aircraft D. */
#include "record.h"
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>

static const char session[] = "0123456789abcdef";

static qm_adsbee_record_t sample(void)
{
    qm_adsbee_record_t r = {0};
    r.observed_ms = 100;
    r.position_ms = 90;
    r.icao = 0xabcdef;
    r.messages = 42;
    r.flags = 3;
    r.lat_e7 = 510000000;
    r.lon_e7 = -1000000;
    r.altitude_ft = 12000;
    r.ground_speed_tenths = 1234;
    r.track_tenths = 2345;
    r.vertical_rate_fpm = -640;
    r.has_speed = r.has_track = r.has_vertical_rate = true;
    memcpy(r.callsign, "TEST123", 8);
    return r;
}

static int encode(char *out, size_t cap, qm_adsbee_record_t r)
{
    return qm_adsbee_record_line(out, cap, 7, session, 0x12345678, &r);
}

static void valid_wire(const char *out, int length)
{
    unsigned checksum = 0, expected = 0;
    unsigned commas = 0;
    assert(length > 0 && length <= (int)QM_ADSBEE_RECORD_MAX);
    assert((int)strlen(out) == length && out[0] == '@');
    assert(out[length - 1] == '\n' && out[length - 4] == '*');
    for (int i = 1; i < length - 4; i++) {
        assert(out[i] >= 32 && out[i] <= 126 && out[i] != '*');
        checksum ^= (unsigned char)out[i];
        commas += out[i] == ',';
    }
    assert(commas == 16);
    assert(sscanf(out + length - 3, "%2x", &expected) == 1);
    assert(checksum == expected);
}

static void rejected(qm_adsbee_record_t r)
{
    char out[256];
    memset(out, 0x5a, sizeof(out));
    assert(encode(out, sizeof(out), r) < 0);
    assert(out[0] == 0 && out[1] == 0x5a && out[255] == 0x5a);
}

static void test_golden_and_atomic_capacity(void)
{
    static const char golden[] =
        "@D,7,1,0123456789abcdef,12345678,00000064,0000005a,abcdef,3,"
        "510000000,-1000000,12000,1234,2345,-640,54455354313233,42*2C\n";
    char out[256];
    qm_adsbee_record_t r = sample();
    int length = encode(out, sizeof(out), r);
    assert(!strcmp(out, golden));
    valid_wire(out, length);
    for (size_t cap = 0; cap <= (size_t)length; cap++) {
        memset(out, 0x5a, sizeof(out));
        assert(encode(out, cap, r) < 0);
        assert((cap ? out[0] == 0 : out[0] == 0x5a));
        for (size_t i = 1; i < sizeof(out); i++) assert(out[i] == 0x5a);
    }
    memset(out, 0x5a, sizeof(out));
    assert(encode(out, (size_t)length + 1, r) == length);
    assert(!strcmp(out, golden) && out[length + 1] == 0x5a);
    assert(qm_adsbee_record_line(NULL, 256, 1, session, 1, &r) < 0);
    assert(qm_adsbee_record_line(out, 256, 1, session, 1, NULL) < 0);
    assert(out[0] == 0);
}

static void test_validity_and_ranges(void)
{
    char out[256];
    qm_adsbee_record_t r = sample();
    r.flags = 0; /* Invalid stored fields must not leak without validity. */
    r.lat_e7 = INT32_MAX; r.lon_e7 = INT32_MIN;
    r.position_ms = UINT32_MAX; r.altitude_ft = INT32_MAX;
    r.has_speed = r.has_track = r.has_vertical_rate = false;
    r.ground_speed_tenths = r.track_tenths = UINT16_MAX;
    r.vertical_rate_fpm = INT16_MIN; r.callsign[0] = 0;
    int length = encode(out, sizeof(out), r);
    valid_wire(out, length);
    assert(strstr(out, ",00000064,,abcdef,0,,,,,,,,42*"));
    r.flags = 8;
    valid_wire(out, encode(out, sizeof(out), r));
    assert(strstr(out, ",abcdef,8,,,,,,,,42*"));
    for (unsigned flags = 0; flags <= 255; flags++) {
        r = sample(); r.flags = (uint8_t)flags;
        int result = encode(out, sizeof(out), r);
        int valid = !(flags & ~15u) && (flags & 6u) != 6u &&
                    !((flags & 8u) && (flags & 6u));
        assert((result > 0) == valid);
        if (valid) valid_wire(out, result);
    }
    r = sample(); r.lat_e7 = -900000000; r.lon_e7 = -1800000000;
    r.altitude_ft = -2000; r.ground_speed_tenths = 0; r.track_tenths = 0;
    r.vertical_rate_fpm = -20000;
    valid_wire(out, encode(out, sizeof(out), r));
    r.lat_e7 = 900000000; r.lon_e7 = 1800000000; r.altitude_ft = 100000;
    r.ground_speed_tenths = 20000; r.track_tenths = 3599; r.vertical_rate_fpm = 20000;
    valid_wire(out, encode(out, sizeof(out), r));
    r = sample(); r.lat_e7 = 900000001; rejected(r);
    r.lat_e7 = -900000001; rejected(r);
    r = sample(); r.lon_e7 = 1800000001; rejected(r);
    r.lon_e7 = -1800000001; rejected(r);
    r = sample(); r.altitude_ft = -2001; rejected(r);
    r.altitude_ft = 100001; rejected(r);
    r = sample(); r.ground_speed_tenths = 20001; rejected(r);
    r = sample(); r.track_tenths = 3600; rejected(r);
    r = sample(); r.vertical_rate_fpm = -20001; rejected(r);
    r.vertical_rate_fpm = 20001; rejected(r);
    r = sample(); r.icao = 0x1000000; rejected(r);
    r.icao = 0; valid_wire(out, encode(out, sizeof(out), r));
    r.icao = 0xffffff; valid_wire(out, encode(out, sizeof(out), r));
}

static void test_framing_clock_and_callsign(void)
{
    char out[256];
    qm_adsbee_record_t r = sample();
    const char *bad[] = {NULL, "", "0", "0000000000000000", "0123456789abcdeF",
                        "0123456789abcdef0", "0123456789abcde,", "0123456789abcde\n"};
    for (unsigned i = 0; i < sizeof(bad)/sizeof(bad[0]); i++) {
        assert(qm_adsbee_record_line(out, sizeof(out), 7, bad[i], 1, &r) < 0);
        assert(out[0] == 0);
    }
    assert(qm_adsbee_record_line(out, sizeof(out), 7, session, 0, &r) < 0);
    r.position_ms = 101; rejected(r);
    r.observed_ms = 0; r.position_ms = 0x80000000; rejected(r);
    r.observed_ms = 3; r.position_ms = UINT32_MAX - 5;
    valid_wire(out, encode(out, sizeof(out), r));
    r.position_ms = 3; valid_wire(out, encode(out, sizeof(out), r));
    r = sample();
    for (unsigned c = 0; c <= 255; c++) {
        r.callsign[0] = (char)c; r.callsign[1] = 0;
        int length = encode(out, sizeof(out), r);
        assert((length > 0) == (c == 0 || (c >= 32 && c <= 126)));
        if (length > 0) valid_wire(out, length);
    }
    memset(r.callsign, 'A', sizeof(r.callsign)); rejected(r);
    memcpy(r.callsign, ",*@ #~!\x7e", 8); r.callsign[8] = 0;
    valid_wire(out, encode(out, sizeof(out), r));
    assert(strstr(out, ",2c2a4020237e217e,"));
    r = sample(); r.lat_e7 = -900000000; r.lon_e7 = -1800000000;
    r.altitude_ft = 100000; r.ground_speed_tenths = 20000; r.track_tenths = 3599;
    r.vertical_rate_fpm = -20000; r.messages = UINT32_MAX;
    r.observed_ms = UINT32_MAX; r.position_ms = UINT32_MAX;
    memcpy(r.callsign, "ABCDEFGH", 9);
    int length = qm_adsbee_record_line(out, sizeof(out), UINT32_MAX,
                                      "ffffffffffffffff", UINT32_MAX, &r);
    valid_wire(out, length);
}

int main(void)
{
    test_golden_and_atomic_capacity();
    test_validity_and_ranges();
    test_framing_clock_and_callsign();
    puts("ADSBee record codec: framing, capacity, validity, ranges and clock checks passed");
    return 0;
}
