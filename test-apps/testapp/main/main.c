/*
 * Picco A/B loader test app (plan §6, test-apps).
 *
 * Prints one machine-readable line per boot:
 *   TESTAPP app=A variant=normal slot=A addr=0x100000 boot=3 rtc=2 reset=DEEPSLEEP wake=TIMER
 *           state=TRIAL active=A tries_used=1 t_app_main_ms=212
 * then confirms itself if it is on a trial boot, then takes one-letter
 * commands over the console UART:
 *   i  info line again          r  restart
 *   s  deep sleep 5 s once      L  deep-sleep loop (5 s, 200 cycles; any key stops)
 *   c  crash (abort)            v  full verify of both slots (esp_image_verify)
 *   t  start a trial of the other slot (it must already hold an image)
 *   x  erase the boot-state sectors (back to "no record")
 *   u  receive a new image for the OTHER slot over the UART (phase 4, tools/upload.py)
 *   z  check that the write guard refuses everything outside the other slot
 *   P0/P1/P2  phase 5: pause the next record write never / after its erase /
 *             halfway through writing it (the host then cuts the power)
 *
 * Phase 5 also uses "TESTAPP mark <step>" lines, printed just before each
 * risky step (erase, verify, record write), to time its power cuts, and a
 * 300 ms window before a trial is confirmed in which P1/P2 can be sent.
 *
 * Build options: -DAPP_VERSION=N (printed as ver=N), -DBIG_BLOB=file (embeds the
 * file in rodata, to make a CrossPoint-sized image).
 */
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <inttypes.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_system.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "esp_flash.h"
#include "esp_log.h"
#include "esp_attr.h"
#include "esp_image_format.h"
#include "spi_flash_mmap.h"
#include "driver/uart.h"
#include "esp_rom_crc.h"
#include "mbedtls/sha256.h"
#include "boot_state.h"

#define SLEEP_US         (5 * 1000 * 1000)
#define LOOP_CYCLES      200
#define CONSOLE_BAUD     115200
#define UP_BAUD          921600
#define UP_CHUNK         4096
#define UP_BLOCK         0x10000u       /* erase unit */
#define UP_TIMEOUT_MS    3000
#define UP_FLAG_TRIAL    1u

#ifndef APP_VERSION
#define APP_VERSION 1
#endif

#if BIG_IMAGE
extern const uint8_t s_big_start[] asm("_binary_bigblob_bin_start");
extern const uint8_t s_big_end[]   asm("_binary_bigblob_bin_end");
#define BIG_LEN ((uint32_t)(s_big_end - s_big_start))
#else
#define BIG_LEN ((uint32_t)0)
#endif

static const char *TAG = "testapp";
static const char s_marker[] = "picco-testapp-rodata-marker";

RTC_DATA_ATTR static uint32_t s_rtc_boots;      /* survives deep sleep only */
RTC_DATA_ATTR static uint32_t s_rtc_magic;
RTC_DATA_ATTR static uint32_t s_loop_left;      /* deep-sleep loop cycles to go */
static uint32_t s_boot_count;                   /* this power-on, in RAM only */
static int s_pause;                             /* phase 5: 0 none, 1 after erase, 2 half written */

static const char *slot_name(int s)
{
    return s == SLOT_A ? "A" : s == SLOT_B ? "B" : "none";
}

static const char *reset_name(esp_reset_reason_t r)
{
    switch (r) {
    case ESP_RST_POWERON:   return "POWERON";
    case ESP_RST_SW:        return "SW";
    case ESP_RST_PANIC:     return "PANIC";
    case ESP_RST_INT_WDT:   return "INT_WDT";
    case ESP_RST_TASK_WDT:  return "TASK_WDT";
    case ESP_RST_WDT:       return "WDT";
    case ESP_RST_DEEPSLEEP: return "DEEPSLEEP";
    case ESP_RST_BROWNOUT:  return "BROWNOUT";
    case ESP_RST_USB:       return "USB";
    case ESP_RST_JTAG:      return "JTAG";
    default:                return "OTHER";
    }
}

/* Flash offset our rodata is mapped from: tells which slot we run from. */
static uint32_t own_flash_addr(void)
{
    size_t phys = spi_flash_cache2phys(s_marker);
    return phys == SPI_FLASH_CACHE2PHYS_FAIL ? 0 : (uint32_t)phys;
}

