# PiccoLoader: A/B updates for CrossPoint on the BOOX Picco

*Loader for Split Image Booting on One Partition of Boox Picco.*

A small two-stage loader that lets [CrossPoint](https://github.com/crosspoint-reader/crosspoint-reader)
update itself on the BOOX Picco (ESP32-S3), **without changing Boox's bootloader, partition
table or safeboot**. It puts a loader at the start of the Picco's only app slot and two copies of
CrossPoint behind it. Updates always go to the copy that isn't running. A new copy boots on trial
and rolls back on its own if it never confirms.

> **Status: experimental.** The loader is written and passes phases 0–5: in QEMU, and on an
> ESP32-S3 N16R8 dev board that runs Boox's real bootloader (hand-over, 200 deep-sleep wakes,
> rollback, updates written by the running copy, and 190 power cuts during updates). It is installed on one Picco
> (phase 7, in progress). CrossPoint support is written in the fork and released (latest `2.1.0-ab.3`). On one Picco
> so far: install, reading, sleep and wake, an SD card update (copy A to B) and a Wi-Fi update (B to A) work; the
> rollback of a broken build is not tested yet (section 9). Install steps: section 8.2. Don't install it on a device you can't recover over USB.

The design comes from *Picco A/B Loader: design, build, install and test plan* (draft 0.1,
[`Picco AB Loader Plan.pdf`](docs/Picco%20AB%20Loader%20Plan.pdf)). This README summarizes that plan and
lists where the implementation departs from it. [`docs/plan-draft-0.2.md`](docs/plan-draft-0.2.md) is
the updated plan, with those findings and the test results folded in. [`docs/PROGRESS.md`](docs/PROGRESS.md) is the working log:
device facts, findings, test results and next steps.

---

## 1. Goal and ground rules

CrossPoint can't update itself on the Picco because Boox's partition table has only one app slot
(`app`, ota_0, 0xE0000, 14.4 MiB). Updating that slot from the running firmware would erase the
code that is running. So CrossPoint hides *Check for updates* and *SD firmware update* on the
Picco, and updates go over USB.

PiccoLoader puts a small **loader** at the start of that slot, with two copies of CrossPoint
behind it. Updates always go to the copy that isn't running, so neither the running copy nor the
loader is ever rewritten.

**Hard rules:**

- Never write below 0xE0000. The bootloader, partition table, NVS, otadata and safeboot stay
  exactly as Boox shipped them.
- Never write the running copy or the loader from the device. Only USB installs touch the loader.
- Never overwrite flash from RAM (no "copy to PSRAM, then rewrite myself" step).
- Never burn eFuses, and never enable Secure Boot or flash encryption. Commands that change eFuses
  are off-limits.

## 2. Flash layout

Everything lives inside the existing `app` partition (0xE0000 to 0xF50000). Both copies start on
a 64 KB boundary, which ESP32-S3 app images need for flash mapping.

| Area       | Address  | Size                  | Contents |
|------------|----------|-----------------------|----------|
| Loader     | 0xE0000  | 64 KB                 | Stage 1 + stage 2 loader image (an ordinary ESP app image) |
| Boot state | 0xF0000  | 64 KB                 | Two 4 KB record sectors at 0xF0000 and 0xF1000; rest reserved |
| Copy A     | 0x100000 | 7.125 MiB (0x720000)  | A normal CrossPoint Picco `.bin`, unchanged |
| Copy B     | 0x820000 | 7.125 MiB (0x720000)  | A normal CrossPoint Picco `.bin`, unchanged |
| Spare      | 0xF40000 | 64 KB                 | Unused; the partition ends at 0xF50000 |

The CrossPoint 2.1.0 Picco image is 5,358,560 bytes (about 5.1 MiB), so each copy has about
2 MiB of room to grow. Everything outside these ranges is untouched, including `spiffs` at
0xF50000 and `coredump`.

The Picco's partition table, read from the device:

| Name     | Type | SubType  | Offset   | Size     |
|----------|------|----------|----------|----------|
| nvs      | data | nvs      | 0x9000   | 0xC000   |
| otadata  | data | ota      | 0x15000  | 0x2000   |
| safeboot | app  | factory  | 0x20000  | 0xC0000  |
| app      | app  | ota_0    | 0xE0000  | 0xE70000 |
| spiffs   | data | spiffs   | 0xF50000 | 0x80000  |
| coredump | data | coredump | 0xFD0000 | 0x10000  |

