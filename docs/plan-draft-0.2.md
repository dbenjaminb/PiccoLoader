# Picco A/B Loader

**Design, build, install and test plan for on-device CrossPoint updates on the BOOX Picco,
without changing its bootloader, partition table or safeboot**

Draft 0.2 · 19 December 2026 · Prepared for Benjamin ·
**Status: phases 0–5 and 6a pass on an ESP32-S3 N16R8 dev board running Boox's own bootloader; phase 7
on the Picco in progress (installed; SD and Wi-Fi updates pass)**

Draft 0.1 is [`Picco AB Loader Plan.pdf`](../Picco%20AB%20Loader%20Plan.pdf). This draft folds in
the review notes and everything that building and testing the loader found. The code is in this
repository; test logs are in [`docs/logs/`](logs).

## What changed since draft 0.1

| § | Change | Why |
|---|--------|-----|
| 2, 4.4 | The loader image has a DROM and an IROM segment, not "RAM segments only" | Boox's bootloader asserts without them, and reads an app descriptor from segment 0 |
| 3 | Stage 2's window checked against ESP-IDF **v5.5.5** (CrossPoint 2.1.0's version), not v5.4; only `iram_loader_seg` may hold code that runs after loading | Apps may use the lower 12 KB of the bootloader window for static data |
| 3, 9, 10 | **The loader makes boots and wakes faster** (975 → 173 ms for a CrossPoint-sized image) | Boox's bootloader fully verifies the image at 0xE0000 every boot; with the loader that is 61 KB |
| 4.1 | `static_assert`s on the record layout; CRC-32 defined exactly | Review note 5 |
| 4.2 | Falling back writes a VALID record; trials check the record's hash; halt = wait for the watchdog | Review note 4; found in testing |
| 4.3 | Don't port IDF's loader: call it. Three traps listed (RTC writes, RAM XOR corruption, no header check) | All three hit during testing |
| 4.3 | Boox's bootloader detaches UART0 from its pins before starting the app | Found on the dev board |
| 4.4 | Own image packer instead of `esptool elf2image` | elf2image makes a 127 KB image |
| 5 | Confirm before any deep sleep; erase only the blocks needed; one guarded write path; measured times; wider audit | Review notes 3, 6, 7; phase 4 |
| 5, 10 | Write permission through a link-time wrap (`custom_sdkconfig` doesn't work on the Picco); updates from the fork's releases only; version scheme; design moved to the CrossPoint fork | Reading CrossPoint's code and build |
| 8.1 | The dev board runs Boox's real bootloader, partition table and otadata | Review note 1 |
| 8.2 | No button combination needed; Boox's bootloader has no boot log | Found on the Picco |
| 9, 10 | Status and results per phase; risks updated, new ones added | Testing |
| 9 | Phase 5 power is switched by the Pi 4 itself; extra cut points aimed inside the ~17 ms record writes and at records left erased or half written | Phase 5 |

---

## 1. Goal and ground rules

CrossPoint can't update itself on the Picco because Boox's partition table has only one app slot
(`app`, ota_0, 0xE0000, 14.4 MiB). Updating that slot from the running firmware would erase the
code that is running. CrossPoint therefore hides *Check for updates* and *SD firmware update* on
the Picco and installs updates over USB.

This plan puts a small **loader** at the start of that slot and two copies of CrossPoint behind it.
Updates always go to the copy that isn't running, so the running copy and the loader are never
rewritten.

**Hard rules** for every step in this document:

- Never write below 0xE0000: the bootloader, partition table, NVS, otadata and safeboot stay
  exactly as Boox shipped them.
- Never write the running copy or the loader from the device. Only USB installs touch the loader.
- Never overwrite flash from RAM (no "copy to PSRAM, then rewrite myself" step).
- Never burn eFuses or enable Secure Boot or flash encryption. Commands that change eFuses are
  off-limits.

## 2. Flash layout

Everything lives inside the existing `app` partition (0xE0000 to 0xF50000). Both copies start on a
64 KB boundary, which ESP32-S3 app images require for flash mapping.

| Area | Absolute address | Size | Contents |
|------|------------------|------|----------|
| Loader | 0xE0000 | 64 KB | Stage 1 + stage 2 loader image: an ordinary ESP app image of 61,504 bytes. DROM segment (app descriptor + stage 2), IRAM segment (stage 1), 16-byte IROM placeholder |
| Boot state | 0xF0000 | 64 KB | Two 4 KB record sectors at 0xF0000 and 0xF1000; rest reserved |
| Copy A | 0x100000 | 7.125 MiB (0x720000) | A normal CrossPoint Picco `.bin`, unchanged |
| Copy B | 0x820000 | 7.125 MiB (0x720000) | A normal CrossPoint Picco `.bin`, unchanged |
| Spare | 0xF40000 | 64 KB | Unused; the partition ends at 0xF50000 |

The 2.1.0 Picco image is 5,358,560 bytes (about 5.1 MiB), so each copy has roughly 2 MiB of room to
grow. Everything outside these ranges, including `spiffs` at 0xF50000 and `coredump`, is untouched.

*Changed:* draft 0.1 said the loader image would contain RAM segments only. Boox's bootloader
always maps one DROM and one IROM range from the image; with none, a HAL assert that is compiled
into it fails (`mmu_hal_map_region` with length 0). It also reads an `esp_app_desc_t` at the start
of the first segment for its eFuse block-revision check. Hence the DROM segment with the app
descriptor first, and the tiny IROM segment.

## 3. How a boot works

1. **Boox's bootloader** runs as usual, reads otadata, and loads whatever image starts at 0xE0000.
   That is now the loader. It fully verifies it (SHA-256 of the whole image, on every boot and
   every wake from deep sleep), loads it, and jumps to its entry point.
2. **Loader stage 1** (in normal app RAM) checks that every stage-2 segment lies inside the
   bootloader window and below its own stack, copies stage 2 there, and jumps to it. The window is
   free once Boox's bootloader has finished.
3. **Loader stage 2** reads the boot state and chooses copy A or B. It checks that copy (a quick
   header check normally, a full SHA-256 on trials and fallbacks), then hands it to ESP-IDF's own
   bootloader code, which copies its RAM segments into place, maps its flash segments with the MMU
   and jumps to CrossPoint's entry point.
4. **CrossPoint** starts normally. After a successful start it confirms itself in the boot state if
   it was on a trial boot.

### Why two stages are needed

Boox's bootloader refuses to load any segment that overlaps its own memory, so the loader can't be
placed in the bootloader window directly. But CrossPoint's RAM segments can fill almost all of
normal app RAM, so code that loads them can't live there either. ESP-IDF solves the same problem by
guaranteeing that apps never use RAM at or above `iram_loader_seg` for static data. Stage 2 uses
that same window.

Checked against **ESP-IDF v5.5.5**, the version CrossPoint 2.1.0's Arduino core is built with
(`components/bootloader/subproject/main/ld/esp32s3/bootloader.ld` and `memory.ld.in`):

| Region | Range | Rule |
|--------|-------|------|
| `iram_seg` | 0x403C8700–0x403CB700 (12 KB) | Below `SRAM_IRAM_END`: **apps may put static data here**. Only code that runs *before* the app is loaded may live here |
| `iram_loader_seg` | 0x403CB700–0x403D2700 (28 KB) | Code that runs while and after the app's segments are copied |
| `dram_seg` | 0x3FCE2700–0x3FCE7700 (20 KB) | Stage 2 data |
| Stack | up to 0x3FCE9700 | ROM stack, shared by Boox's bootloader, stage 1 and stage 2 |

`SRAM_IRAM_END` = `bootloader_iram_loader_seg_start` = 0x403CB700, asserted in the linker script,
and the same in Boox's bootloader (IDF 5.5.4). Linking stage 2 with IDF's own bootloader linker
script puts IDF's loading code in `iram_loader_seg` automatically; any code of our own that runs
after loading starts must be marked `IRAM_ATTR` (which places it there too).

**Runtime check (review note 2, settled):** ESP-IDF's `verify_load_addresses()` refuses any segment
that overlaps stage 2's stack, its DRAM (data, bss, rodata) or its loader code. Stage 2 uses IDF's
loader, so it gets that check without extra code.

## 4. Loader design

### 4.1 Boot state record

The boot state works like ESP-IDF's otadata: two sectors, each with a sequence number and a
checksum. The newest valid record wins, and an interrupted write can only damage the sector being
written.

```c
#define BS_MAGIC  0x52444C50u           /* "PLDR" */
enum { SLOT_A = 0, SLOT_B = 1 };
enum { STATE_VALID = 1, STATE_TRIAL = 2 };

typedef struct {
    uint32_t magic;          /* BS_MAGIC */
    uint32_t format;         /* 1 */
    uint32_t seq;            /* higher wins; increments on every write */
    uint8_t  active;         /* slot to boot */
    uint8_t  state;          /* VALID or TRIAL */
    uint8_t  fallback;       /* slot to return to if a trial fails */
    uint8_t  max_tries;      /* 1..32, e.g. 3 */
    uint32_t len[2];         /* image length in each slot */
    uint8_t  sha256[2][32];  /* esptool's appended image hash, per slot */
    uint32_t crc32;          /* over every field above */
    uint32_t tries;          /* starts 0xFFFFFFFF; NOT covered by crc32 */
} boot_state_t;              /* 96 bytes; one per 4 KB sector at 0xF0000 / 0xF1000 */

_Static_assert(sizeof(boot_state_t) == 96, "layout");
_Static_assert(offsetof(boot_state_t, crc32) == 88, "layout");
_Static_assert(offsetof(boot_state_t, tries) == 92, "layout");
```

`tries` sits after the checksum because the loader changes it in place by clearing one bit per
trial boot. Flash bits can go from 1 to 0 without an erase, so counting boots costs no erase cycles
and can't corrupt the rest of the record.

`crc32` is zlib's CRC-32 of the first 88 bytes, which on the chip is `esp_rom_crc32_le(0, rec, 88)`.
The struct lives in one shared header (`common/boot_state/include/boot_state.h`) used by the loader
and the apps. The `static_assert`s keep host tools (`tools/mkstate.py`) and the C struct from
drifting apart (review note 5).

### 4.2 Choosing what to boot

```
rec = newest record with good magic + crc32 and max_tries in 1..32 (check both sectors)
if no record: boot A if A passes the quick check, else B, else halt

if rec.state == TRIAL:
    used = number of cleared bits in rec.tries
    if used >= rec.max_tries:
        write new record: active = rec.fallback, state = VALID, seq + 1
        boot rec.fallback
    else:
        clear one more bit in rec.tries; if that write fails, fall back (below)
        full check of rec.active: SHA-256 of the whole image against the image's appended hash
            AND against rec.len / rec.sha256 for that slot (it must be the image the updater meant)
        if it passes: boot rec.active
        else: fall back to rec.fallback (below)

if rec.state == VALID:
    quick check of rec.active
    if it passes: boot it
    else: fall back to the other slot (below)

fall back to slot S:
    full check of S
    write new record: active = S, state = VALID, seq + 1   (so later boots don't repeat the SHA)
    boot S; if S fails too, halt

halt: stop and let the RTC watchdog reset the chip (it tries again)
```

- **Quick check:** header magic, chip id (ESP32-S3) and chip-revision range, segment count, "hash
  appended" flag, segment table readable (`esp_image_get_metadata()`), image length within the slot.
- **Full check:** quick check plus SHA-256 over the image (`bootloader_sha256_flash_contents()`)
  compared with the appended hash and, if the record names one, the record's hash.
- *Changed (review note 4):* a fallback now writes a VALID record for the slot it fell back to.
  Without it, every later boot would repeat the failed check and the full SHA-256.
- In stage 2, "halt" can't print anything on the Picco (no console). ROM download mode stays
  available, so USB recovery always works.

A full SHA-256 check runs only when a new image is first tried, or on a fallback. Normal boots and
wakes from deep sleep do the quick check only.

**Measured on the dev board:** stage 2's full SHA-256 of a 5.25 MB image takes about 0.4 s. Deep-sleep
wakes reach `app_main` in 173 ms with the loader, whatever the image size. Without the loader, the
same apps reach it in 202 ms (254 KB) and 975 ms (5.25 MB), because Boox's bootloader verifies the
whole image at 0xE0000 on every boot. So the loader makes every boot and wake **faster**, by about
0.8 s for a CrossPoint-sized image.

### 4.3 Loading and starting the image

*Changed:* draft 0.1 proposed porting parts of `bootloader_utility.c`. That isn't needed. Stage 2 is
built as an ESP-IDF bootloader, so it calls IDF's own code: `bootloader_utility_load_boot_image()`
with a `bootloader_state_t` whose only OTA entry is the chosen copy. (With the other copy as a
second entry, IDF would start it unchecked if the chosen one failed to load; with one entry a failed
load resets instead.) That code:

- walks the image header and copies IRAM, DRAM and RTC segments to their load addresses, skipping
  RTC segments when waking from deep sleep, so CrossPoint's RTC data survives (phase 2: 200 of 200
  wakes);