/* The image starts at the 64 KB block holding our rodata's first page. */
static int own_slot(void)
{
    return bs_slot_of(own_flash_addr());
}

/* Phase 5: tell the host a risky step starts now (it may time a power cut from it). */
static void mark(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    printf("TESTAPP mark ");
    vprintf(fmt, ap);
    printf("\n");
    va_end(ap);
    fflush(stdout);
    uart_wait_tx_idle_polling(UART_NUM_0);
}

/* Phase 5: stay here until the power is cut. */
static void __attribute__((noreturn)) pause_here(const char *at)
{
    printf("TESTAPP paused at=%s\n", at);
    fflush(stdout);
    for (;;) vTaskDelay(pdMS_TO_TICKS(100));
}

static void read_records(boot_state_t r[2])
{
    esp_flash_read(NULL, &r[0], BS_SECTOR_0, sizeof(r[0]));
    esp_flash_read(NULL, &r[1], BS_SECTOR_1, sizeof(r[1]));
}

/* Write `rec` (crc filled in here) to sector `idx`, then read it back. */
static esp_err_t write_record(int idx, boot_state_t *rec)
{
    uint32_t addr = idx ? BS_SECTOR_1 : BS_SECTOR_0;
    rec->tries = 0xFFFFFFFFu;
    rec->crc32 = bs_crc(rec);
    mark("record seq=%" PRIu32 " state=%s sector=%d", rec->seq, rec->state == STATE_TRIAL ? "TRIAL" : "VALID", idx);
    esp_err_t err = esp_flash_erase_region(NULL, addr, BS_SECTOR_SIZE);
    if (s_pause == 1) pause_here("record_erased");
    if (s_pause == 2) {
        esp_flash_write(NULL, rec, addr, sizeof(*rec) / 2);
        pause_here("record_half");
    }
    if (err == ESP_OK) err = esp_flash_write(NULL, rec, addr, sizeof(*rec));
    boot_state_t back;
    if (err == ESP_OK) err = esp_flash_read(NULL, &back, addr, sizeof(back));
    if (err == ESP_OK && memcmp(&back, rec, sizeof(back)) != 0) err = ESP_ERR_INVALID_CRC;
    ESP_LOGI(TAG, "write record seq=%" PRIu32 " to 0x%" PRIx32 ": %s", rec->seq, addr, esp_err_to_name(err));
    return err;
}

static void print_info(void)
{
    boot_state_t r[2];
    read_records(r);
    int idx = bs_pick(&r[0], &r[1]);
    int slot = own_slot();
    esp_reset_reason_t rr = esp_reset_reason();
    printf("TESTAPP app=%s ver=%d big=%" PRIu32 " variant=%s slot=%s addr=0x%" PRIx32 " boot=%" PRIu32
           " rtc=%" PRIu32 " reset=%s wake=%d",
           APP_NAME, APP_VERSION, BIG_LEN, CRASH_BEFORE_CONFIRM ? "crash" : "normal", slot_name(slot),
           own_flash_addr(),
           s_boot_count, s_rtc_boots, reset_name(rr), (int)esp_sleep_get_wakeup_cause());
    if (idx < 0) {
        printf(" state=none");
    } else {
        const boot_state_t *b = &r[idx];
        printf(" state=%s seq=%" PRIu32 " active=%s fallback=%s tries_used=%d/%u sector=%d",
               b->state == STATE_TRIAL ? "TRIAL" : "VALID", b->seq, slot_name(b->active),
               slot_name(b->fallback), bs_tries_used(b), b->max_tries, idx);
    }
    printf(" t_app_main_ms=%" PRIu32 "\n", esp_log_early_timestamp());
}

/* Plan §5 step 5: on a trial boot of our own slot, write a VALID record. */
static void confirm_if_trial(void)
{
    boot_state_t r[2];
    read_records(r);
    int idx = bs_pick(&r[0], &r[1]);
    int slot = own_slot();
    if (idx < 0 || slot == SLOT_NONE) return;
    boot_state_t rec = r[idx];
    if (rec.state != STATE_TRIAL || rec.active != slot) return;
#if CRASH_BEFORE_CONFIRM
    printf("TESTAPP crashing before confirm (tries_used=%d)\n", bs_tries_used(&rec));
    fflush(stdout);
    abort();
#endif
    /* Phase 5: a short window in which the host can ask for a pause in the
     * confirm's record write ('P' then '1' or '2'). */
    printf("TESTAPP confirm pending\n");
    fflush(stdout);
    uint8_t k[2];
    if (uart_read_bytes(UART_NUM_0, k, 2, pdMS_TO_TICKS(300)) == 2 && k[0] == 'P' && k[1] >= '0' && k[1] <= '2') {
        s_pause = k[1] - '0';
        printf("TESTAPP pause=%d\n", s_pause);
    }
    rec.seq++;
    rec.state = STATE_VALID;
    if (write_record(1 - idx, &rec) == ESP_OK) printf("TESTAPP confirmed slot=%s\n", slot_name(slot));
}