## 3. How a boot works

1. **Boox's bootloader** runs as usual, reads otadata, and loads the image at 0xE0000, which is
   now the loader. It sees a valid, small app image and jumps to its entry point.
2. **Loader stage 1** (in normal app RAM) copies stage 2 into the RAM window that ESP-IDF reserves
   for the bootloader, then jumps there. Boox's bootloader is finished by then, so the window is free.
3. **Loader stage 2** reads the boot state and chooses copy A or B. It checks that copy, loads its
   RAM segments, maps its flash segments with the MMU, and jumps to CrossPoint's entry point,
   exactly as the ESP-IDF bootloader would.
4. **CrossPoint** starts normally. If it was on a trial boot, it confirms itself in the boot state
   once it has started cleanly.

### Why two stages

Boox's bootloader refuses to load any segment that overlaps its own memory, so the loader can't go
into the bootloader window directly. But CrossPoint's RAM segments can fill almost all of normal
app RAM, so code that loads them can't live there either. ESP-IDF solves the same problem: it
guarantees that apps never use RAM at or above the bootloader window for static data. Stage 2 uses
that window.

Checked against ESP-IDF **v5.5.5**, the version CrossPoint 2.1.0's Arduino core uses:

| Region            | Range                   | Use |
|-------------------|-------------------------|-----|
| `iram_seg`        | 0x403C8700–0x403CB700   | Below `SRAM_IRAM_END`: **apps may use it for static data**. Only code that runs *before* loading may live here |
| `iram_loader_seg` | 0x403CB700–0x403D2700   | Code that runs while the app is loaded (28 KB) |
| `dram_seg`        | 0x3FCE2700–0x3FCE7700   | Stage 2 data |
| stack             | up to 0x3FCE9700        | The ROM stack, shared by Boox's bootloader, stage 1 and stage 2 |

`SRAM_IRAM_END` = `bootloader_iram_loader_seg_start` = 0x403CB700, asserted in IDF's linker script.

## 4. Loader design

### 4.1 Boot-state record

The boot state works like ESP-IDF's otadata: two sectors, each with a sequence number and a
checksum. The newest valid record wins, and an interrupted write can only damage the sector being
written. Defined in [`common/boot_state/include/boot_state.h`](common/boot_state/include/boot_state.h):

```c
#define BS_MAGIC 0x52444C50u            /* "PLDR" */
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
} boot_state_t;              /* 96 bytes, one per 4 KB sector at 0xF0000 / 0xF1000 */
```

`tries` sits after the checksum because the loader changes it in place, clearing one bit per trial
boot. Flash bits can go from 1 to 0 without an erase, so counting boots costs no erase cycles and
can't corrupt the rest of the record. `crc32` is zlib's CRC-32 over the first 88 bytes, which is
the same as `esp_rom_crc32_le(0, …)` on the chip. `static_assert`s pin the layout, so
`tools/mkstate.py` and the C struct can't drift apart.

### 4.2 Choosing what to boot

```
rec = newest record with good magic + crc32 and max_tries in 1..32 (check both sectors)
if no record: boot A if A's header is valid, else B, else halt

if rec.state == TRIAL:
    used = number of cleared bits in rec.tries
    if used >= rec.max_tries:
        write new record: active = rec.fallback, state = VALID, seq + 1
        boot rec.fallback
    else:
        clear one more bit in rec.tries; if that write fails, fall back (below)
        fully verify rec.active (SHA-256 over the whole image, and against the record's hash)
        boot rec.active; if verification fails, fall back (below)

if rec.state == VALID:
    quick check of rec.active (header magic, chip id and revision, segment table)
    boot it; if the quick check fails, fall back (below)

fall back to slot S:
    fully verify S; write a VALID record for S (so later boots don't repeat the SHA); boot S
```

A full SHA-256 check runs only when a new image is first tried, or on a fallback. Normal boots and
wakes from deep sleep do the quick header check only. When stage 2 "halts", it spins until the RTC
watchdog resets the chip; ROM download mode always remains available over USB.

### 4.3 Loading and starting the image

Stage 2 doesn't port any loading code. It calls ESP-IDF's own
`bootloader_utility_load_boot_image()` with a `bootloader_state_t` whose only OTA entry is the
chosen copy. (With the other copy as a second entry, IDF would start it unchecked if the chosen one
failed to load; with one entry a failed load resets instead.) That IDF code:

- copies IRAM, DRAM and RTC segments to their load addresses, and skips RTC segments when waking
  from deep sleep, so CrossPoint's RTC data survives;
- refuses any segment that overlaps stage 2's loader code, data or stack (`verify_load_addresses`);
- disables the cache, unmaps everything, maps DROM and IROM from the chosen copy, adds IDF's extra
  DROM page (which apps use to find their partition), enables the cache and jumps to the entry
  point.

It never writes otadata here, and stage 2 never touches GPIOs, peripherals or RTC memory. On the
Picco, GPIO4 is held high through deep sleep and GPIO0 controls a peripheral power rail. The one
exception is the **dev** build, which re-attaches UART0 to GPIO43/44 for its log; see the notes
below.

### 4.4 Building the loader

The loader is a bare-metal program like the ESP-IDF bootloader: no FreeRTOS, no heap.

- **Stage 2** ([`loader/stage2`](loader/stage2)) is an ESP-IDF 5.5.5 *bootloader override*
  ([`loader_main.c`](loader/stage2/bootloader_components/main/loader_main.c)). IDF's own
  bootloader linker script places it in the bootloader window.
- **Stage 1** ([`loader/stage1/stage1.c`](loader/stage1/stage1.c)) is about 370 bytes of code in
  app IRAM at 0x40380000. It holds stage 2's image as flash rodata. It checks that every stage-2
  segment lies inside the bootloader window and below the current stack, copies them, and calls
  stage 2's entry.
- [`loader/stage1/mkimage.py`](loader/stage1/mkimage.py) packs stage 1 into an ESP32-S3 app image
  of at most 64 KB (see "Departures from the plan" for why esptool's `elf2image` can't).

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
with a new version number, for the Wi-Fi update test (`2.1.0-ab.2` was a local test build, never published). Phase 6a (2026-12-20) ran it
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

## 6. Repository layout

| Path | Purpose |
|------|---------|
| [`loader/`](loader) | Stage 1 and stage 2 sources, linker script, image packer, `build.sh` |
| [`common/boot_state/`](common/boot_state) | The boot-state record (`boot_state.h`), shared by the loader and the apps |
| [`test-apps/testapp/`](test-apps/testapp) | One ESP-IDF test app, built as `app_a`, `app_b`, `app_b_crash` (crashes before confirming), `app_b_v2`, `app_a_v3` and `app_b_big` (5.25 MB). Takes one-letter commands over serial; send them only after it prints `TESTAPP ready` |
| [`tools/`](tools) | Build, image, QEMU and test tooling (below) |
| [`docs/logs/`](docs/logs) | Serial logs of the test runs (phase0 = QEMU; phase1, phase2, phase4, phase5, phase6a = dev board; phase7 = Picco) |
| [`boox/`](boox) | Where to put Boox's bootloader, partition table and otadata cut from your own backup (binaries not included) |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Working log: device facts, findings, status, next steps |
| [`docs/Picco AB Loader Plan.pdf`](docs/Picco%20AB%20Loader%20Plan.pdf) | The original design plan (draft 0.1) |

### Tools

| Tool | What it does |
|------|--------------|
| `loader/build.sh dev\|picco` | Builds `out/loader.bin` (logs on UART0) or `out/loader-picco.bin` (silent) |
| `tools/build-testapps.sh` | Builds `out/app_a.bin`, `out/app_b.bin`, `out/app_b_crash.bin` |
| `tools/mkstate.py` | Builds the 8 KB boot-state area (`--active A\|B`, `--state valid\|trial`, `--tries-used`, `--empty`, …) |
| `tools/mkflash.sh` | Merges a 16 MB image: Boox boot area + loader + state + A + B (`--no-loader`, `--idf-bootloader`) |
| `tools/qemu-run.sh` | Runs a merged image in Espressif's QEMU, like `idf.py qemu` |
| `tools/phase0.py` | Scenario runner: QEMU by default; `TARGET=board` flashes the dev board and runs over serial |
| `tools/phase2.py` | Deep-sleep loop on the dev board: counts wakes, checks RTC data, reports wake timing |
| `tools/phase4.py` | Update scenarios on the dev board, plus the host side of the test app's upload protocol |
| `tools/phase5.py` | Power cuts at 13 points of an update, with checks after each cut (logs in `docs/logs/phase5/`, one line per cut in `summary.txt`) |
| `tools/usbpower.py` | Cuts or restores the Pi 4's USB port power in about 1 ms (the four ports switch together) |
| `tools/setup-usb-power.sh` | One-time setup for that: installs `uhubctl` and a udev rule for the `dialout` group (run with sudo) |
| `tools/serlog.py` | Resets the dev board and prints its serial output; can send keys |
| `tools/phase6a.py` | Phase 6a: flashes the dev loader + a CrossPoint image as copy A and records UART0 and the native USB port at once |
| `tools/picco-log.py` | Records the Picco's USB log (CrossPoint's console) with timestamps, reopening the port after each restart; `--no-reset` to leave the device running |
| `tools/picco-sd.sh` | Mounts / unmounts the Picco's SD card while CrossPoint is in USB file-transfer mode (`mount`, `umount`, `status`; asks for sudo) |