- refuses segments that overlap stage 2 (section 3);
- disables the cache, unmaps everything, maps DROM and IROM from the chosen copy's flash offset,
  adds IDF's extra DROM page at the end of the DROM address space (apps use it to find their
  partition, so CrossPoint will report `app` as its running partition), enables the cache and
  jumps to the entry point;
- never writes otadata on this path.

**Three traps, all found in testing:**

1. **Don't use `CONFIG_BOOTLOADER_SKIP_VALIDATE_*`** to skip the SHA on normal boots. Those options
   select `BOOTLOADER_RESERVE_RTC_MEM`, and IDF's loader then writes a block into RTC fast memory on
   every boot, which breaks the "don't touch RTC memory" rule. Stage 2 instead redirects
   `bootloader_load_image()` to IDF's `bootloader_load_image_no_verify()` at link time
   (`-Wl,--wrap`). The wrapper is `IRAM_ATTR`, so it lives in `iram_loader_seg`.
2. **Don't call `esp_image_verify()` and then a no-verify load in the same boot.** The verify sets a
   static `ram_obfs_value`, and the later load then "de-obfuscates" (XORs) RAM segments it copied in
   plain form. The app dies at its first instruction. Stage 2 runs its own SHA-256 instead.
3. **The no-verify load doesn't check the header magic or chip id,** so a copy with a broken header
   would boot. Stage 2's quick check does it.

