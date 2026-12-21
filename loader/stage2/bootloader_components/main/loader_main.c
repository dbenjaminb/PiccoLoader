/*
 * Picco A/B loader, stage 2 (plan §3 step 3, §4.2, §4.3).
 *
 * Built as an ESP-IDF 2nd-stage bootloader override, so it is linked exactly
 * where the IDF bootloader lives (iram_seg 0x403C8700, iram_loader_seg
 * 0x403CB700, dram_seg 0x3FCE2700). Stage 1 copies it there and calls
 * call_start_cpu0() after Boox's bootloader has started stage 1.
 *
 * Choosing a copy is done here; loading and starting it is IDF's own code:
 * bootloader_utility_load_boot_image() with a bootloader_state_t whose two
 * "OTA" entries are copy A and copy B. That code runs from iram_loader_seg and
 * refuses any segment that overlaps stage 2's loader IRAM, data or stack
 * (verify_load_addresses), skips RTC segments on a deep-sleep wake, maps DROM
 * and IROM, adds IDF's extra DROM page, and jumps to the app. It never writes
 * otadata here: set_actual_ota_seq() only does that after
 * bootloader_utility_get_selected_boot_partition(), which stage 2 never calls.
 *
 * Flash writes: only the two boot-state sectors (0xF0000, 0xF1000).
 */
#include <stdbool.h>
#include <string.h>
#include <sys/reent.h>
#include "sdkconfig.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_rom_gpio.h"
#include "bootloader_init.h"
#include "bootloader_utility.h"
#include "bootloader_common.h"
#include "bootloader_config.h"
#include "bootloader_flash_priv.h"
#include "esp_image_format.h"
#include "hal/gpio_ll.h"
#include "esp_attr.h"
#include "soc/gpio_sig_map.h"
#include "soc/io_mux_reg.h"
#include "boot_state.h"

static const char *TAG = "pldr";

#define UART0_TX_GPIO 43
#define UART0_RX_GPIO 44

static const char *slot_name(int s)
{
    return s == SLOT_A ? "A" : s == SLOT_B ? "B" : "?";
}

static esp_partition_pos_t slot_pos(int slot)
{
    esp_partition_pos_t p = { .offset = bs_slot_addr(slot), .size = SLOT_SIZE };
    return p;
}

#if CONFIG_ESP_CONSOLE_UART
/* Boox's bootloader has no UART console and detaches UART0 from GPIO43/44
 * (release_default_console_io()). Re-attach them through the GPIO matrix so
 * stage 2's log reaches the dev board's USB-UART, as the IDF bootloader's
 * custom-pin console code does. Picco builds use CONSOLE_NONE and skip this. */
static void uart0_reattach_pins(void)
{
    gpio_ll_func_sel(&GPIO, UART0_RX_GPIO, PIN_FUNC_GPIO);
    gpio_ll_input_enable(&GPIO, UART0_RX_GPIO);
    esp_rom_gpio_pad_pullup_only(UART0_RX_GPIO);
    esp_rom_gpio_connect_out_signal(UART0_TX_GPIO, U0TXD_OUT_IDX, false, false);
    esp_rom_gpio_connect_in_signal(UART0_RX_GPIO, U0RXD_IN_IDX, false);
    gpio_ll_func_sel(&GPIO, UART0_TX_GPIO, PIN_FUNC_GPIO);
}
#endif

/* ---- boot-state sectors ------------------------------------------------ */

static uint32_t sector_addr(int idx)
{
    return idx ? BS_SECTOR_1 : BS_SECTOR_0;
}

/* Read through a fresh cache mapping, as IDF reads otadata: bootloader_munmap()
 * invalidates the cache for the range, so a read right after a write is not
 * stale. (bootloader_flash_read() keeps its last page mapped, and its direct
 * ROM-SPI path returns shifted data in QEMU.) */
static bool flash_read_fresh(uint32_t addr, void *dst, size_t len)
{
    const void *p = bootloader_mmap(addr, len);
    if (p == NULL) return false;
    memcpy(dst, p, len);
    bootloader_munmap(p);
    return true;
}

static void read_records(boot_state_t r[2])
{
    for (int i = 0; i < 2; i++) {
        if (!flash_read_fresh(sector_addr(i), &r[i], sizeof(r[i]))) {
            memset(&r[i], 0xFF, sizeof(r[i]));      /* unreadable == invalid */
        }
    }
}

/* Erase sector `idx` and write `rec`, filling in its tries and crc32.
 * Reads it back to confirm. */