The test app prints one machine-readable `TESTAPP …` line per boot and takes one-letter commands
over serial: `i` info, `r` restart, `s` deep sleep 5 s, `L` 200-cycle sleep loop, `c` crash,
`v` verify both slots, `t` start a trial of the other slot, `x` erase the boot state, `u` receive an
image for the other slot, `z` test the write guard. Variants: `app_a`, `app_b`, `app_b_crash`,
`app_b_v2`, `app_a_v3`, and `app_b_big` (5.25 MB).

## 7. Tool setup

Use the same ESP-IDF version as CrossPoint's Arduino core (**v5.5.5**), so the linker addresses and
bootloader code match. On a Raspberry Pi (64-bit OS) or other Linux:

```sh
git clone -b v5.5.5 --recursive https://github.com/espressif/esp-idf.git ~/esp/esp-idf-v5.5.5
cd ~/esp/esp-idf-v5.5.5 && ./install.sh esp32s3
. ./export.sh && python tools/idf_tools.py install qemu-xtensa
python3 -m venv ~/.venvs/esptool && ~/.venvs/esptool/bin/pip install esptool   # esptool v5
```

Add yourself to the `dialout` group for USB serial access. On macOS, install the prerequisites with
Homebrew, ESP-IDF with Espressif's EIM installer, and QEMU through `idf_tools.py install qemu-xtensa`.

Put Boox's boot area in `boox/`, cut from a full backup of your own Picco (section 8.2):

```sh
python3 -c "d=open('picco-stock-1.bin','rb').read(); \
open('boox/bootloader.bin','wb').write(d[0:0x8000]); \
open('boox/partition-table.bin','wb').write(d[0x8000:0x9000]); \
open('boox/otadata.bin','wb').write(d[0x15000:0x17000])"
```

## 8. Installing

### 8.1 ESP32-S3 N16R8 development board

The dev board runs **Boox's real bootloader and partition table**, so the tests exercise the same
hand-over the Picco does. It must have 16 MB flash and should have 8 MB PSRAM.

```sh
esptool -p PORT flash-id                     # expect 16MB
esptool -p PORT read-flash 0 0x1000000 devboard-orig.bin   # keep a backup
esptool -p PORT erase-region 0x9000 0xD7000
esptool -p PORT write-flash 0x0 boox/bootloader.bin 0x8000 boox/partition-table.bin \
    0x15000 boox/otadata.bin
loader/build.sh dev && tools/build-testapps.sh
python3 tools/mkstate.py --active A --img-a out/app_a.bin --img-b out/app_b.bin -o out/state.bin
esptool -p PORT write-flash 0xE0000 out/loader.bin 0xF0000 out/state.bin \
    0x100000 out/app_a.bin 0x820000 out/app_b.bin
```

Or let the scenario runner do the last part: `TARGET=board tools/phase0.py`.

### 8.2 BOOX Picco (only after the dev-board phases pass)

1. Charge it and connect it over USB. esptool's USB reset puts the Picco into ROM download mode;
   no button combination is needed.
2. Back up the whole flash twice, without letting the Picco boot in between, and compare:
   ```sh
   esptool read-flash 0 0x1000000 picco-stock-1.bin
   esptool --before no-reset read-flash 0 0x1000000 picco-stock-2.bin
   sha256sum picco-stock-*.bin               # the two hashes must match
   espefuse summary                          # read-only: Secure Boot and flash encryption must be off
   ```
   **Keep the backups private:** NVS can contain saved Wi-Fi details. `summary` only reads eFuses.
   Never run any `espefuse burn-*` command.
