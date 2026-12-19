/*
 * Picco A/B loader, stage 1 (plan §3 step 2).
 *
 * Boox's bootloader loads this image from 0xE0000 like any app and calls
 * stage1_entry(), which runs from normal app IRAM. It copies stage 2 (an IDF
 * bootloader image, embedded below as flash rodata) into the IDF bootloader
 * RAM window, which is free once Boox's bootloader has handed over, and calls
 * stage 2's entry point. No heap, no data/bss, no peripherals; the stack is
 * the one Boox's bootloader ran on (the ROM's), which stage 2 also uses.
 *
 * The image also needs real flash-mapped segments: Boox's bootloader always
 * maps a DROM and an IROM range (an empty one fails a HAL assert), and reads
 * an esp_app_desc_t from the start of segment 0 for its eFuse revision check.
 */
#include <stdint.h>
#include <stddef.h>

#ifndef STAGE2_BIN
#error "build with -DSTAGE2_BIN=\"path/to/bootloader.bin\""
#endif
#ifndef LOADER_VERSION
#define LOADER_VERSION "dev"
#endif

/* Stage 2 may only land in the IDF 5.5.5 bootloader window (bootloader.ld):
 * iram_seg + iram_loader_seg, and dram_seg. Never the stack above it. */
#define S2_IRAM_LO   0x403C8700u
#define S2_IRAM_HI   0x403D2700u
#define S2_DRAM_LO   0x3FCE2700u
#define S2_DRAM_HI   0x3FCE7700u
#define STACK_GUARD  0x400u           /* keep clear below the current SP */
#define ESP_CHIP_ID_ESP32S3  9u

/* esp_app_desc_t, ESP-IDF v5.5 layout (256 bytes). */
typedef struct {
    uint32_t magic_word;
    uint32_t secure_version;
    uint32_t reserv1[2];
    char version[32];
    char project_name[32];
    char time[16];
    char date[16];
    char idf_ver[32];
    uint8_t app_elf_sha256[32];
    uint16_t min_efuse_blk_rev_full;
    uint16_t max_efuse_blk_rev_full;
    uint8_t mmu_page_size;
    uint8_t reserv3[3];
    uint32_t reserv2[18];
} app_desc_t;
_Static_assert(sizeof(app_desc_t) == 256, "esp_app_desc_t size");

__attribute__((section(".flash.appdesc"), used))
const app_desc_t esp_app_desc = {
    .magic_word = 0xABCD5432u,
    .version = LOADER_VERSION,
    .project_name = "picco-ab-loader",
    .time = __TIME__,
    .date = __DATE__,
    .idf_ver = "v5.5.5",
    .min_efuse_blk_rev_full = 0,
    .max_efuse_blk_rev_full = 199,      /* IDF 5.5 default */
    .mmu_page_size = 16,                /* log2(64 KB) */
};

/* Stage 2 image, as built by IDF (build/bootloader/bootloader.bin). */
extern const uint8_t stage2_start[], stage2_end[];
__asm__(".section .flash.rodata.stage2, \"a\"\n"
        ".balign 16\n"
        ".global stage2_start\n"
        "stage2_start:\n"
        ".incbin \"" STAGE2_BIN "\"\n"
        ".global stage2_end\n"
        "stage2_end:\n"
        ".previous\n");

/* Never executed: Boox's bootloader needs an IROM segment to map. */
__attribute__((section(".flash.text.dummy"), used))
const uint32_t irom_placeholder[4] = { 0x50494343u, 0x4F2D4C44u, 0x52000000u, 0 };

static inline uint32_t rd32(const uint8_t *p)
{
    return *(const volatile uint32_t *)p;
}

static inline uint32_t current_sp(void)
{
    uint32_t sp;
    __asm__ volatile("mov %0, a1" : "=r"(sp));
    return sp;
}

static int in_range(uint32_t a, uint32_t len, uint32_t lo, uint32_t hi)
{
    return a >= lo && a <= hi && len <= hi - a;
}

static void __attribute__((noreturn)) stop(void)
{
    /* Boox's bootloader leaves the RTC watchdog running; it resets the chip. */
    for (;;) {
    }
}

void __attribute__((noreturn)) stage1_entry(void)
{
    const uint8_t *img = stage2_start;
    const uint32_t size = (uint32_t)(stage2_end - stage2_start);
    if (size < 24 || img[0] != 0xE9 || (rd32(img + 12) & 0xFFFF) != ESP_CHIP_ID_ESP32S3) {
        stop();
    }
    const uint32_t count = img[1];
    const uint32_t entry = rd32(img + 4);
    const uint32_t sp = current_sp();

    /* Pass 1: check every segment before writing anything. */
    uint32_t off = 24;
    for (uint32_t i = 0; i < count; i++) {
        if (off + 8 > size) stop();
        uint32_t load = rd32(img + off), len = rd32(img + off + 4);
        off += 8;
        if (len > size - off || (len & 3) || (load & 3)) stop();
        int ok = in_range(load, len, S2_IRAM_LO, S2_IRAM_HI) ||
                 (in_range(load, len, S2_DRAM_LO, S2_DRAM_HI) && load + len <= sp - STACK_GUARD);
        if (!ok) stop();
        off += len;
    }
    if (!in_range(entry, 4, S2_IRAM_LO, S2_IRAM_HI)) stop();

    /* Pass 2: copy. Word stores, because IRAM takes only 32-bit writes. */
    off = 24;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t load = rd32(img + off), len = rd32(img + off + 4);
        off += 8;
        volatile uint32_t *dst = (volatile uint32_t *)load;
        for (uint32_t w = 0; w < len / 4; w++) {
            dst[w] = rd32(img + off + 4 * w);
        }
        off += len;
    }
    __asm__ volatile("memw");

    ((void (*)(void))entry)();
    stop();
}