static bool write_record(int idx, boot_state_t *rec)
{
    uint32_t addr = sector_addr(idx);
    rec->tries = 0xFFFFFFFFu;
    rec->crc32 = bs_crc(rec);
    boot_state_t back;
    bool ok = bootloader_flash_erase_sector(addr / BS_SECTOR_SIZE) == ESP_OK &&
              bootloader_flash_write(addr, rec, sizeof(*rec), false) == ESP_OK &&
              flash_read_fresh(addr, &back, sizeof(back)) &&
              memcmp(&back, rec, sizeof(back)) == 0;
    ESP_LOGI(TAG, "wrote record seq=%u active=%s state=%s to sector %d: %s",
             (unsigned)rec->seq, slot_name(rec->active),
             rec->state == STATE_TRIAL ? "TRIAL" : "VALID", idx, ok ? "ok" : "FAILED");
    return ok;
}

/* Use up one trial boot: clear the lowest set bit of `tries` in place.
 * 1 -> 0 bit changes need no erase, and tries is outside the crc. */
static bool use_one_try(int idx, uint32_t tries)
{
    uint32_t addr = sector_addr(idx) + offsetof(boot_state_t, tries);
    uint32_t v = tries & (tries - 1), back = 0;
    bool ok = bootloader_flash_write(addr, &v, sizeof(v), false) == ESP_OK &&
              flash_read_fresh(addr, &back, sizeof(back)) &&
              back == v;
    if (!ok) ESP_LOGE(TAG, "could not count the trial boot (tries 0x%08x)", (unsigned)back);
    return ok;
}

/* ---- image checks ------------------------------------------------------ */

/* Header (magic, chip id and revision, segment count, appended hash), then the
 * segment table; no hashing. The header checks are done here because
 * esp_image_get_metadata() and IDF's NO_VALIDATE load both skip
 * verify_image_header(): a copy with a broken magic byte would otherwise boot. */
static bool quick_check_md(int slot, esp_image_metadata_t *mdp)
{
    esp_partition_pos_t pos = slot_pos(slot);
    esp_image_header_t hdr;
    esp_image_metadata_t md;
    const char *why = NULL;
    if (!flash_read_fresh(pos.offset, &hdr, sizeof(hdr))) {
        why = "flash read";
    } else if (hdr.magic != ESP_IMAGE_HEADER_MAGIC) {
        why = "magic";
    } else if (hdr.chip_id != ESP_CHIP_ID_ESP32S3 ||
               bootloader_common_check_chip_validity(&hdr, ESP_IMAGE_APPLICATION) != ESP_OK) {
        why = "chip id or revision";
    } else if (hdr.segment_count == 0 || hdr.segment_count > ESP_IMAGE_MAX_SEGMENTS) {
        why = "segment count";
    } else if (hdr.hash_appended != 1) {
        why = "no appended hash";
    } else if (esp_image_get_metadata(&pos, &md) != ESP_OK) {
        why = "segment table";
    } else if (md.image_len > SLOT_SIZE) {
        why = "larger than a slot";
    }
    if (why) ESP_LOGW(TAG, "slot %s: quick check failed (%s)", slot_name(slot), why);
    if (why == NULL && mdp) *mdp = md;
    return why == NULL;
}

static bool quick_check(int slot)
{
    return quick_check_md(slot, NULL);
}

/* Quick check, then SHA-256 over the whole image compared with its appended
 * hash, and with the record's hash when the record has one (len != 0).
 *
 * Not esp_image_verify(): it sets esp_image_format.c's static ram_obfs_value,
 * and the later no-verify load then "de-obfuscates" (XORs) the plainly copied
 * RAM segments, so the copy crashes at its first instruction. */
static bool full_check(int slot, const boot_state_t *rec)
{
    esp_image_metadata_t md;
    uint8_t digest[32];
    if (!quick_check_md(slot, &md)) {
        return false;
    }
    if (md.image_len < 32 ||
        bootloader_sha256_flash_contents(bs_slot_addr(slot), md.image_len - 32, digest) != ESP_OK) {
        ESP_LOGW(TAG, "slot %s: could not hash the image", slot_name(slot));
        return false;
    }
    if (memcmp(digest, md.image_digest, 32) != 0) {
        ESP_LOGW(TAG, "slot %s: image does not verify (SHA-256 mismatch)", slot_name(slot));
        return false;
    }
    if (rec && rec->len[slot] != 0 &&
        (rec->len[slot] != md.image_len || memcmp(rec->sha256[slot], md.image_digest, 32) != 0)) {
        ESP_LOGW(TAG, "slot %s: image is not the one the record names (len %u vs %u)",
                 slot_name(slot), (unsigned)md.image_len, (unsigned)rec->len[slot]);
        return false;
    }
    ESP_LOGI(TAG, "slot %s: SHA-256 ok, %u bytes", slot_name(slot), (unsigned)md.image_len);
    return true;
}

/* Linked in place of bootloader_load_image() (-Wl,--wrap): IDF's loader then
 * copies the chosen copy's RAM segments without hashing. It runs while those
 * segments are written, so it must live in iram_loader_seg (IRAM_ATTR puts it
 * in .iram1.*, which bootloader.ld places there), not in iram_seg. */