3. Record the Boox bootloader's details (`esptool image-info` on 0x0–0x8000 of the backup).
4. Get the latest Picco release of the fork, currently
   [`2.1.0-ab.3`](https://github.com/dbenjaminb/crosspoint-reader-picco-ota/releases/tag/2.1.0-ab.3)
   (asset `crosspoint-2.1.0-ab.3-picco.bin`). Use this fork's build: an upstream CrossPoint build
   has no confirm step and no A/B marker, so the loader would keep rolling it back.
   ```sh
   V=2.1.0-ab.3
   gh release download $V -R dbenjaminb/crosspoint-reader-picco-ota -p "crosspoint-$V-picco.bin"
   # or download it from the release page in a browser
   strings crosspoint-$V-picco.bin | grep -c 'CROSSPOINT-AB-V1:picco;'   # must print 1
   esptool --chip esp32s3 image-info crosspoint-$V-picco.bin             # checksum and hash: valid
   ```
5. Build the Picco loader and a boot state that names this image as copy A, then write all three
   and read them back. Nothing below 0xE0000 (Boox's bootloader, partition table, NVS, the
   `safeboot` recovery app) is touched.
   ```sh
   . ~/esp/esp-idf-v5.5.5/export.sh && loader/build.sh picco     # out/loader-picco.bin (silent build)
   python3 tools/mkstate.py --active A --img-a crosspoint-$V-picco.bin -o out/state.bin
   PORT=/dev/ttyACM0     # the Picco's USB (303a:1001); macOS: /dev/cu.usbmodem*
   esptool --chip esp32s3 -p $PORT --after no-reset write-flash --flash-mode keep --flash-freq keep \
       --flash-size keep 0xE0000 out/loader-picco.bin 0xF0000 out/state.bin 0x100000 crosspoint-$V-picco.bin
   esptool --chip esp32s3 -p $PORT verify-flash \
       0xE0000 out/loader-picco.bin 0xF0000 out/state.bin 0x100000 crosspoint-$V-picco.bin
   ```
   The write takes about 30 s. `verify-flash` resets the Picco when it is done.
6. Check it: CrossPoint starts as before (books, settings and Wi-Fi on the SD card and in NVS are
   kept), and **Settings → About** shows *Firmware Copy* A. The Picco loader prints nothing; its
   only visible sign is that About shows a copy.

**Updating after that** needs no computer:
- **SD card:** copy a newer `crosspoint-…-picco.bin` from the fork's releases to the card (CrossPoint's
  USB file transfer works), then *Settings → SD Card Firmware Update* and pick it. It goes into the other copy,
  restarts on trial and confirms itself at the first screen; About then shows the other copy.
- **Wi-Fi:** *Settings → Check for Updates* offers the fork's latest release when it is newer than the running
  version, downloads it to the SD card (about 6 MB free needed) and installs it the same way.
- If a new copy doesn't reach the Home screen or a book within three starts, the loader returns to the
  previous copy by itself.

### 8.3 Removing it

Flash a normal CrossPoint Picco build at 0xE0000 with CrossPoint's web flasher, or with
`esptool write-flash 0xE0000 crosspoint-X-picco.bin`. That overwrites the loader; leftover data
later in the slot is harmless. For a full restore, write the backup back with
`esptool write-flash 0 picco-stock-1.bin`. The chip's ROM download mode can't be overwritten, so
USB recovery is always available.

## 9. Test plan and status

Each phase must pass before the next one starts. Serial logs of every run go in `docs/logs/`.