**GPIOs, peripherals and RTC memory:** the loader must not touch them. On the Picco, GPIO4 is held
high through deep sleep and GPIO0 controls a peripheral power rail. The Picco build of the loader
has no console and changes no pins.

*New:* **Boox's bootloader detaches UART0 from its pins before starting the app.** It is built
without a UART console, so it calls `release_default_console_io()`: GPIO43 (U0TXD) becomes a plain
GPIO with its output disabled, and U0RXD is disconnected. An app that uses UART0 then runs but is
silent and deaf, which looks like a hang. The test apps (and the dev build of the loader, which logs
on UART0) re-attach GPIO43/44 first thing. This happens with or without the loader, so it changes
nothing for CrossPoint. CrossPoint's console shows up as native USB on the Picco (303a:4001), so it
is probably unaffected; phase 6a confirmed its log arrives on native USB (303a:1001 on the dev board).

Also found: Boox's bootloader switches the flash to QIO at runtime, though its image header says DIO.
Stage 2 leaves the flash mode alone.

### 4.4 Building the loader

The loader is a bare-metal program, like the ESP-IDF bootloader: no FreeRTOS and no heap.

- **Stage 2** (`loader/stage2`) is an ESP-IDF v5.5.5 *bootloader override* (`bootloader_components/main`),
  built with `idf.py bootloader` and linked by IDF's own bootloader linker script. It reads flash
  through `bootloader_mmap()`, fresh after every write, and writes with IDF's bootloader flash
  functions (erase the sector, write, read back and compare). Two builds:
  - `loader/build.sh picco`: no console, logging compiled out, no pin changes (14 KB stage 2).
  - `loader/build.sh dev`: logs on UART0 and re-attaches its pins (21 KB stage 2).
