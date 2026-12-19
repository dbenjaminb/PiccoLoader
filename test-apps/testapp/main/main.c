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
 *
 * Writing the other slot (phase 4) is not in here yet.
 */
#include <stdio.h>
#include <string.h>
#include <inttypes.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_system.h"
#include "esp_sleep.h"
#include "esp_flash.h"
#include "esp_log.h"
#include "esp_attr.h"
#include "esp_image_format.h"
#include "spi_flash_mmap.h"
#include "driver/uart.h"
#include "boot_state.h"

#define SLEEP_US         (5 * 1000 * 1000)
#define LOOP_CYCLES      200

static const char *TAG = "testapp";
static const char s_marker[] = "picco-testapp-rodata-marker";

RTC_DATA_ATTR static uint32_t s_rtc_boots;      /* survives deep sleep only */
RTC_DATA_ATTR static uint32_t s_rtc_magic;
RTC_DATA_ATTR static uint32_t s_loop_left;      /* deep-sleep loop cycles to go */
static uint32_t s_boot_count;                   /* this power-on, in RAM only */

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
    esp_err_t err = esp_flash_erase_region(NULL, addr, BS_SECTOR_SIZE);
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
    printf("TESTAPP app=%s variant=%s slot=%s addr=0x%" PRIx32 " boot=%" PRIu32 " rtc=%" PRIu32
           " reset=%s wake=%d",
           APP_NAME, CRASH_BEFORE_CONFIRM ? "crash" : "normal", slot_name(slot), own_flash_addr(),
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

/* Start a trial of the other slot (plan §5 step 4), without writing an image. */
static void cmd_trial(void)
{
    int me = own_slot();
    if (me == SLOT_NONE) { printf("TESTAPP not running from a slot\n"); return; }
    int other = 1 - me;
    esp_image_metadata_t md;
    esp_err_t err = verify_slot(other, &md);
    if (err != ESP_OK) { printf("TESTAPP slot %s does not verify: %s\n", slot_name(other), esp_err_to_name(err)); return; }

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
    rec.len[other] = md.image_len;
    memcpy(rec.sha256[other], md.image_digest, 32);
    if (write_record(idx >= 0 ? 1 - idx : 0, &rec) == ESP_OK) {
        printf("TESTAPP trial of slot=%s started, restarting\n", slot_name(other));
        fflush(stdout);
        esp_restart();
    }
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
    uart_driver_install(UART_NUM_0, 256, 0, 0, NULL, 0);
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

    printf("TESTAPP ready (i r s L c v t x)\n");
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
        default: break;
        }
    }
}