| Phase | Where | What to do | Passes when | Status |
|-------|-------|-----------|-------------|--------|
| 0. Emulator | QEMU | `tools/phase0.py` | A boots; switching the record boots B; a corrupted B falls back to A; trials, rollback and no-record cases behave | **Pass** (12/12) |
| 1. Handoff | N16R8 | `TARGET=board tools/phase0.py` | Same on real hardware behind Boox's bootloader; 50 reboots in a row | **Pass** (12/12) |
| 2. Deep sleep | N16R8 | `tools/phase2.py`: app_a sleeps 5 s on a timer, 200 cycles; measure loader time | No failed wakes; RTC data survives; loader adds well under 100 ms on quick-check boots | **Pass** (200/200, `app_main` at 172 ms every wake; faster than without the loader, see below) |
| 3. Rollback | N16R8 | Trial of a B that crashes before confirming | After 3 tries the loader writes a VALID record for A and boots it | **Pass** (`trial_b_crash_rollback`) |
| 4. Updates | N16R8 | `tools/phase4.py`: app_a receives B over serial, verifies, starts a trial; B confirms | B becomes VALID; a second update returns to A | **Pass** (9/9, incl. a 5.25 MB image and 20 updates in a row) |
| 5. Power cuts | N16R8 | `tools/phase5.py`: the Pi cuts the board's USB power (`tools/usbpower.py`) during erase, write, verify, record write and trial boot; ≥ 20 cuts per point | Always boots a working copy; never needs USB recovery | **Pass** 190/190 (`tools/phase5.py`): 20 cuts each during erase, write, verify, the TRIAL record write, the trial boot and the confirm; 10 late in the write; 5 each with a record left erased or half written; 40 more aimed inside the 17 ms record writes. Every cut: board came back by itself on the old copy or the confirmed new one, and the next update worked |
| 6. Real image | N16R8 | `crosspoint-2.1.0-ab.1-picco.bin` in copy A | CrossPoint's start-up log appears | Phase 6a **Pass** (2026-12-20, no SD): hand-over, start-up, 10-min auto-sleep. Wake from CrossPoint's sleep not seen on the dev board (BOOT = GPIO0 did not wake it): checked in phase 7. Full phase 6 (SD) skipped |
| 7. Picco | Picco | Install as in 8.2; read, sleep and wake 50 times; SD update, Wi-Fi update, then a deliberately broken build | Everything works as before; the broken build rolls back on its own | **In progress** (2026-12-20): installed with 2.1.0-ab.1 in copy A; reading, sleep/wake on battery, SD update to copy B (written and verified in 25 s, trial, confirmed at 4 s) pass; Wi-Fi update to the published 2.1.0-ab.3 (copy A) passes. To do: 50 sleep/wake cycles, broken build, wake time. Details below |

Phase 4 scenarios: `guard` (every write outside the other slot is refused), `round_trip` (A→B→A with
new versions), `bad_sha`, `bad_image`, `truncated` and `oversize` (refused, nothing changes),
`chunk_retry` (corrupted chunks are re-sent), `big` (a 5.25 MB image, CrossPoint-sized) and `repeat_20`.
The updater in the test app (`u` command, `guarded_erase`/`guarded_write`) is the reference for
CrossPoint's: it erases only the blocks the image needs, writes in 4 KB chunks, reads the slot back
and checks the SHA-256 and the image's own hash before it writes the TRIAL record.

For the 5.25 MB image: transfer 121 s at 921600 baud; erase 1.7 s (mostly blank) to 12.3 s (full);
read-back SHA-256 1.6 s; image check 0.5 s; and the loader's full SHA-256 on the trial boot about
0.4 s. Normal boots and deep-sleep wakes skip that check.

Measured on the dev board (dev build, with logging): stage 2 starts the chosen copy 78 ms after
reset, and the test app's `app_main` runs at 282 ms (196 ms without the loader). A full SHA-256 takes about 45 ms for the 236 KB test app and about 0.4 s for a 5.25 MB image; it
runs only on trial boots and fallbacks. With the silent Picco build, deep-sleep wakes reach
`app_main` at 172–173 ms.

**The loader makes wakes faster.** Boox's bootloader fully verifies whatever image is at 0xE0000 on
every boot and every wake from deep sleep. With the loader, that image is the 61 KB loader, and the
loader then does only a quick header check of the copy it starts. Time from deep-sleep wake to
`app_main`, same test apps on the same dev board:

| App size | Without loader | With Picco loader |
|---|---|---|
| 254 KB | 202 ms | 173 ms |
| 5.25 MB (CrossPoint-sized) | 975 ms | 173 ms |

So CrossPoint, at 5.36 MB, probably spends about 0.8 s of every wake in that verification today.
This still needs confirming on a Picco (phase 7).

### Phase 7 on the Picco (2026-12-20, in progress)