- **Stage 1** (`loader/stage1`) is freestanding C (about 370 bytes of code) linked at 0x40380000 by
  its own linker script. It holds stage 2's `bootloader.bin` as flash rodata.
- **Packing:** *changed:* `esptool elf2image` can't build this image within 64 KB. It always places
  the next flash segment in a later 64 KB page, giving 127 KB. `loader/stage1/mkimage.py` writes
  the app image itself: DROM at offset 0x20, IRAM, a padding segment, and the IROM placeholder at
  file offset 0xF000 (so it maps 0x4200F000), then the checksum and appended SHA-256. The result is
  61,504 bytes, and `esptool image-info` validates it.

## 5. CrossPoint changes (in the fork)

The CrossPoint side is built in a fork, [crosspoint-reader-picco-ota](https://github.com/dbenjaminb/crosspoint-reader-picco-ota). Its
reference page, [docs/picco-ab-updates.md](https://github.com/dbenjaminb/crosspoint-reader-picco-ota/blob/develop/docs/picco-ab-updates.md), is the source for the CrossPoint
side: the design as built, the implementation plan (one commit per change), the maintainer's
decisions and the hardware checks for each change. This repository stays the source for the
loader and for the boot-state record (`common/boot_state/include/boot_state.h`); the fork pins
the record layout with `static_assert`s, and its host tests check its records against
`tools/mkstate.py`'s.

**Status (2026-12-20):** changes 1–9 are done, reviewed and merged into the fork's `develop`
(PR #4 for 1–5, PR #5 for 6–9, PR #6 for the 2.1.0-ab.3 version and docs); work continues on `develop`. All are host-tested
where testable and built for the Picco; GitHub CI builds the Picco on every push. The fork's
first release, [`2.1.0-ab.1`](https://github.com/dbenjaminb/crosspoint-reader-picco-ota/releases/tag/2.1.0-ab.1)
(marked experimental), carries the Picco image `crosspoint-2.1.0-ab.1-picco.bin`; the latest,
[`2.1.0-ab.3`](https://github.com/dbenjaminb/crosspoint-reader-picco-ota/releases/tag/2.1.0-ab.3), is the same code
with a new version number (`2.1.0-ab.2` was a local test build, never published). Phase 6a (2026-12-20) ran it
on the dev board behind the loader: it starts and runs, and goes into deep sleep. On the Picco (phase 7, 2026-12-20) it
installed behind the loader and passed reading, sleep and wake, an SD update (A to B) and a Wi-Fi update to
`2.1.0-ab.3` (B to A), each with trial and confirm; the rollback of a broken build is still to test.

What the firmware does, in short:

1. **Detect the loader** from where the running image starts: its app descriptor sits 0x20 bytes
   into the image, so 0x100020 means copy A, 0x820020 copy B, anything else (0xE0020 for a
   normal install) no loader. No record is needed. *(Changed from the earlier plan, which read
   0xF0000 for a valid record: a normal install at 0xE0000 extends into copy A's range, so
   only an exact image start is safe.)*
2. **Allow writes to the inactive copy and the boot state, and nowhere else.** The prebuilt
   Arduino core has `CONFIG_SPI_FLASH_DANGEROUS_WRITE_ABORTS=y` and `custom_sdkconfig` is not an
   option on the Picco, so the Picco builds link with
   `-Wl,--wrap=esp_partition_main_flash_region_safe`. Under the loader the wrapper allows only a
   range wholly inside the other copy or the two boot-state sectors; every other write still
   aborts, and without the loader nothing changes.
3. **SD update:** check the file (size ≤ 7.125 MiB, appended SHA-256 required), write the
   inactive copy 64 KB at a time, read it back from flash and compare its SHA-256 with the
   image's appended hash, then write the TRIAL record (active = new copy, fallback = running
   copy, the image's `len` and `sha256`) and restart. otadata is never touched.
4. **Confirm** once the first screen is shown (not after a crash), and before any deep sleep:
   otherwise each wake uses up a trial try and runs a full SHA-256.
5. **Show the SD update** in Settings when the loader is present (never without it). Before the
   long file check it refuses while the running copy is still on trial ("Restart the device,
   then try again").
6. **Refuse images without the A/B marker** (`CROSSPOINT-AB-V1:picco;`, carried by every Picco
   build of the fork): an upstream build has no confirm step and would roll back after three
   starts, so it is refused before anything is written.
7. **Wi-Fi updates** (*Check for updates*, shown wherever the SD update is) fetch the fork's
   own latest release, download the Picco image to the SD card (about 6 MB free needed) and
   install it through the SD path, so the same checks apply; the file is deleted afterwards.
8. **About** shows the running copy (`A`, `B`, `(on trial)`, or `Single (no A/B loader)`).
9. **Version check** orders pre-releases within one series (`2.1.0-ab.1` < `2.1.0-ab.2` <
   `2.1.0`). Release rules: tag exactly `2.1.0-ab.N` (no `v`), a normal GitHub release, no
   release-candidate builds.

CrossPoint's normal USB upload and web installer write at 0xE0000, which replaces the loader
with a plain install: a safe way back (section 8.3), but it ends A/B updates.

**Power loss is safe at every step.** While the copy is written and read back, the boot state
still points at the old copy. A torn record write fails its checksum, so the older record wins.
A crash or power loss before the confirm uses up a try, and after three tries the loader returns
to the old copy. (Phase 5: 190 cuts, all pass.)

**Measured costs** (dev board, 5.25 MB image): erase 1.7 s (mostly blank) to 12.3 s (full);
read-back SHA-256 1.6 s; `esp_image_verify()` 0.5 s; the trial boot adds about 0.4 s once. The
transfer itself depends on the path: 121 s over a 921600-baud UART in the test; Wi-Fi and SD will
differ.

## 6. Repository and tools

| Path | Purpose |
|------|---------|
| `loader/` | Stage 1 (C, linker script, `mkimage.py` packer) and stage 2 (IDF bootloader override); `build.sh dev\|picco` → `out/loader.bin` / `out/loader-picco.bin` |
| `common/boot_state/` | The boot-state record and helpers, shared by the loader and the apps |
| `test-apps/testapp/` | One ESP-IDF test app built as `app_a`, `app_b`, `app_b_crash` (crashes before confirming), `app_b_v2`, `app_a_v3`, `app_b_big` (5.25 MB). Prints one status line per boot, confirms trials, and takes commands over serial: info, restart, deep sleep, a 200-cycle sleep loop, crash, verify, start a trial, erase the boot state, **receive an image for the other slot**, test the write guard, and (phase 5) stop inside a record write. Prints a marker line before each risky step; after a power-on it ignores input for 1.5 s, then prints `TESTAPP ready` |
| `tools/mkstate.py` | Builds the boot-state sectors (`state.bin`) for a given active slot, state and images |
| `tools/mkflash.sh` | Merges Boox's boot area, loader, state and both apps into a 16 MB image (for QEMU); fails if an app is over 7 MiB |
| `tools/phase0.py` | Loader scenarios in QEMU, or on the dev board with `TARGET=board` |
| `tools/phase2.py`, `tools/phase4.py` | Deep-sleep loop; update scenarios and the host side of the upload protocol |
| `tools/phase5.py`, `tools/usbpower.py` | Power cuts at 13 points of an update, with checks after each; switching the Pi 4's USB port power in ~1 ms |
| `boox/` | Boox's bootloader, partition table and otadata cut from your own backup (not in the repository) |
| `docs/` | This plan, test logs (`docs/logs/phase0`, `phase1`, `phase2`, `phase4`, `phase5`) |

## 7. Tool setup

Use the same ESP-IDF version as CrossPoint's Arduino core (**v5.5.5** for CrossPoint 2.1.0), so the
linker addresses and bootloader code match. On macOS: install the prerequisites with Homebrew, then
ESP-IDF with Espressif's EIM installer, then QEMU through `idf_tools.py install qemu-xtensa`. On the
Raspberry Pi (64-bit OS): install the apt prerequisites, clone ESP-IDF v5.5.5, run
`./install.sh esp32s3`, then add QEMU the same way. On Linux, add yourself to the `dialout` group for
USB serial access.

*New:* install a current esptool (v5) separately, e.g. in its own virtualenv. IDF bundles esptool
v4, whose commands use underscores (`write_flash`). QEMU needs `-m 32M` and an eFuse file to boot an
ESP32-S3 image; `tools/qemu-run.sh` passes both.

## 8. Installing

### 8.1 N16R8 development board

*Changed (review note 1):* the dev board runs **Boox's own bootloader, partition table and otadata**,
cut from the Picco backup (section 8.2 step 2), so every test goes through the same hand-over as the
Picco. The board needs 16 MB flash and should have 8 MB PSRAM.

```sh
esptool -p PORT flash-id                                   # expect 16MB
esptool -p PORT read-flash 0 0x1000000 devboard-orig.bin   # keep a backup of the board
esptool -p PORT erase-region 0x9000 0xD7000                # old NVS/app data; no Picco NVS is copied
esptool -p PORT write-flash 0x0 boox/bootloader.bin 0x8000 boox/partition-table.bin \
    0x15000 boox/otadata.bin                               # otadata already selects ota_0
loader/build.sh dev && tools/build-testapps.sh
python3 tools/mkstate.py --active A --img-a out/app_a.bin --img-b out/app_b.bin -o out/state.bin
esptool -p PORT write-flash 0xE0000 out/loader.bin 0xF0000 out/state.bin \
    0x100000 out/app_a.bin 0x820000 out/app_b.bin
```

Boox's bootloader prints nothing (logging is compiled out), so the first output after the ROM's
lines is the dev loader's own `pldr:` messages, then the app's.

The board's USB-UART and the Picco can both appear as `/dev/ttyACM0`. Check which device it is
(`udevadm info`) before every write; the test tools refuse to flash anything but the board's USB-UART.

### 8.2 BOOX Picco (only after the dev-board phases pass)

1. Charge it and connect it over USB. *Changed:* esptool's normal USB reset puts the Picco into
   ROM download mode; no button combination is needed.
2. Back up the whole flash twice, without letting the Picco boot in between, and compare:

   ```sh
   esptool read-flash 0 0x1000000 picco-stock-1.bin
   esptool --before no-reset read-flash 0 0x1000000 picco-stock-2.bin
   sha256sum picco-stock-*.bin        # the two hashes must match
   espefuse summary                   # read-only: Secure Boot and flash encryption must be off
   ```

   > **Privacy:** keep the backups private; NVS can contain saved Wi-Fi details. `summary` only
   > reads eFuses. Never run any `espefuse burn-*` command.

3. Record the Boox bootloader's details: extract 0x0 to 0x8000 from the backup, run
   `esptool image-info` on it, and look for an ESP-IDF version string. *Done for this Picco:* ESP-IDF
   5.5.4, built Sep 14 2026, logging compiled out, so there is no boot log to read.
4. Install the silent loader, a boot state pointing at A, and the fork's latest Picco release as copy A
   (currently `crosspoint-2.1.0-ab.3-picco.bin` from the fork's releases page; an upstream build has no
   confirm step and no A/B marker). The full commands, with the checks before and after, are in the
   README, section 8.2 steps 4 to 6. *Done 2026-12-20* on this Picco with `2.1.0-ab.1`.

### 8.3 Removing it

Flash a normal CrossPoint Picco build at 0xE0000 with CrossPoint's web flasher or
`esptool write-flash 0xE0000 crosspoint-X-picco.bin`. That overwrites the loader; leftover data later
in the slot is harmless. For a full restore, write the backup back with
`esptool write-flash 0x0 picco-stock-1.bin`. The chip's ROM download mode can't be overwritten, so
USB recovery is always available.

## 9. Test plan

Each phase must pass before the next starts. Serial logs of every run are in `docs/logs/`.

| Phase | Where | What to do | Passes when | Status (19 Dec 2026) |
|-------|-------|-----------|-------------|--------|
| 0. Emulator | QEMU | `tools/phase0.py`: builds 16 MB images with Boox's boot area and runs them | App A prints; switching the record makes B print; a corrupted B falls back to A; trial, rollback and no-record cases behave | **Pass** 12/12 |
| 1. Handoff | N16R8 | `TARGET=board tools/phase0.py`, behind Boox's bootloader | Same as phase 0 on real hardware; 50 reboots in a row | **Pass** 12/12 |
| 2. Deep sleep | N16R8 | `tools/phase2.py`: app_a sleeps 5 s on a timer, 200 cycles, Picco build of the loader; compare with the same app without the loader | No failed wakes; RTC data survives; loader adds well under 100 ms on quick-check boots | **Pass** 200/200. The loader *saves* time: 173 vs 202 ms (254 KB app), 173 vs 975 ms (5.25 MB) |
| 3. Rollback | N16R8 | Trial of a B that crashes before confirming | After 3 tries the loader writes a VALID record for A and boots it | **Pass** (`trial_b_crash_rollback`) |
| 4. Updates | N16R8 | `tools/phase4.py`: the running app receives the other copy over serial, verifies it, starts a trial; the new copy confirms. Also refused uploads, the write guard, a 5.25 MB image, 20 updates in a row | B becomes VALID; a second update returns to A; bad uploads change nothing | **Pass** 9/9 |
| 5. Power cuts | N16R8 | Cut power at chosen points during erase, write, verify, record write and the trial boot; at least 20 cuts per point. Power switched by the host: the Pi 4's own USB port power (`tools/usbpower.py`) | Always boots a working copy; never needs USB recovery | **Pass** 190/190 (`tools/phase5.py`): 20 cuts each during erase, write, verify, the TRIAL record write, the trial boot and the confirm; 10 late in the write; 5 each with a record left erased or half written; 40 more aimed inside the 17 ms record writes. Every cut: board came back by itself on the old copy or the confirmed new one, and the next update worked |
| 6. Real image | N16R8 | `crosspoint-2.1.0-ab.1-picco.bin` in copy A | CrossPoint's start-up log appears. Missing-hardware errors after that are expected | Phase 6a **Pass** (2026-12-20, no SD): hand-over, start-up, 10-min auto-sleep. Wake from CrossPoint's sleep not seen on the dev board (BOOT = GPIO0 did not wake it): checked in phase 7. Full phase 6 (SD) skipped |
| 7. Picco | Picco | Install as in 8.2. Read, sleep and wake 50 times, SD update, Wi-Fi update, then a deliberately broken build. Measure wake time with and without the loader | Everything works as before; the broken build rolls back on its own; wakes are not slower | **In progress** (2026-12-20): install, reading, sleep/wake on battery, SD update A to B and Wi-Fi update B to A (2.1.0-ab.3) pass; 50 cycles, broken build, wake time to do. Details: README section 9, "Phase 7 on the Picco" |

*Changed:* timings come from the app's own timestamp (time since reset at `app_main`), so no GPIO
toggle is needed.

## 10. Risks and open questions

| Item | Why it matters | Status / how to settle it |
|------|----------------|---------------------------|
| Boox bootloader behaviour | Its image checks, watchdog and side effects decide what the loader must handle | **Mostly settled.** IDF 5.5.4; no boot log (logging compiled out); fully verifies the image at 0xE0000 every boot; needs DROM + IROM segments and an app descriptor; releases UART0's pins; switches flash to QIO. Learned by testing on the dev board, which runs this exact bootloader |
| Bootloader watchdog | If the RTC watchdog is still running, a slow loader could be reset mid-boot | **Settled.** Stage 2's `bootloader_init()` re-arms it; the longest step, the full SHA-256 of a 5.25 MB image, takes about 0.4 s |
| Protected-write check | The prebuilt core aborts on writes inside the running partition | **Implemented in the fork** (change 2): link-time wrap of `esp_partition_main_flash_region_safe`, allowing only the inactive copy and the boot state under the loader. Not yet tested on hardware |
| Update source | Upstream builds can't confirm a trial, so they roll back | **Decided:** Picco builds update from the fork's releases (fork change 7, **implemented**, not yet tested on hardware) and refuse images without the A/B marker (change 6, **implemented**, not yet tested on hardware) |
| Version scheme | CrossPoint's version check can't order pre-release suffixes (`2.1.0-ab.1` = `2.1.0-ab.2`) | **Decided:** extend the check to order pre-release suffixes (fork change 9, **implemented**) |
| RAM window | Stage 2 must never overlap CrossPoint's segments | **Settled for v5.5.5.** Linked with IDF's own script; IDF checks overlaps at runtime. Re-check whenever CrossPoint moves to a new ESP-IDF version |
| Image growth | A copy is limited to 7.125 MiB | `tools/mkflash.sh` fails above 7 MiB; CrossPoint's Picco build should fail there too |
| Assumptions in CrossPoint | Code may expect its image at partition offset 0 | **Audited** in the fork's reference page ("Code this touches"): `runningPartitionChipId()` reads the loader's header (same chip id, fine); no `getSketchSize()` / `getSketchMD5()` |
| USB web flasher | Writing at 0xE0000 removes the loader | *New.* Loader-aware option or a warning (section 5) |
| Confirm before sleep | An unconfirmed copy that sleeps uses up its tries and rolls back | *New.* Confirm before the first deep sleep (section 5, item 4) |
| Different flash chip | The dev board has Boya flash; the Picco has GigaDevice | *New.* Phase 7 repeats the boot, sleep and update tests on the Picco |
| Flash wear | Each update writes two records plus a few bit-clears | Negligible; no action needed |

## 11. Path to upstream

Develop the loader in its own repository (now
[github.com/dbenjaminb/PiccoLoader](https://github.com/dbenjaminb/PiccoLoader)) and keep it opt-in, so
CrossPoint's default stays Boox's untouched layout. Once phases 0 to 7 pass, share the design and test
logs in discussion #4309 (github.com/crosspoint-reader/crosspoint-reader/discussions/4309) and propose:
a clearly marked "A/B updates" option in the web flasher, updater support that turns on only when the
boot state is present, and a documented way back to the standard layout. *New:* the faster wakes
(section 4.2) are a reason to propose it beyond updates, once phase 7 confirms them on a Picco.

## References

- ESP-IDF: `components/bootloader_support/src/bootloader_utility.c` (image loading and MMU mapping)
- ESP-IDF: `components/bootloader_support/src/esp_image_format.c` (image checks, `verify_load_addresses()`, `ram_obfs_value`)
- ESP-IDF: `components/bootloader/subproject/main/ld/esp32s3/bootloader.ld` (bootloader RAM window)
- ESP-IDF: `components/esp_partition/partition_target.c` (protected flash regions)
- ESP-IDF: `examples/custom_bootloader/bootloader_override`
- CrossPoint 2.1.0: `partitions_picco.csv`, `scripts/app_only_upload.py`, `src/network/OtaUpdater.cpp`,
  `src/activities/settings/SettingsActivity.cpp`
- ESP-IDF QEMU guide: docs.espressif.com, API Guides › Tools › QEMU