static esp_err_t verify_slot(int slot, esp_image_metadata_t *md)
{
    esp_partition_pos_t pos = { .offset = bs_slot_addr(slot), .size = SLOT_SIZE };
    memset(md, 0, sizeof(*md));
    return esp_image_verify(ESP_IMAGE_VERIFY_SILENT, &pos, md);
}

static void cmd_verify(void)
{
    for (int s = SLOT_A; s <= SLOT_B; s++) {
        esp_image_metadata_t md;
        esp_err_t err = verify_slot(s, &md);
        printf("TESTAPP verify slot=%s %s len=%" PRIu32 "\n", slot_name(s), esp_err_to_name(err),
               err == ESP_OK ? md.image_len : 0);
    }
}

/* Plan §5 step 4: write a TRIAL record for `other` (already verified as `md`). */
static esp_err_t start_trial(int me, int other, const esp_image_metadata_t *md)
{
    boot_state_t r[2];
    read_records(r);
    int idx = bs_pick(&r[0], &r[1]);
    boot_state_t rec = {0};
    if (idx >= 0) rec = r[idx];
    rec.magic = BS_MAGIC;
    rec.format = BS_FORMAT;
    rec.seq = idx >= 0 ? rec.seq + 1 : 1;
    rec.active = other;
    rec.fallback = me;
    rec.state = STATE_TRIAL;
    rec.max_tries = 3;
    rec.len[other] = md->image_len;
    memcpy(rec.sha256[other], md->image_digest, 32);
    return write_record(idx >= 0 ? 1 - idx : 0, &rec);
}

/* Start a trial of the other slot, without writing an image. */
static void cmd_trial(void)
{
    int me = own_slot();
    if (me == SLOT_NONE) { printf("TESTAPP not running from a slot\n"); return; }
    int other = 1 - me;
    esp_image_metadata_t md;
    mark("verify slot=%s", slot_name(other));
    esp_err_t err = verify_slot(other, &md);
    if (err != ESP_OK) { printf("TESTAPP slot %s does not verify: %s\n", slot_name(other), esp_err_to_name(err)); return; }
    if (start_trial(me, other, &md) == ESP_OK) {
        printf("TESTAPP trial of slot=%s started, restarting\n", slot_name(other));
        fflush(stdout);
        esp_restart();
    }
}

/* ---- Phase 4: writing the other slot ------------------------------------
 * Plan §1: the device may only ever write the copy it is NOT running from.
 * Every erase and write of the updater goes through these two functions. */
static bool in_other_slot(uint32_t addr, uint32_t len)
{
    int me = own_slot();
    if (me == SLOT_NONE) return false;
    uint32_t lo = bs_slot_addr(1 - me), hi = lo + SLOT_SIZE;
    return len > 0 && addr >= lo && addr < hi && len <= hi - addr;
}

static esp_err_t guarded_erase(uint32_t addr, uint32_t len)
{
    if (!in_other_slot(addr, len) || addr % 0x1000 || len % 0x1000) {
        printf("TESTAPP guard refused erase 0x%" PRIx32 "+0x%" PRIx32 "\n", addr, len);
        return ESP_ERR_NOT_ALLOWED;
    }
    return esp_flash_erase_region(NULL, addr, len);
}

static esp_err_t guarded_write(uint32_t addr, const void *buf, uint32_t len)
{
    if (!in_other_slot(addr, len)) {
        printf("TESTAPP guard refused write 0x%" PRIx32 "+0x%" PRIx32 "\n", addr, len);
        return ESP_ERR_NOT_ALLOWED;
    }
    return esp_flash_write(NULL, buf, addr, len);
}

static uint8_t s_buf[UP_CHUNK];

/* Try the guard on everything it must refuse. The data is all 0xFF, which
 * cannot change flash even if the guard failed (writes only clear bits). */
