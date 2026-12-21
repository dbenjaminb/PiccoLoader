/*
 * Picco A/B loader: boot-state record (plan §4.1).
 *
 * Shared by the loader, the test apps and (later) CrossPoint. tools/mkstate.py
 * builds the same layout; keep the two in step (the static_asserts below pin it).
 *
 * Two 4 KB sectors at BS_SECTOR_0 / BS_SECTOR_1, one record at the start of each.
 * The newest record (highest seq) with good magic, format and crc32 wins.
 * crc32 = esp_rom_crc32_le(0, record, offsetof(boot_state_t, crc32)),
 * which equals zlib.crc32() over the same bytes.
 * `tries` is outside the crc: the loader clears one bit per trial boot.
 */
#pragma once

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <assert.h>
#include "esp_rom_crc.h"

#define BS_MAGIC        0x52444C50u     /* "PLDR" little-endian */
#define BS_FORMAT       1u
#define BS_MAX_TRIES    32u             /* tries has 32 bits: one cleared per trial boot */

#define BS_SECTOR_0     0xF0000u
#define BS_SECTOR_1     0xF1000u
#define BS_SECTOR_SIZE  0x1000u

#define LOADER_ADDR     0xE0000u
#define LOADER_SIZE     0x10000u
#define SLOT_A_ADDR     0x100000u
#define SLOT_B_ADDR     0x820000u
#define SLOT_SIZE       0x720000u

enum { SLOT_A = 0, SLOT_B = 1, SLOT_NONE = 0xFF };
enum { STATE_VALID = 1, STATE_TRIAL = 2 };

typedef struct {
    uint32_t magic;          /* BS_MAGIC */
    uint32_t format;         /* BS_FORMAT */
    uint32_t seq;            /* higher wins; increments on every write */
    uint8_t  active;         /* slot to boot */
    uint8_t  state;          /* STATE_VALID or STATE_TRIAL */
    uint8_t  fallback;       /* slot to return to if a trial fails */
    uint8_t  max_tries;      /* 1..BS_MAX_TRIES, e.g. 3 */
    uint32_t len[2];         /* image length in each slot */
    uint8_t  sha256[2][32];  /* esptool's appended image hash, per slot */
    uint32_t crc32;          /* over every field above */
    uint32_t tries;          /* starts 0xFFFFFFFF; NOT covered by crc32 */
} boot_state_t;

static_assert(sizeof(boot_state_t) == 96, "boot_state_t layout changed: update tools/mkstate.py");
static_assert(offsetof(boot_state_t, len) == 16, "boot_state_t layout changed");
static_assert(offsetof(boot_state_t, sha256) == 24, "boot_state_t layout changed");
static_assert(offsetof(boot_state_t, crc32) == 88, "boot_state_t layout changed");
static_assert(offsetof(boot_state_t, tries) == 92, "boot_state_t layout changed");

static inline uint32_t bs_slot_addr(int slot)
{
    return slot == SLOT_A ? SLOT_A_ADDR : SLOT_B_ADDR;
}

/* Slot that contains flash offset `addr`, or SLOT_NONE. */
static inline int bs_slot_of(uint32_t addr)
{
    if (addr >= SLOT_A_ADDR && addr < SLOT_A_ADDR + SLOT_SIZE) return SLOT_A;
    if (addr >= SLOT_B_ADDR && addr < SLOT_B_ADDR + SLOT_SIZE) return SLOT_B;
    return SLOT_NONE;
}

static inline uint32_t bs_crc(const boot_state_t *r)
{
    return esp_rom_crc32_le(0, (const uint8_t *)r, offsetof(boot_state_t, crc32));
}

static inline bool bs_valid(const boot_state_t *r)
{
    return r->magic == BS_MAGIC && r->format == BS_FORMAT &&
           r->active <= SLOT_B && r->fallback <= SLOT_B &&
           (r->state == STATE_VALID || r->state == STATE_TRIAL) &&
           r->max_tries >= 1 && r->max_tries <= BS_MAX_TRIES &&
           r->crc32 == bs_crc(r);
}

/* Number of trial boots used: cleared bits in `tries`. */
static inline int bs_tries_used(const boot_state_t *r)
{
    return __builtin_popcount(~r->tries);
}

/* Index (0/1) of the newest valid record, or -1 if neither is valid. */
static inline int bs_pick(const boot_state_t *r0, const boot_state_t *r1)
{
    bool v0 = bs_valid(r0), v1 = bs_valid(r1);
    if (v0 && v1) return r1->seq > r0->seq ? 1 : 0;
    if (v0) return 0;
    if (v1) return 1;
    return -1;
}
