/* GPL-3.0-only. Bounded aircraft record formatting, independent of transport. */
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "qm_adsbee.h"

#ifdef __cplusplus
extern "C" {
#endif

#define QM_ADSBEE_RECORD_MAX 210u

/* Return wire bytes including newline, excluding NUL, or -1. The output is
 * always an empty string on failure when out and cap permit it. A successful
 * call needs cap >= returned length + 1. Source timestamps retain their native
 * clock domain; this formatter does not infer their reception provenance. */
int qm_adsbee_record_line(char *out, size_t cap, uint32_t seq,
                         const char *session, uint32_t boot,
                         const qm_adsbee_record_t *record);

#ifdef __cplusplus
}
#endif