static void cmd_guard_test(void)
{
    int me = own_slot();
    if (me == SLOT_NONE) { printf("TESTAPP not running from a slot\n"); return; }
    uint32_t mine = bs_slot_addr(me), other = bs_slot_addr(1 - me);
    const struct { const char *what; uint32_t addr, len; } bad[] = {
        { "bootloader",        0x0,                          0x1000 },
        { "nvs",               0x9000,                       0x1000 },
        { "loader",            0xE0000,                      0x1000 },
        { "boot_state",        BS_SECTOR_0,                  0x1000 },
        { "running_start",     mine,                         0x1000 },
        { "running_end",       mine + SLOT_SIZE - 0x1000,    0x1000 },
        { "below_other",       other - 0x1000,               0x2000 },
        { "past_other",        other + SLOT_SIZE - 0x1000,   0x2000 },
        { "after_app",         0xF50000,                     0x1000 },
        { "huge_len",          other,                        0xFFFFF000u },
    };
    memset(s_buf, 0xFF, sizeof(s_buf));
    int fails = 0;
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        uint32_t n = bad[i].len > sizeof(s_buf) ? sizeof(s_buf) : bad[i].len;
        bool w = guarded_write(bad[i].addr, s_buf, bad[i].len > n ? bad[i].len : n) == ESP_ERR_NOT_ALLOWED;
        bool e = guarded_erase(bad[i].addr, bad[i].len) == ESP_ERR_NOT_ALLOWED;
        if (!w || !e) fails++;
        printf("TESTAPP guard %s 0x%" PRIx32 "+0x%" PRIx32 " write=%s erase=%s\n", bad[i].what, bad[i].addr,
               bad[i].len, w ? "refused" : "ALLOWED", e ? "refused" : "ALLOWED");
    }
    /* And it must allow the other slot's first and last sectors (no flash access). */
    bool ok_lo = in_other_slot(other, 0x1000), ok_hi = in_other_slot(other + SLOT_SIZE - 0x1000, 0x1000);
    if (!ok_lo || !ok_hi) fails++;
    printf("TESTAPP guard other_slot first=%s last=%s\n", ok_lo ? "allowed" : "REFUSED", ok_hi ? "allowed" : "REFUSED");
    printf("TESTAPP guard %s\n", fails ? "FAIL" : "ok");
}

static bool read_exact(void *dst, size_t n, int timeout_ms)
{
    uint8_t *p = dst;
    size_t got = 0;
    while (got < n) {
        int r = uart_read_bytes(UART_NUM_0, p + got, n - got, pdMS_TO_TICKS(timeout_ms));
        if (r <= 0) return false;
        got += r;
    }
    return true;
}

static uint32_t now_ms(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}

/* Final line of an upload; then back to the console baud rate. */
static void upload_end(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    printf("TESTAPP upload ");
    vprintf(fmt, ap);
    printf("\n");
    va_end(ap);
    fflush(stdout);
    uart_wait_tx_idle_polling(UART_NUM_0);
    vTaskDelay(pdMS_TO_TICKS(100));          /* host switches back to 115200 */
    uart_set_baudrate(UART_NUM_0, CONSOLE_BAUD);
}

/*
 * Plan §5 steps 2-4, over the UART (tools/upload.py):
 *   app  -> "TESTAPP upload ready target=B baud=921600"   (then switch baud)
 *   host -> "PUP1" u32 len, u32 flags, u8 sha256[32]
 *   app  -> erase the blocks the image needs, "TESTAPP upload go ..."
 *   host -> per chunk: u32 offset, u32 n (<=4096), n bytes, u32 crc32(bytes)
 *   app  -> 'K' written | 'R' bad crc, send again | 'E' giving up
 *   app  -> reads the slot back: SHA-256 must match the header, and the
 *           image must pass esp_image_verify (its own appended hash). Only
 *           then, if flags has UP_FLAG_TRIAL, a TRIAL record and a restart.
 */