esp_err_t IRAM_ATTR __wrap_bootloader_load_image(const esp_partition_pos_t *part, esp_image_metadata_t *data)
{
    return bootloader_load_image_no_verify(part, data);
}

/* ---- boot -------------------------------------------------------------- */

static void __attribute__((noreturn)) halt(const char *why)
{
    /* The RTC watchdog (re-armed in bootloader_init) resets the chip after a few
     * seconds, so a transient flash error gets another try; a persistent one
     * keeps the chip here, where ROM download mode still works. */
    ESP_LOGE(TAG, "nothing to boot: %s", why);
    for (;;) {
    }
}

static void __attribute__((noreturn)) boot(int slot)
{
    /* Only the chosen copy. With a second entry IDF's loader would fall through
     * to it if this one fails to load, and that load does no checks at all (no
     * header, no hash: see __wrap_bootloader_load_image), so the other copy
     * could start unchecked. With one entry a failed load resets instead: a
     * trial then uses up its tries and ends in fall_back(), which fully checks
     * the fallback; a VALID copy with a one-off read error gets another go. */
    bootloader_state_t bs = { 0 };
    bs.app_count = 1;
    bs.ota[0] = slot_pos(slot);
    ESP_LOGI(TAG, "booting copy %s at 0x%x", slot_name(slot), (unsigned)bs.ota[0].offset);
    bootloader_utility_load_boot_image(&bs, 0);
}

/* The record's copy can't be used: fully check `slot`, and if it is good make
 * it the VALID copy so later boots don't repeat this (review note 4). */
static void __attribute__((noreturn)) fall_back(int idx, const boot_state_t *rec, int slot)
{
    ESP_LOGW(TAG, "falling back to copy %s", slot_name(slot));
    if (!full_check(slot, NULL)) {
        halt("fallback copy does not verify either");
    }
    boot_state_t n = *rec;
    n.seq = rec->seq + 1;
    n.active = slot;
    n.state = STATE_VALID;
    write_record(1 - idx, &n);      /* boot it even if the write fails */
    boot(slot);
}

void __attribute__((noreturn)) call_start_cpu0(void)
{
#if CONFIG_ESP_CONSOLE_UART
    uart0_reattach_pins();
#endif
    if (bootloader_init() != ESP_OK) {
        bootloader_reset();
    }
    ESP_LOGI(TAG, "Picco A/B loader stage 2, built " __DATE__ " " __TIME__);

    boot_state_t r[2];
    read_records(r);
    int idx = bs_pick(&r[0], &r[1]);

    if (idx < 0) {
        /* No record (e.g. fresh install): boot A if it looks sane, else B. */
        ESP_LOGW(TAG, "no valid boot-state record");
        if (quick_check(SLOT_A)) boot(SLOT_A);
        if (quick_check(SLOT_B)) boot(SLOT_B);
        halt("no record and neither copy has a valid header");
    }

    const boot_state_t rec = r[idx];
    int used = bs_tries_used(&rec);
    ESP_LOGI(TAG, "record seq=%u sector=%d active=%s state=%s fallback=%s tries=%d/%u",
             (unsigned)rec.seq, idx, slot_name(rec.active),
             rec.state == STATE_TRIAL ? "TRIAL" : "VALID", slot_name(rec.fallback),
             used, rec.max_tries);

    if (rec.state == STATE_TRIAL) {
        if (used >= rec.max_tries) {
            /* The new copy never confirmed: go back for good, but only to a
             * fallback that fully verifies (the load itself does not hash). */
            ESP_LOGW(TAG, "trial of %s used all %u tries, rolling back to %s",
                     slot_name(rec.active), rec.max_tries, slot_name(rec.fallback));
            fall_back(idx, &rec, rec.fallback);
        }
        /* Count this try before anything can crash. If it can't be counted,
         * treat the tries as used up: otherwise a copy that crashes before
         * confirming would be retried for ever and never roll back. */
        if (!use_one_try(idx, rec.tries)) {
            ESP_LOGW(TAG, "trial of %s not counted, rolling back to %s",
                     slot_name(rec.active), slot_name(rec.fallback));
            fall_back(idx, &rec, rec.fallback);
        }
        if (full_check(rec.active, &rec)) {
            boot(rec.active);
        }
        fall_back(idx, &rec, rec.fallback);
    }

    /* VALID */
    if (quick_check(rec.active)) {
        boot(rec.active);
    }
    fall_back(idx, &rec, 1 - rec.active);
}

#if CONFIG_LIBC_NEWLIB
/* Return global reent struct if any newlib functions are linked to bootloader */
struct _reent *__getreent(void)
{
    return _GLOBAL_REENT;
}
#endif