On one BOOX Picco, with the fork's builds. Logs in [`docs/logs/phase7/`](docs/logs/phase7), recorded
from the Picco's USB with `tools/picco-log.py`; the Wi-Fi network name and book details are removed.

**Before installing.** A full read of the flash matched the 19 December backup except one 4 KB NVS
sector (normal use). eFuses: flash encryption and Secure Boot off, ROM download mode enabled. A
fresh full image (`out/picco-pre7.bin`, private, not in git) is the restore point.

**Install** (section 8.2 steps 4 to 6): the silent loader at 0xE0000, a VALID boot state for copy A at
0xF0000, and `crosspoint-2.1.0-ab.1-picco.bin` at 0x100000; written in about 30 s, then
`verify-flash` matched all three. After the tests, the partition table and Boox's bootloader were
read again: byte-identical to the backup.

| Check | Result |
|---|---|
| First boot | CrossPoint starts behind the loader with all hardware (touch, charger, IMU, RTC, SD, frontlight, panel); books and settings kept. About shows *Firmware Copy* A |
| Reading | Books open and pages turn as before |
| Sleep and wake | Pass on battery, several cycles: each wake is a fresh boot through the loader (CrossPoint uptime 0.56 s when the USB log reconnected) |
| SD update, A to B | Pass. A local `2.1.0-ab.2` build from the card: written to copy B and verified in 25 s, TRIAL record (seq 2), restart, the loader checked B in full and booted it, CrossPoint up 0.8 s after the reset, `copy B confirmed (seq=3)` at 4.1 s. About: copy B, 2.1.0-ab.2 |
| Wi-Fi update, B to A | Pass. *Check for Updates* offered the published `2.1.0-ab.3`; downloaded to the SD card (5,367,984 bytes), written to copy A and verified in 29 s, TRIAL (seq 4), restart, `copy A confirmed (seq=5)` at 3.1 s. About: copy A, 2.1.0-ab.3 |
| Broken build rolls back | To do: needs a test-only build that never confirms |
| 50 sleep/wake cycles | To do (a few done) |
| Wake time with and without the loader | To do: the Picco loader prints nothing, so this needs a way to time from the button press |

Things learned on the Picco:

- **On USB power CrossPoint only light-sleeps** (`holdWhileUsbPowered`), to show charging. Waking
  from light sleep is not a restart, so it never reaches the loader: test sleep and wake on battery.
- **USB stays `303a:1001`** (USB-Serial/JTAG) while CrossPoint runs, the same as in ROM download
  mode; earlier notes expected `303a:4001`.
- On the dev board (phase 6a, no SD card) CrossPoint never arms its power button, because it stops at
  "SD card error" before that point in `setup()`; it went to sleep only by the 10-minute timer and
  did not wake from GPIO0. On the Picco, sleep and wake work normally.
- `2.1.0-ab.2` was a local test build only. The Wi-Fi test needed a published release newer than the
  running copy, so the fork's next release is `2.1.0-ab.3`.

## Departures from the plan, and things learned

These came up while building and testing, and will go into draft 0.2:

1. **Stage 1 can't be "RAM segments only."** Boox's bootloader always maps a DROM and an IROM range;
   with none, a HAL assert compiled into it fails. It also reads an `esp_app_desc_t` from the start
   of segment 0 (eFuse block-revision check). The loader image therefore has a DROM segment
   (app descriptor + stage 2), an IRAM segment (stage 1) and a 16-byte IROM placeholder.
2. **`esptool elf2image` can't build a ≤ 64 KB image with both DROM and IROM:** it always puts the
   next flash segment in a later 64 KB page (127 KB result). `mkimage.py` keeps both in page 0.
   `esptool image-info` validates the result's checksum and hash.
3. **`CONFIG_BOOTLOADER_SKIP_VALIDATE_*` must not be used.** They select
   `BOOTLOADER_RESERVE_RTC_MEM`, and IDF's loader then writes into RTC fast memory on every boot.
   Stage 2 instead link-wraps `bootloader_load_image()` to IDF's no-verify load.
4. **`esp_image_verify()` followed by a no-verify load in the same boot corrupts the app.** The
   verify sets a static `ram_obfs_value`, and the later load "de-obfuscates" (XORs) RAM segments it
   copied in plain form. Stage 2 runs its own SHA-256 (`bootloader_sha256_flash_contents()`).
5. **IDF's no-verify load doesn't check the header magic or chip id,** so a copy with a broken header
   would boot. Stage 2's quick check validates the header itself.