static void cmd_upload(void)
{
    int me = own_slot();
    if (me == SLOT_NONE) { printf("TESTAPP not running from a slot\n"); return; }
    int other = 1 - me;
    uint32_t base = bs_slot_addr(other);

    printf("TESTAPP upload ready target=%s baud=%d\n", slot_name(other), UP_BAUD);
    fflush(stdout);
    uart_wait_tx_idle_polling(UART_NUM_0);
    uart_set_baudrate(UART_NUM_0, UP_BAUD);
    uart_flush_input(UART_NUM_0);

    struct __attribute__((packed)) { char magic[4]; uint32_t len, flags; uint8_t sha[32]; } hdr;
    if (!read_exact(&hdr, sizeof(hdr), 5000)) { upload_end("fail reason=timeout stage=header"); return; }
    if (memcmp(hdr.magic, "PUP1", 4) != 0) { upload_end("fail reason=proto stage=header"); return; }
    if (hdr.len == 0 || hdr.len > SLOT_SIZE) {
        upload_end("fail reason=size len=%" PRIu32 " max=%" PRIu32, hdr.len, (uint32_t)SLOT_SIZE);
        return;
    }

    mark("erase");
    uint32_t t0 = now_ms();
    uint32_t erase_len = (hdr.len + UP_BLOCK - 1) / UP_BLOCK * UP_BLOCK;
    for (uint32_t off = 0; off < erase_len; off += UP_BLOCK) {
        esp_err_t err = guarded_erase(base + off, UP_BLOCK);
        if (err != ESP_OK) { upload_end("fail reason=erase off=0x%" PRIx32 " err=%s", off, esp_err_to_name(err)); return; }
        vTaskDelay(1);                        /* let the idle task feed the watchdog */
    }
    uint32_t t_erase = now_ms() - t0;
    printf("TESTAPP upload go erase_ms=%" PRIu32 " erased=0x%" PRIx32 "\n", t_erase, erase_len);
    fflush(stdout);

    t0 = now_ms();
    uint32_t off = 0, retries = 0;
    while (off < hdr.len) {
        uint32_t ch[2], crc;
        uint32_t want = hdr.len - off < UP_CHUNK ? hdr.len - off : UP_CHUNK;
        if (!read_exact(ch, sizeof(ch), UP_TIMEOUT_MS)) {
            upload_end("fail reason=timeout stage=data off=0x%" PRIx32, off);
            return;
        }
        if (ch[0] != off || ch[1] != want) {
            uart_write_bytes(UART_NUM_0, "E", 1);
            upload_end("fail reason=proto off=0x%" PRIx32 " got_off=0x%" PRIx32 " got_n=%" PRIu32, off, ch[0], ch[1]);
            return;
        }
        if (!read_exact(s_buf, want, UP_TIMEOUT_MS) || !read_exact(&crc, 4, UP_TIMEOUT_MS)) {
            upload_end("fail reason=timeout stage=data off=0x%" PRIx32, off);
            return;
        }
        if (esp_rom_crc32_le(0, s_buf, want) != crc) {
            retries++;
            uart_write_bytes(UART_NUM_0, "R", 1);
            continue;
        }
        esp_err_t err = guarded_write(base + off, s_buf, want);
        if (err != ESP_OK) {
            uart_write_bytes(UART_NUM_0, "E", 1);
            upload_end("fail reason=write off=0x%" PRIx32 " err=%s", off, esp_err_to_name(err));
            return;
        }
        off += want;
        uart_write_bytes(UART_NUM_0, "K", 1);
    }
    uint32_t t_xfer = now_ms() - t0;

    /* Read back from flash, not from RAM. */
    mark("verify slot=%s", slot_name(other));
    t0 = now_ms();
    uint8_t sha[32];
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    for (uint32_t o = 0; o < hdr.len; o += UP_CHUNK) {
        uint32_t n = hdr.len - o < UP_CHUNK ? hdr.len - o : UP_CHUNK;
        esp_flash_read(NULL, s_buf, base + o, n);
        mbedtls_sha256_update(&ctx, s_buf, n);
        if ((o & 0xFFFF) == 0) vTaskDelay(1);
    }
    mbedtls_sha256_finish(&ctx, sha);
    mbedtls_sha256_free(&ctx);
    uint32_t t_sha = now_ms() - t0;
    if (memcmp(sha, hdr.sha, 32) != 0) {
        upload_end("fail reason=sha len=%" PRIu32 " retries=%" PRIu32, hdr.len, retries);
        return;
    }

    t0 = now_ms();
    esp_image_metadata_t md;
    esp_err_t err = verify_slot(other, &md);
    uint32_t t_verify = now_ms() - t0;
    if (err != ESP_OK) {
        upload_end("fail reason=image err=%s len=%" PRIu32, esp_err_to_name(err), hdr.len);
        return;
    }

    char times[160];
    snprintf(times, sizeof(times), "target=%s len=%" PRIu32 " retries=%" PRIu32 " erase_ms=%" PRIu32 " xfer_ms=%"
             PRIu32 " sha_ms=%" PRIu32 " verify_ms=%" PRIu32, slot_name(other), hdr.len, retries, t_erase,
             t_xfer, t_sha, t_verify);
    if (!(hdr.flags & UP_FLAG_TRIAL)) { upload_end("ok %s trial=no", times); return; }
    err = start_trial(me, other, &md);
    if (err != ESP_OK) { upload_end("fail reason=record err=%s %s", esp_err_to_name(err), times); return; }
    upload_end("ok %s trial=yes, restarting", times);
    esp_restart();
}

static void cmd_erase_state(void)
{
    /* Outside a slot (e.g. app at 0xE0000, no loader) 0xF0000 can be our own image. */
    if (own_slot() == SLOT_NONE) { printf("TESTAPP not running from a slot, refusing to erase\n"); return; }
    esp_err_t err = esp_flash_erase_region(NULL, BS_SECTOR_0, 2 * BS_SECTOR_SIZE);
    printf("TESTAPP state erased: %s\n", esp_err_to_name(err));
}

static void deep_sleep(void)
{
    printf("TESTAPP sleeping 5 s (loop_left=%" PRIu32 ")\n", s_loop_left);
    fflush(stdout);
    uart_wait_tx_idle_polling(UART_NUM_0);
    esp_sleep_enable_timer_wakeup(SLEEP_US);
    esp_deep_sleep_start();
}

static int read_key(int timeout_ms)
{
    uint8_t c;
    return uart_read_bytes(UART_NUM_0, &c, 1, pdMS_TO_TICKS(timeout_ms)) == 1 ? c : -1;
}

void app_main(void)
{
    if (s_rtc_magic != 0x5A5A1234u || esp_reset_reason() != ESP_RST_DEEPSLEEP) {
        s_rtc_magic = 0x5A5A1234u;
        s_rtc_boots = 0;
        s_loop_left = 0;
    }
    s_rtc_boots++;
    s_boot_count++;

    /* Boox's bootloader has no UART console: before starting the app it calls
     * release_default_console_io(), which turns GPIO43 (U0TXD) into a disabled
     * GPIO and disconnects U0RXD. Route UART0 back to its pins, or the app is
     * mute and deaf on the dev board's USB-UART. Early boot logs are still lost. */
    uart_set_pin(UART_NUM_0, 43, 44, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
    uart_driver_install(UART_NUM_0, 2 * UP_CHUNK, 0, 0, NULL, 0);   /* room for an upload chunk */
    print_info();
    confirm_if_trial();

    if (s_loop_left > 0) {
        if (read_key(300) >= 0) {
            s_loop_left = 0;
            printf("TESTAPP sleep loop stopped\n");
        } else {
            s_loop_left--;
            if (s_loop_left > 0) deep_sleep();
            printf("TESTAPP sleep loop done rtc=%" PRIu32 "\n", s_rtc_boots);
        }
    }

    if (esp_reset_reason() == ESP_RST_POWERON) {
        /* Phase 5: the dev board's USB-UART is powered up together with the chip
         * and can put junk on RX while it starts; a junk byte that reads as a
         * command ('s', 'x', 'c', ...) would act on it. Drop whatever came in
         * during the first 1.5 s. */
        int64_t left_us = 1500000 - esp_timer_get_time();
        if (left_us > 0) vTaskDelay(pdMS_TO_TICKS(left_us / 1000));
        uart_flush_input(UART_NUM_0);
    }
    printf("TESTAPP ready (i r s L c v t x u z P)\n");
    for (;;) {
        int c = read_key(1000);
        switch (c) {
        case 'i': print_info(); break;
        case 'r': fflush(stdout); esp_restart(); break;
        case 's': s_loop_left = 0; deep_sleep(); break;
        case 'L': s_loop_left = LOOP_CYCLES; deep_sleep(); break;
        case 'c': printf("TESTAPP crash on request\n"); fflush(stdout); abort(); break;
        case 'v': cmd_verify(); break;
        case 't': cmd_trial(); break;
        case 'x': cmd_erase_state(); break;
        case 'u': cmd_upload(); break;
        case 'z': cmd_guard_test(); break;
        case 'P': {
            int n = read_key(1000);
            if (n >= '0' && n <= '2') s_pause = n - '0';
            printf("TESTAPP pause=%d\n", s_pause);
            break;
        }
        default: break;
        }
    }
}