6. **The "extra DROM page" (plan §4.3)** is already done by IDF's `set_cache_and_start_app()`.
7. **Boox's bootloader has logging compiled out** (there is no boot log on any port). It is built
   without a UART console, so before starting the app it **detaches UART0 from GPIO43/44**. An app
   with a UART console then runs but is silent and deaf on UART0. The test app and the dev loader
   re-attach the pins; the Picco loader doesn't touch them.
8. Boox's bootloader is ESP-IDF **5.5.4** and switches the flash to **QIO** at runtime (its header
   says DIO). CrossPoint 2.1.0 is built on ESP-IDF **v5.5.5**.
9. In QEMU, direct ROM SPI reads (`bootloader_flash_read(..., false)`) return data shifted by two
   bytes; stage 2 reads through `bootloader_mmap()` instead.
10. **Phase 5 needs no extra hardware on a Raspberry Pi 4:** its four USB ports share one power
    switch, which `tools/usbpower.py` flips in about 1 ms. A boot-state record write (sector erase
    plus 96 bytes) takes only ~17 ms, so cuts aimed at it need a 0–20 ms window. Junk bytes from the
    dev board's USB-UART powering up can read as test-app commands, so the test app ignores input
    for 1.5 s after a power-on.

## 10. Risks and open questions

| Item | Why it matters | How to settle it |
|------|----------------|------------------|
| Boox bootloader behaviour | Image checks, rollback setting and watchdog | Version known (5.5.4); no boot log exists, so test behaviour on the dev board |
| Bootloader watchdog | The RTC watchdog keeps running into the app | Stage 2 re-arms it in `bootloader_init()`; full checks must stay well under its timeout |
| Protected-write check | The prebuilt core aborts on writes inside the running partition | **Implemented in the fork** (change 2): link-time wrap of `esp_partition_main_flash_region_safe`, allowing only the inactive copy and the boot state under the loader. Not yet tested on hardware |
| Update source | Upstream builds can't confirm a trial, so they roll back | **Decided:** Picco builds update from the fork's releases (fork change 7, **implemented**, not yet tested on hardware) and refuse images without the A/B marker (change 6, **implemented**, not yet tested on hardware) |
| Version scheme | CrossPoint's version check can't order pre-release suffixes (`2.1.0-ab.1` = `2.1.0-ab.2`) | **Decided:** extend the check to order pre-release suffixes (fork change 9, **implemented**) |
| RAM window | Stage 2 must never overlap CrossPoint's segments | Linked from IDF 5.5.5's bootloader script; IDF checks overlaps at runtime |
| Image growth | A copy is limited to 7.125 MiB | `mkflash.sh` fails above 7 MiB; CrossPoint's build should too |
| Assumptions in CrossPoint | Code may expect its image at partition offset 0 | **Audited** in the fork's reference page ("Code this touches"): `runningPartitionChipId()` reads the loader's header (same chip id, fine); no `getSketchSize()` / `getSketchMD5()` |
| Flash wear | Each update writes two records plus a few bit-clears | Negligible |

## 11. Path to upstream

Develop the loader in its own repository and keep it opt-in, so CrossPoint's default stays Boox's
untouched layout. Once phases 0 to 7 pass, share the design and test logs in
[discussion #4309](https://github.com/crosspoint-reader/crosspoint-reader/discussions/4309) and propose:
a clearly marked "A/B updates" option in the web flasher, updater support that turns on only when
the boot state is present, and a documented way back to the standard layout.

## References

- ESP-IDF `components/bootloader_support/src/bootloader_utility.c` (image loading and MMU mapping)
- ESP-IDF `components/bootloader_support/src/esp_image_format.c` (image checks, `ram_obfs_value`)
- ESP-IDF `components/bootloader/subproject/main/ld/esp32s3/bootloader.ld` (bootloader RAM window)
- ESP-IDF `components/esp_partition/partition_target.c` (protected flash regions)
- ESP-IDF `examples/custom_bootloader/bootloader_override`
- CrossPoint 2.1.0: `partitions_picco.csv`, `scripts/app_only_upload.py`, `src/network/OtaUpdater.cpp`,
  `src/activities/settings/SettingsActivity.cpp`
- ESP-IDF QEMU guide: docs.espressif.com, API Guides › Tools › QEMU
