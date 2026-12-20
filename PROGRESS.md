# Picco A/B Loader — progress

Last updated: 2026-12-19

Plan: `Picco AB Loader Plan.pdf` (draft 0.1); the current plan is `docs/plan-draft-0.2.md`, which keeps 0.1's section numbers. Section numbers below (§) refer to either.

## Picking this up

Read this file, then `docs/plan-draft-0.2.md` (the current plan) and `README.md`.

**What exists only on this Pi (not in git):**
- `backup/` — the two Picco dumps and the dev board's original flash. **Irreplaceable** (the Picco's stock firmware and NVS); private (NVS may hold Wi-Fi credentials). Not yet copied anywhere else.
- `boox/*.bin` — cut from the Picco dump (README §7 shows the one-liner); Boox's firmware, so never committed. Hashes in `boox/README.md`.
- `out/` — all build output; rebuild with the commands below.
- ESP-IDF v5.5.5 in `~/esp/esp-idf-v5.5.5`, esptool v5 in `~/.venvs/esptool`, `gh` login for pushing.

**Rebuild and re-test from a fresh clone** (about 15 min of builds on the Pi):
```sh
. ~/esp/esp-idf-v5.5.5/export.sh
loader/build.sh dev && loader/build.sh picco        # out/loader.bin, out/loader-picco.bin
tools/build-testapps.sh                             # 6 variants; also generates out/blob/bigblob.bin
python3 tools/phase0.py                             # QEMU, 9 scenarios, no hardware needed
PY=$(ls ~/.espressif/python_env/*/bin/python)       # has pyserial
TARGET=board $PY tools/phase0.py                    # dev board: phase 1 (11 scenarios)
$PY tools/phase2.py LABEL [--stop-after N]          # dev board: deep-sleep loop (needs a configuration flashed first)
$PY tools/phase4.py [scenario ...]                  # dev board: update scenarios (9)
$PY tools/phase5.py [-n N] [point ...]              # dev board: power cuts (13 points, 190 cuts, ~45 min)
```
The board tools refuse to flash unless `/dev/ttyACM0` is the dev board's CH343 (`1a86`). The Picco shows up under the same name. `tools/phase5.py` finds the board by its CH343 serial number instead, because its tty can change after a power cut.

**Phase 5 hardware:** none beyond the Pi. The dev board must be the only thing on the Pi 4's USB ports (all four lose power together) and powered only through that one cable (its other USB port empty). Your user needs write access to `/dev/bus/usb` (`tools/setup-usb-power.sh`, already done on this Pi).

**CrossPoint fork (for plan §5):** https://github.com/dbenjaminb/crosspoint-reader-picco-ota, cloned next to this repo at `../crosspoint-reader-picco-ota` (branch `develop`, at 7afd5445 when cloned 2026-12-19). It has submodules (`freeink-sdk`, with `epdiy` and `lucide` inside): clone with `--recursive` or run `git submodule update --init --recursive`. Same repo-local git identity as this repo. GitHub ruleset "develop: require pull request" (id 29991672) on the fork's default branch: changes reach `develop` only through a PR (0 approvals), **no bypass, not even for the owner**; so GitHub's "Sync fork" button can't update `develop` either: sync upstream through a PR. Read its `CLAUDE.md` / `AGENTS.md` before changing it.

**Git:** https://github.com/dbenjaminb/PiccoLoader (public), branch `main`. Push with plain `git push`: the remote is HTTPS and git uses `gh`'s login (`gh auth setup-git`). This Pi's SSH key is **not** accepted by GitHub. The repo's own git identity is `dbenjaminb` with the GitHub noreply address; the account rejects pushes that expose a private email.

**Session gotchas:**
- Long board runs (phase 2's 200 cycles about 19 min, phase 4 about 8 min, phase 5 about 40 min for the 150 main cuts plus 7 min for the 40 `_tight` ones) are best run in the background; logs fill in as they go. Phase 5 prints one line per cut to `docs/logs/phase5/summary.txt` (appended across runs, each run headed `# run <time>`).
- Only one tool may use the board at a time; phase 0 (QEMU) can run alongside a board tool.
- After an upload the test app returns to 115200 baud 100 ms after its last line: the host must not send anything for about 300 ms (`tools/phase4.py` handles it).
- After a power-on the test app drops UART input for its first 1.5 s (junk from the dev board's USB-UART powering up once read as `s`, deep sleep). Hosts must wait for `TESTAPP ready` before sending (phase 0/4/5 do). QEMU starts count as power-ons.
- Phase 5 power: `tools/usbpower.py off|on|cycle` switches all four Pi 4 USB ports (ganged) in ~1.5 ms; nothing else may be plugged into them. Linux only notices the board left once power returns; it comes back with a new USB device number ~0.5 s later. `uhubctl` works too but takes 200-450 ms (use `-S` until `tools/setup-usb-power.sh` is re-run with its fixed rule).
- Don't run two tools that write the same `out/` file at once: phase 0 uses `out/state.bin`, phase 4 `out/state4.bin`, phase 5 `out/state5.bin`.

## Status at a glance

| Step | State |
|---|---|
| Read plan and review it | Done (notes below) |
| Plan draft 0.2 | Done: `docs/plan-draft-0.2.md` (review notes 1–7, findings and phase 0–5 results folded in) |
| §8.2 step 1: Picco in download mode | Done (esptool's USB reset works, no button combination needed) |
| §8.2 step 2: double full-flash backup + eFuse check | Done, hashes match |
| §8.2 step 3: record Boox bootloader details | Done (IDF 5.5.4) |
| §7 tool setup (ESP-IDF, QEMU) | Done: ESP-IDF v5.5.5 + qemu-xtensa |
| §3 check: stage-2 RAM window in IDF 5.5.5 | Done (see below) |
| Dev board: Boox boot area flashed (review point 1) | Done |
| §6 repo layout + git | Done: https://github.com/dbenjaminb/PiccoLoader (public), branch `main`, pushed over HTTPS with `gh` auth (this Pi's SSH key is not accepted by GitHub) |
| test-apps | Done: app_a, app_b, app_b_crash, app_b_v2, app_a_v3, app_b_big (5.25 MB), built with IDF 5.5.5 |
| tools: mkstate.py, mkflash.sh, qemu-run.sh, serlog.py, build-testapps.sh, phase0.py, phase2.py, phase4.py, phase5.py, usbpower.py, setup-usb-power.sh | Done |
| Sanity: Boox bootloader starts app_a at 0xE0000 (no loader) | **Pass** on dev board and in QEMU; deep-sleep wake + RTC data OK on dev board |
| loader/ (stage 1 + 2) | **Done**: `loader/build.sh dev` or `picco` → `out/loader.bin` / `out/loader-picco.bin` (61,504 bytes) |
| §9 phase 0 (QEMU) | **Pass**: 9/9 scenarios (`tools/phase0.py`) |
| §9 phase 1 (dev board) | **Pass**: 11/11 scenarios incl. 50 reboots and one deep-sleep wake (`TARGET=board tools/phase0.py`) |
| §9 phase 2 (deep sleep) | **Pass**: 200/200 wakes with loader-picco, RTC counter 2..201, no other resets, app_main at 172 ms every wake. Baseline: the loader makes wakes *faster* (173 vs 202 ms for 254 KB; 173 vs 975 ms for 5.25 MB) |
| §9 phase 3 (rollback) | **Pass**: covered by phase 0/1 `trial_b_crash_rollback` (3 tries, then VALID record for A) |
| §9 phase 4 (updates) | **Pass**: 9/9 (`tools/phase4.py`): guard, round_trip, bad_sha, bad_image, truncated, oversize, chunk_retry, big (5.25 MB), repeat_20 |
| §9 phase 5 (power cuts) | **Pass**: 190/190 cuts at 13 points (`tools/phase5.py`, logs docs/logs/phase5/, `summary.txt`). Power cut by the Pi itself (`tools/usbpower.py`) |
| §9 phase 6 (real CrossPoint image) | Not started (on hold, user 2026-12-19) |
| §9 phase 7 (Picco) | Not started |
| Plan §5: CrossPoint changes | **Design agreed, implementation started.** Fork docs merged into `develop` (PRs #1, #2: plan, reference page `docs/picco-ab-updates.md`, baseline build); decisions on branch `docs/picco-ab-decisions` (pushed, 87a0a959, PR not opened yet). Baseline build passes (5,407,024 B = 72.4% of a copy). **Change 1 (boot-state module) done**: four handoff reviews + follow-up, fixes (exact-base loader detection), design accepted by the user; one commit 1ac603de on `feat/picco-ab-updates`, pushed (replaced the WIP ac0e70e2). Next: change 2 |

## Next steps

Status 2026-12-19 16:30. Phase 6 is on hold (user).

### Current state (2026-12-19 ~17:15)

- Fork `feat/picco-ab-updates`: change 1 0644a689, change 2 cbb1ee07, **change 3 590ccacc** (committed with the user's design acceptance; pushed). PR #4 (base `develop`) still titled "(WIP)".
- Change 3 handoff complete: four reviews + follow-up, host tests 13/13, picco build (5,410,080 B) and ws397 build pass, design accepted (trade-offs: no second update while on trial; read-back trusts the image's own hash; Picco copy of the write loop; progress at 100% during read-back; boot state read once before the write). Hardware tests per the plan doc's SD update / read-back rows, once change 5 shows the actions. Safety copy of the diff in `out/handoff-change3/` can be deleted.
- `pio run -e default` (ESP32-C3) fails on this Pi for a tool reason (the custom_sdkconfig core rebuild swaps tool-scons 4.8.1 for 4.11.1 mid-build; `SCons.Tool.FortranCommon` missing); use `ws397` for non-Picco compile checks.
- **Change 4 (confirm): done**, commit f035318d on `feat/picco-ab-updates` (user accepted the design: confirm after the first real screen via loop() + ActivityManager::isScreenPainted(); sleep retries only a failed confirm; limits: SD error at start-up, short power-button wake). Pushed. Hardware checks: the plan doc's "Trial and confirm" and "Confirm after a crash" rows, once change 5 shows the actions.
- **Change 5 (show the update actions): written, built, NOT reviewed, NOT committed.** Uncommitted in the fork's working tree on top of f035318d (4 files: src/activities/settings/SettingsActivity.cpp, USER_GUIDE.md, docs/picco-ab-updates.md, README.md). `git diff f035318d` sha256 16e74bea; safety copy `out/handoff-change3/change5.diff` (restore with `git apply`). SettingsActivity shows *SD firmware update* on the Picco when `picco_loader::isPresent()`; *Check for updates* stays hidden until change 7. Picco build SUCCESS, 0 warnings, 5,410,464 B (picco-build-10.log). **The four handoff reviews were started but all four stopped on the usage limit (2026-12-19 ~17:55) before reporting.** To resume: re-run the four reviews with the brief `out/handoff-change3/packet5.md` (copy it back to the scratchpad or point the agents at it; check the diff hash first), then the usual: fixes, user's design acceptance, commit (no co-author line), push only on instruction.

**Carried notes for later changes**
- Change 4: add `picco_loader::confirm()` next to `startTrial()`; confirm at first screen (not after panic) and before deep sleep. If anything could write the boot state during an update, re-read it in `startTrial()` (writeRecord's seq check only sees the sector it writes).
- Change 5: update `USER_GUIDE.md:376` ("Neither option is available on the BOOX Picco"); optionally reword `STR_FIRMWARE_TOO_LARGE` ("…for partition").
- Loader repo, later: the TRIAL rollback branch should `full_check()` the fallback before writing VALID (re-run phases 0-5).
- Fork docs tidy-up (own `docs:` commit after change 3): see the 2026-12-19 doc-audit log entry.
- Skipped for now (user): build-time image size check.

1. **Fork change 1: done**, commit 0644a689 (rebased from 1ac603de) pushed to `feat/picco-ab-updates` (force push replaced the WIP ac0e70e2, user-approved). Hardware tests for change 1 (plain install = no loader, descriptor 0xE0020; A 0x100020; B 0x820020; two writes from one read; writeRecord < ~100 ms) run once change 3/4 calls the module. Commits need the user's approval; pushes need an explicit instruction. No co-author line in fork commits. Never open PRs (the user does; base must be the fork's `develop`, not upstream).
   - Carried to later changes: change 2's wrapper takes the running copy from `runningSlot()`/`slotOfAppDesc()` and the `kSlotAddr`/`kStateSector` constants (never `slotOf()` ranges); change 2 lands before 3/4 (writes abort until then); no record write during USB MSC or a display refresh.
2. **Fork change 2: done**, commit cbb1ee07 (rebased from 84c88616), pushed to `feat/picco-ab-updates`. Hardware checks in the plan doc's "Write permission (wrap)" row, once change 3 can trigger writes.
3. **Fork changes 3–9** (plan in the fork's `docs/picco-ab-updates.md`, "Implementation plan"), one commit each, same handoff: 2 write-permission wrap; 3 SD path (inactive copy, read-back SHA-256, TRIAL record); 4 confirm at first screen (not after panic) + before deep sleep; 5 show update actions when the loader is present; 6 A/B marker, refuse images without it; 7 Wi-Fi via SD file from the fork's releases; 8 About shows A/B; 9 version comparison orders pre-release suffixes.
4. Fork releases (step 3): check `release.yml` runs on the fork; first release e.g. `2.1.0-ab.1`.
5. Phase 6 (when resumed): the fork's build behind the loader on the dev board (start-up, SD update trial/confirm/sleep, broken build rolls back). Needs the board's USB-OTG port cabled to the Pi (native-USB console). **Also needs an SD card module wired to the Picco build's SD pins** (user has none as of 2026-12-19): without a card CrossPoint stops at "SD card error" in setup(), never confirms (accepted limit) and rolls back after three boots, so the SD update / trial / confirm tests cannot run. With both USB cables in, `usbpower.py` cannot cut power (unplug native USB for power-cut tests); check `udevadm info` (CH343 `1a86:55d3`, CrossPoint native USB `303a:4001`). Stock 2.1.0 can also be cut from the dump: `backup/picco-stock-1.bin[0xE0000 : 0xE0000+5358560]`.
6. Phase 7: install on the Picco (plan 0.2 §8.2), only after phase 6 and the fork changes pass. Confirm the faster-wake finding there.
7. Optional: re-run `sudo tools/setup-usb-power.sh` in a real terminal so `uhubctl` works without `-S`.

## Dev board (N16R8)

- Port: CH343 USB-UART `1a86:55d3` (serial 5D62316264), shows as `/dev/ttyACM0` (same name the Picco gets: **check `udevadm info` before every write**). Auto-reset via DTR/RTS works; use the default `--before`.
- ESP32-S3 (QFN56) rev v0.2, 8 MB PSRAM, 40 MHz crystal, MAC ec:d6:1b:d1:93:cc.
- Flash 16 MB, Boya (mfr 0x68, device 0x4018), quad, 3.3 V. Secure Boot / flash encryption off, download mode on.
- Original flash: `backup/devboard/devboard-orig.bin` (sha256 d73b6dd5…fb15), stock IDF layout with factory app at 0x10000.
- Now: Boox bootloader + partition table + otadata (from `boox/`), 0x9000–0xE0000 erased, **dev loader at 0xE0000, VALID-A state, app_a at 0x100000** and a test app in B (left by phase 1's `deep_sleep` scenario, 2026-12-19). `tools/phase0.py` / `phase4.py` / `phase5.py` reflash what they need.
- Powered only from the Pi 4's USB (CH343 port); `tools/usbpower.py` can cut that power.
- Boox bootloader on it: ROM loads the same 3 segments as the Picco, then with no app at 0xE0000 it soft-resets in a loop (rst:0x3, Saved PC 0x403ccba9).

## Boox bootloader behaviour

- **Logging compiled out**: no ESP_LOG strings in the binary, so there is no boot log on any port. Behaviour must be inferred from code / experiments.
- Contains `verify_load_addresses` + `bootloader_util_regions_overlap` (the overlap check §3 relies on) and SHA verification.

## Stage-2 RAM window (IDF v5.5.5 `bootloader.ld`, `memory.ld.in`)

- `iram_seg` 0x403C8700–0x403CB700 (0x3000): **below** SRAM_IRAM_END, so apps may use it for statics. Stage 2 must not.
- `iram_loader_seg` 0x403CB700–0x403D2700 (0x7000, 28 KB): stage 2 code goes here.
- `dram_seg` 0x3FCE2700–0x3FCE7700 (0x5000), then bootloader stack overhead up to 0x3FCE9700 (last usable).
- `SRAM_IRAM_END` = 0x403CB700, asserted in the linker script; matches the Boox bootloader's segments.

## Loader (how it works, how to build)

- `loader/build.sh dev|picco`. dev: stage 2 logs on UART0 (re-attaches GPIO43/44). picco: `CONSOLE_NONE` + `LOG_LEVEL_NONE`, no pin changes of its own.
- **Stage 2** (`loader/stage2`): an IDF 5.5.5 bootloader override (`bootloader_components/main/loader_main.c`), linked by IDF's own bootloader.ld into the bootloader window. Reads the boot state (via `bootloader_mmap`, fresh each read), picks a copy per plan §4.2 + review notes 3/4, then calls IDF's `bootloader_utility_load_boot_image()` with a fake `bootloader_state_t` (ota[0] = chosen copy, ota[1] = other). That never writes otadata (no `get_selected_boot_partition()` call).
  - Quick check: header (magic, chip id/rev, segment count, hash appended) + `esp_image_get_metadata()`.
  - Full check: quick check + `bootloader_sha256_flash_contents()` vs the appended hash and the record's hash.
  - `-Wl,--wrap=bootloader_load_image` → `bootloader_load_image_no_verify()`; the wrapper is IRAM_ATTR so it sits in iram_loader_seg.
  - RTC watchdog stays on (re-armed by `bootloader_init()`); "halt" = spin until it resets.
- **Stage 1** (`loader/stage1/stage1.c`): runs in app IRAM at 0x40380000, checks every stage-2 segment lies in the bootloader window (and below SP − 1 KB), copies them, calls stage 2's entry. Image packed by `loader/stage1/mkimage.py` (own packer).

## Findings that change the plan (folded into draft 0.2)

- **The loader makes every boot and wake faster, not slower.** Boox's bootloader fully verifies (SHA-256 + checksum) the image at 0xE0000 on every boot, deep-sleep wakes included. With the loader that image is the 61 KB loader; stage 2 then does only the quick header check. Deep-sleep wake to app_main, same test apps, same board: 254 KB app 202 ms without loader vs 173 ms with; 5.25 MB app 975 ms vs 173 ms. So today's CrossPoint (5.36 MB) likely spends ~0.8 s per wake in Boox's verification, and the loader would remove it. To confirm on the Picco itself in phase 7. Logs: docs/logs/phase2/nolo-*.log, picco-loader-*.log.

1. **Stage 1 can't be "RAM segments only"** (§2). Boox's bootloader always maps a DROM and an IROM range; with none, `mmu_hal_map_region(vaddr 0, len 0)` fails a HAL assert (asserts are compiled into Boox's bootloader). It also reads an `esp_app_desc_t` at the start of segment 0 for the eFuse block-revision check. So the loader image has: DROM (app desc + stage 2 blob), IRAM (stage 1), IROM (16-byte placeholder).
2. **esptool elf2image can't make a ≤64 KB image with DROM + IROM**: it always puts the next flash segment in a later 64 KB page (→ 127 KB). `mkimage.py` puts both in page 0 (IROM vaddr 0x4200F000 at file offset 0xF000, padding segment between). `esptool image-info` validates checksum + SHA.
3. **Never use `CONFIG_BOOTLOADER_SKIP_VALIDATE_*`** in stage 2: they select `BOOTLOADER_RESERVE_RTC_MEM`, and IDF's loader then writes a retained block into RTC fast memory every boot.
4. **Don't call `esp_image_verify()` before a no-verify load in the same boot**: it sets the static `ram_obfs_value`, and the later load XORs the plainly copied RAM segments → app dies at its first instruction (IllegalInstruction on hardware, odd crashes in QEMU). Hence the own SHA check.
5. **IDF's no-verify load and `esp_image_get_metadata()` don't check the header magic/chip id**: a copy with a broken magic byte would boot. Stage 2 checks the header itself.
6. Plan §4.3 "extra DROM page": IDF's `set_cache_and_start_app()` already does it; nothing to port.
7. Boox's bootloader switches the flash to **QIO** at runtime (its header says DIO); stage 2 leaves that alone.
8. UART0 pins: see "Boox bootloader: UART pins". The dev loader re-attaches them; the Picco loader doesn't.
9. QEMU quirk: direct ROM SPI reads (`bootloader_flash_read(..., false)`) return data shifted by 2 bytes in QEMU; stage 2 doesn't use that path.

## Test apps and tools (how to use)

- Build all: `tools/build-testapps.sh [names]` → `out/app_*.bin` (6 variants, below), plus `out/idf-bootloader.bin` / `out/idf-partition-table.bin` (stock IDF 5.5.5, for comparison). Each variant has its own build dir (`test-apps/testapp/build_<name>`): ~2–3 min each from scratch, much less after.
- One project `test-apps/testapp` (not separate app_a/app_b dirs as §6 says): `-DAPP_NAME=A|B`, `-DCRASH_BEFORE_CONFIRM=1`.
- Uses Picco partition table `test-apps/testapp/partitions_picco.csv`; the generated binary is byte-identical to Boox's.
- `CONFIG_SPI_FLASH_DANGEROUS_WRITE_ALLOWED=y` (state sectors are inside the running partition).
- App prints `TESTAPP app=… slot=… boot=… rtc=… reset=… wake=… state=… t_app_main_ms=…` each boot, confirms a TRIAL of its own slot (crash variant aborts instead), then takes commands: `i` info, `r` restart, `s` sleep 5 s, `L` 200-cycle sleep loop, `c` crash, `v` verify both slots, `t` trial the other slot, `x` erase state, `u` receive an image for the other slot (921600 baud, 4 KB chunks with CRC and ack; reads back, checks SHA-256 and the image's own hash, then TRIAL + restart), `z` guard test (all writes outside the other slot must be refused; test data is 0xFF so a guard bug can't change flash), `P0`/`P1`/`P2` (phase 5: make the next record write stop for good after its sector erase / after writing half the record, so the host can cut the power there). Status line also has `ver=N big=bytes`.
- Phase 5 additions: `TESTAPP mark <step>` lines just before each risky step (`erase`, `verify slot=X`, `record seq=N state=S sector=K`), used to time cuts; on a trial boot `TESTAPP confirm pending` and a 300 ms window in which `P1`/`P2` can be sent before the confirm's record write; after a power-on reset the app drops UART input received in its first 1.5 s, then prints `TESTAPP ready`. **Send commands only after `TESTAPP ready`.**
- Variants (`tools/build-testapps.sh [names]`): app_a, app_b (v1), app_b_crash, app_b_v2, app_a_v3, app_b_big (v4, 5,000,000-byte random blob embedded, CrossPoint-sized).
- `tools/phase2.py LABEL`: deep-sleep loop runner (logs docs/logs/phase2/). `tools/phase4.py [scenario]`: update scenarios (logs docs/logs/phase4/; its state file is `out/state4.bin`).
- `tools/phase5.py [-n N] [point ...]`: power cuts (logs docs/logs/phase5/; state file `out/state5.bin`). See "Phase 5: power cuts" below.
- `tools/usbpower.py off|on|cycle [SECONDS]`: switches the Pi 4's USB port power (the VIA hub 1-1 and root hub usb2, all ports ganged) with a usbdevfs ioctl in ~1.5 ms. `tools/setup-usb-power.sh` (sudo, once): installs `uhubctl` and `/etc/udev/rules.d/52-usb-power.rules` (dialout may use /dev/bus/usb and the ports' `disable` files).
- Its slot comes from `spi_flash_cache2phys()` of a rodata marker.
- Boot-state struct: `common/boot_state/include/boot_state.h` (static_asserts: size 96, crc at 88, tries at 92). crc = zlib CRC-32 = `esp_rom_crc32_le(0, …)`; confirmed on the chip (the loader accepts `mkstate.py`'s records, and `mkstate`-style checks accept the app's).
- `tools/mkstate.py`: builds the 8 KB state area (`--active`, `--state`, `--tries-used`, `--sector`, `--seq`, `--empty`). Checks each image's appended SHA-256.
- `tools/mkflash.sh`: merges a 16 MB image (Boox boot area + loader + state + A + B); `--no-loader` puts app A at 0xE0000; `--idf-bootloader` uses the stock one.
- `tools/qemu-run.sh IMG SECS`: runs it in QEMU like `idf.py qemu` (-m 32M, default eFuse file in out/qemu/).
- `tools/phase0.py [scenario…]`: scenario runner. QEMU by default (logs `docs/logs/phase0/`); `TARGET=board` flashes loader/state/A/B to the dev board (refuses unless the port is the CH343) and runs over serial (logs `docs/logs/phase1/`); `BL=idf` uses the stock IDF bootloader. Run board mode with the IDF python (pyserial). Before each key it sends, it waits for the current boot's `TESTAPP ready`. Scenarios: valid_a, valid_b, valid_b_bad_header, trial_b_ok, trial_b_bad_sha, trial_b_crash_rollback, trial_b_wrong_image, no_record, no_record_no_a, reboots_50 (board), deep_sleep (board).
- `tools/serlog.py`: resets the dev board via RTS and prints serial; `--no-reset`, `--send KEYS`. Run with `~/.espressif/python_env/*/bin/python` (has pyserial).

## Phase 5: power cuts (how it works, results)

- **Power:** the Pi cuts the dev board's USB power itself (`tools/usbpower.py`, ~1.5 ms; off for 1 s per cut). The board's USB-UART loses power too, so **the first boot after a cut is never logged**: the board has booted before it is back on USB (~0.5 s after power-on, new USB device number). The script reopens the port without a reset, waits for `TESTAPP ready`, and judges that boot from its status line (`reset=POWERON` proves the cut was real).
- **Aiming:** each point waits for a `TESTAPP mark` line (or another known line) and cuts after a random delay in that step's window; the `_erased`/`_half` points instead make the app stop inside a record write and cut there.
- **After every cut** it checks: power-on reset; record VALID and the running copy is the one it names; (copy, seq) is one the point allows; a restart gives the same (loader log); the running copy passes `esp_image_verify`; and an update still works (a full upload for the small-image points, a trial of the other copy for the rest).
- **Setups:** `erase`, `write`, `write_late`: dev loader, A = app_a, B = app_b, record VALID A seq 1. The rest: B = app_b_big (5.25 MB), so verify (~0.5 s) and the loader's trial SHA-256 (~0.4 s) are long enough to cut into. The 5 MB image is flashed once per run (~75 s); before each cut only the boot state (8 KB) is re-flashed.

| Point | Cuts | Window after marker | Allowed outcome | Result |
|---|---|---|---|---|
| erase (81 blocks, ~1.7 s) | 20 | 0–1.6 s | A seq 1 | 20/20 |
| write (transfer ~4.6 s) | 20 | 0.05–2.3 s | A seq 1 | 20/20 (cuts 7–51% in) |
| write_late | 10 | 2.3–4.7 s | A seq 1; past the end as for record | 10/10 (88–98% in) |
| verify (esp_image_verify, 5.25 MB) | 20 | 0–0.6 s | A seq 1, or B seq 3 if the TRIAL record was complete | 20/20 |
| record (TRIAL record write) | 20 | 0–60 ms | A seq 1 or B seq 3 | 20/20 (3 inside the write) |
| record_tight | 20 | 0–20 ms | A seq 1 or B seq 3 | 20/20 (17 inside) |
| record_erased / record_half | 5 + 5 | paused there | A seq 1 | 10/10 |
| trial_boot (restart, loader SHA, start, confirm) | 20 | 0–1.2 s | B seq 3 | 20/20 |
| confirm (VALID record write by the new copy) | 20 | 0–60 ms | B seq 3 | 20/20 |
| confirm_tight | 20 | 0–20 ms | B seq 3 | 20/20 (20 inside) |
| confirm_erased / confirm_half | 5 + 5 | paused there | B seq 3 (trial retried, then confirmed) | 10/10 |

Logs: `docs/logs/phase5/<point>.log` (last run of each point), `summary.txt`, `full-run-main.out` (the 150-cut run), `tight-run.out`.

Learned:
- A record write (4 KB sector erase + 96 bytes) takes only **~17 ms** on the dev board's Boya flash, so cuts aimed at it need a 0–20 ms window.
- Junk bytes from the USB-UART powering up can read as test-app commands; hence the app's 1.5 s input drop after power-on. This is a dev-board effect: the Picco's console is native USB.
- These cuts remove VBUS from a dev board with its own capacitors; the Picco runs from a battery, so its real-world equivalent is a brown-out or a flat battery. Not tested on the Picco itself.

## CrossPoint fork: findings (2026-12-19)

**Building and testing the fork on this Pi** (all from `../crosspoint-reader-picco-ota`):
- Firmware: `.venv/bin/pio run -e picco` (pioarduino core 6.1.19 in the fork's `.venv`). First build 41 min; later builds ~10 min, because PlatformIO's build cache refills most objects even when it resets `.pio/build/picco`; the single-core link is ~5 min of it. Log to `../picco/out/crosspoint-build/`.
- Host tests: `cmake -S test -B <dir> && cmake --build <dir> --target PiccoBootRecordTest -j4 && <dir>/picco_boot_record/PiccoBootRecordTest` (system cmake + g++; gtest is fetched).
- Formatting: clang-format 21.1.8 is in the fork's `.venv` (pip `clang-format`); run `PATH="$PWD/.venv/bin:$PATH" ./bin/clang-format-fix -g` for tracked files, and `.venv/bin/clang-format -i <file>` for new untracked ones (`-g` skips them).
- Test vectors for the record come from this repo's `tools/mkstate.py` (install record VALID-A seq 1; TRIAL-B seq 2 with one try used).

- Build: PlatformIO = pioarduino core 6.1.19 in the fork's ignored `.venv` (`. .venv/bin/activate; pio run -e picco`); platform espressif32 55.03.311, Arduino core 3.3.11 on **ESP-IDF 5.5.5**. The `picco` env extends `[base]` only: prebuilt core libs, no `custom_sdkconfig`, so no nested core pin. Build logs go to `out/crosspoint-build/`.
- The prebuilt S3 core has `CONFIG_SPI_FLASH_DANGEROUS_WRITE_ABORTS=y`: a write inside the running partition **aborts**. `custom_sdkconfig` is not an option for the Picco (the custom core rebuild drops TinyUSB, needed for USB MSC). Plan: `-Wl,--wrap=esp_partition_main_flash_region_safe` (defined in `libesp_partition.a`, called from `libspi_flash.a`'s `main_flash_region_protected()` in `dio_opi/`), allowing only the inactive copy and the two boot-state sectors.
- Also in that sdkconfig: `CONFIG_APP_ROLLBACK_ENABLE=y` (start-up may write otadata; the loader ignores otadata).
- SD update: `firmware_flash::flashFromSdPath()` (`src/network/FirmwareFlasher.cpp`) already writes raw (`esp_partition_erase_range/write`, interleaved per 64 KB) and switches otadata itself (`OtaBootSwitch.cpp`); it validates the file but never reads back the written flash.
- Wi-Fi update: `OtaUpdater::installUpdate()` streams into `esp_ota_begin/write/end` + `esp_ota_set_boot_partition` (the `FirmwareFlasher.h` comment saying it goes via an SD file is stale).
- Picco gating: `SettingsActivity.cpp:211` hides both update actions; `main.cpp:758` keeps the SDK recovery hatch (`RecoveryBoot`, switches otadata) off on the Picco. One deep-sleep path: `enterDeepSleep()` (`main.cpp:593`). End of `setup()` (~`main.cpp:940-1000`) picks the first screen; `rebootedFromPanic` goes to the crash report.
- `firmware_flash::runningPartitionChipId()` reads offset 12 of the `app` partition: with the loader that is the loader's header (also ESP32-S3, so it matches).
- USB upload (`scripts/app_only_upload.py`) writes at 0xE0000, i.e. over the loader.
- **First build of the unchanged fork** (`pio run -e picco`, develop 7afd5445): SUCCESS, 0 warnings, 41 min on the Pi 4 from scratch (packages download + ~1,100 files + a ~5 min single-core link); later builds reuse the cache. `firmware.bin` 5,407,024 bytes = 72.4% of a 7.125 MiB copy (2.06 MB headroom; stock 2.1.0 was 5,358,560). esptool: checksum and appended SHA-256 valid, ESP-IDF v5.5.5, 7 segments. Its link line already uses `-Wl,--wrap=` (panic_print_backtrace, panic_abort, ...), so a wrap for the flash-write check fits the existing build. Log: `out/crosspoint-build/picco-build.log`.

## Boox bootloader: UART pins

Boox's bootloader is built without a UART console. Before starting the app it runs `release_default_console_io()`: GPIO43 (U0TXD) becomes a plain GPIO with output disabled, U0RXD is disconnected. An app with a UART console never re-routes them, so it runs but is silent and deaf on UART0 (looks like a hang). Fix in the test app: `uart_set_pin(UART_NUM_0, 43, 44, …)` first thing in `app_main`; logs before that are lost on hardware (QEMU doesn't model this, so it shows them). The dev loader does the same; the Picco loader leaves the pins alone. CrossPoint's console on the Picco is native USB (303a:4001), so probably unaffected (check in phase 6).

## Backups (§8.2 step 2)

- `backup/picco-stock-1.bin` and `backup/picco-stock-2.bin`, 16 MB each, mode 600, folder mode 700.
- SHA-256 of both: `52733f11536324ee156cf973d655e1667c6c96c45524c7693ee6b0bc9eed9e58`
- Private: NVS may hold Wi-Fi credentials. **Still to do: copy them off this Pi.**
- Restore: `esptool --chip esp32s3 -p /dev/ttyACM0 write-flash 0 backup/picco-stock-1.bin`

## Device facts

- ESP32-S3 (QFN56) rev v0.2, 240 MHz dual core, 8 MB embedded PSRAM, 40 MHz crystal.
- Flash: 16 MB, GigaDevice (mfr 0xc8, device 0x4018), quad per eFuse, 3.3 V.
- USB: USB-Serial/JTAG (`303a:1001`), shows up as `/dev/ttyACM0` on this Pi.
- eFuses (read-only `summary`): Secure Boot off, flash encryption off (SPI_BOOT_CRYPT_CNT=0), download mode enabled. Never run `espefuse burn-*`.

### Partition table (from dump, 0x8000)

| Name | Type | Offset | Size |
|---|---|---|---|
| nvs | data | 0x9000 | 0xC000 |
| otadata | data | 0x15000 | 0x2000 |
| safeboot | app factory | 0x20000 | 0xC0000 |
| app | app ota_0 | 0xE0000 | 0xE70000 (14.44 MiB) |
| spiffs | data | 0xF50000 | 0x80000 |
| coredump | data | 0xFD0000 | 0x10000 |

Matches the plan's assumptions.

### Boox bootloader (0x0–0x8000)

- Valid ESP32-S3 image, DIO, 80 MHz, 16 MB, entry 0x403C8898, has validation hash.
- Segments: DRAM 0x3FCE2820 (0x640), IRAM 0x403C8700 (0xC84), IRAM **0x403CB700** (0x2924).
- 0x403CB700 matches the plan's `iram_loader_seg` start for stage 2.
- `esp_bootloader_desc_t` at 0x20 (magic 0x50, version 1): **ESP-IDF 5.5.4**, built Sep 14 2026 12:19:21.

### App images (esp_app_desc_t)

| Slot | Project | Version | IDF | Built |
|---|---|---|---|---|
| safeboot (0x20000) | nano_reader | 0.0.1+2621 | 5.5.4 | Sep 15 2026 |
| app (0xE0000) | arduino-lib-builder (CrossPoint 2.1.0, PlatformIO env `picco-gh_release`) | ee57070 | **v5.5.5** | Jul 20 2026 |

- While CrossPoint runs, USB shows `303a:4001` (native USB CDC), not the USB-Serial/JTAG `303a:1001`.

## Tools on this Pi

- esptool v5.7.0: `~/.venvs/esptool/bin/esptool` (reinstall: `python3 -m venv ~/.venvs/esptool && ~/.venvs/esptool/bin/pip install esptool`). IDF's own esptool is v4 (underscore commands).
- pyserial: in IDF's Python, `~/.espressif/python_env/idf5.5_py3.13_env/bin/python`. Use it for `tools/phase0.py` (board mode), `phase2.py`, `phase4.py`, `serlog.py`.
- `gh` is logged in as dbenjaminb (HTTPS) and set as git's credential helper.
- esptool v5 syntax: `esptool`, `read-flash`, `--before no-reset --after no-reset`. A plain connect (default `--before`) resets the Picco into download mode; `--after no-reset` keeps it there. Press reset or unplug to boot normally.
- User is in `dialout`.
- All §7 apt prerequisites are already installed (Debian 13 trixie, aarch64). No sudo without a password.
- ESP-IDF v5.5.5: `~/esp/esp-idf-v5.5.5` (shallow clone). Logs in `~/esp/{clone,install,qemu}.log`. Activate with `. ~/esp/esp-idf-v5.5.5/export.sh`.

## Review notes on the plan (all folded into draft 0.2)

1. Test with Boox's real bootloader on the N16R8 for phases 1–6 (backup now exists), not only a stock IDF one.
2. Specify stage 2's stack location; include it and ROM data in the runtime overlap check.
3. Rule: CrossPoint must confirm (VALID) before any deep sleep, or each wake uses a trial try and a full SHA-256.
4. When the VALID-state quick check fails and the loader falls back, write a VALID record for the fallback, so later boots don't repeat the full SHA-256. Same for a failed SHA during a trial.
5. `static_assert` on `sizeof(boot_state_t)` and `offsetof(tries)`, so `mkstate.py` matches the C struct.
6. The normal USB web flasher writes at 0xE0000 and removes the loader; needs a loader-aware USB path or a warning.
7. Broaden the "own image at offset 0" audit: Arduino `ESP.getSketchSize()` / `getSketchMD5()` would report the loader.

## Log

- 2026-12-19: Reviewed plan. Connected Picco, took two matching 16 MB dumps, checked eFuses, read partition table and bootloader header. Created this file.
- 2026-12-19: Read bootloader and app descriptors from the dump: bootloader IDF 5.5.4, CrossPoint 2.1.0 on IDF v5.5.5. Boot-log capture was not needed.
- 2026-12-19: Installed ESP-IDF v5.5.5 + QEMU. Confirmed stage-2 window. Backed up dev board flash, flashed Boox bootloader/ptable/otadata to it; found the Boox bootloader has logging compiled out.
- 2026-12-19: Wrote common/boot_state, test-apps/testapp (3 variants), tools/. Sanity test passes: Boox bootloader starts app_a at 0xE0000 on the dev board (after fixing UART pins) and in QEMU; deep-sleep wake keeps RTC data. Dev board currently has app_a at 0xE0000.
- 2026-12-19: Wrote the loader (stage 1 + stage 2, own image packer). Found and fixed: Boox needs DROM+IROM segments; elf2image too big; SKIP_VALIDATE → RTC writes; esp_image_verify + no-verify load → RAM XOR corruption; no-verify load skips magic check. Phase 0 (QEMU) 9/9 and phase 1 (dev board) 11/11 pass, incl. 50 reboots. Picco variant builds (stage 2 14 KB).
- 2026-12-19: Wrote README.md (plan summary, status, departures). git init + first commit. Not committed on purpose: backup/, out/, boox/*.bin (Boox's firmware). Repo-local git identity: dbenjaminb with the GitHub noreply address (the account blocks pushes that expose a private email).
- 2026-12-19: Phase 2 run started (loader-picco, 200 cycles). Wrote phase-4 updater in the test app (guarded erase/write, upload protocol, guard test), versioned + 5 MB variants, tools/phase4.py.
- 2026-12-19: Phase 2 PASS: 200/200 deep-sleep wakes with loader-picco (docs/logs/phase2/picco-loader-200.log); app_main at 172 ms on every wake.
- 2026-12-19: Phase 4 PASS 9/9 (docs/logs/phase4/). Numbers: 5.25 MB image transfer 121 s at 921600 baud; erase 1.7 s (mostly blank) to 12.3 s (full 5 MB); read-back SHA 1.6 s; esp_image_verify 0.5 s; loader's trial-boot SHA-256 of 5.25 MB ~0.4 s (SHA ok at 484 ms vs 78 ms normal boot). First full run: `big` failed on a host-script bug (re-expected a line already consumed; device behaved correctly, log kept as big-run1-script-bug.log), fixed and re-run PASS. Also fixed: host must not send for 300 ms after an upload (app returns to 115200 100 ms after its last line).
- 2026-12-19: Pushed phase 2/4 work to GitHub (208efe6), then the baselines (0a9a860). User put phases 5 and 6 on hold.
- 2026-12-19: Phase 2 baselines (same app build both ways): 30 wakes no-loader 202 ms vs loader-picco 173 ms; 5.25 MB image, 5 wakes each: 975 ms vs 173 ms. Boox's bootloader verifies the whole image at 0xE0000 every wake; the loader avoids that. Board left with loader-picco, VALID B, app_b_big in B.
- 2026-12-19: Wrote plan draft 0.2 (docs/plan-draft-0.2.md, Markdown; no PDF renderer on this Pi). Keeps 0.1's sections 1–11, marks every change, adds a 'what changed' table and per-phase status.
- 2026-12-19: Hand-over check: added 'Picking this up' (what lives only on this Pi, rebuild and test commands, git/push setup, gotchas); fixed stale tool paths and notes; recorded that CrossPoint 2.1.0 can be cut from the Picco dump for phase 6.
- 2026-12-19: Added tools/setup-usb-power.sh (uhubctl + udev rule) for phase 5 power cuts via the Pi 4's USB port power. Not run yet (needs sudo in a real terminal).
- 2026-12-19: Ran the setup script; power cut via uhubctl confirmed on the dev board (LEDs off, board left USB, came back with reset=POWERON, booted B via loader at 172 ms). Fixed the script's 'disable'-file udev rule (DRIVER hub, not usb); needs a re-run.
- 2026-12-19: Phase 5 started. `tools/usbpower.py` cuts the board's power through the Pi 4's hubs in ~1.5 ms (uhubctl took 200-450 ms, too uneven to aim); the board returns on USB ~0.5 s after power-on. Test app: `TESTAPP mark <step>` lines before erase/verify/record writes, `P1`/`P2` pause a record write after its erase or half-way, and a 300 ms window before confirming (all 6 variants rebuilt). `tools/phase5.py`: cut points erase, write, verify, record, record_erased, record_half, trial_boot, confirm, confirm_erased, confirm_half (20 or 5 each); after each cut checks POWERON, allowed copy/record, restart, verify, and a working update. Shake-out 5/5 pass; full run started (logs docs/logs/phase5/).
- 2026-12-19: First full phase-5 run stopped after 54 cuts (52 pass, 2 harness failures, no loader fault): the script read a new copy's start-up status before it confirmed, and junk bytes from the dev board's USB-UART powering up acted as a command ('s' = deep sleep). Fixes: the app drops UART input for the first 1.5 s after a power-on; the script waits for 'TESTAPP ready' before sending. Added write_late (cuts in the second half of the transfer and just past it). Short re-check 12/12; fresh full run started.
- 2026-12-19: Phase 5 PASS. Main run 150/150 (erase 20, write 20, write_late 10, verify 20, record 20, record_erased 5, record_half 5, trial_boot 20, confirm 20, confirm_erased 5, confirm_half 5); record writes take only ~17 ms, so most 0-60 ms cuts landed after them (3/20 inside): added record_tight/confirm_tight (0-20 ms), 40/40, 37 inside the write. Every cut: power-on reset, old copy A or confirmed B as allowed, same after restart, running copy verifies, next update works. Regression after the test-app change: phase 0 (QEMU) 9/9 after making phase0.py wait for 'TESTAPP ready' before sending (the 1.5 s input drop ate its keys); phase 4 guard + round_trip pass (a first round_trip failure was phase 0 and phase 4 sharing out/state.bin when run at once; phase 4 now uses out/state4.bin). README and plan 0.2 updated.
- 2026-12-19: Phase 1 re-run on the board after the test-app and phase0.py changes: 11/11 (incl. 50 reboots, deep sleep). Hand-over check for phase 5: PROGRESS.md (phase 5 section, test-app commands, tools, gotchas, board state), README (status, tools, departure 10) and plan 0.2 (§6 tools, what-changed table, phase 5 row) updated.
- 2026-12-19: Made a full project snapshot for the user: `~/ipad-share/picco-2026-12-19-phase5.zip` (294 MB, incl. backup/; Picco dump hashes checked inside). Cloned the user's CrossPoint fork to ../crosspoint-reader-picco-ota (develop, submodules initialised, repo-local noreply identity).
- 2026-12-19: CrossPoint fork: installed PlatformIO (pioarduino 6.1.19, fork .venv), first `pio run -e picco` running. Read the update paths and Picco gating; found the abort-on-dangerous-write setting and the link-wrap way around it. Wrote the design for plan §5 into the fork's README (user asked for plan, changes and a link to this repo there); not committed (the fork's rules need the user's approval).
- 2026-12-19: Fork docs: added `docs/picco-ab-updates.md` (record format, loader boot rules, update steps and power-cut behaviour, timings, toolchain facts and the wrap plan, code touched, install/remove, how to verify) and linked it from the README with a web-installer warning. Pushed branch `docs/picco-ab-readme` to the user's fork (origin only; no upstream remote; develop untouched; no PR). First `pio run -e picco` still compiling.
- 2026-12-19: Added a ruleset to the fork (user's choice): PR required on develop, no bypass. Fork docs branch now also has the implementation plan (16848e60).
- 2026-12-19: Fork's first Picco build passed: 5,407,024 bytes, fits a copy with 2.06 MB to spare.
- 2026-12-19: Fork PR #1 (docs/picco-ab-readme) merged by the user into develop (bf8ebee3). Build result pushed on new branch `docs/picco-ab-build-baseline` (9624b6f1), for the user to PR.
- 2026-12-19: README and plan 0.2 brought up to date with the fork: §5 links the fork and its reference page, the write-permission blocker now describes the abort and the link-time wrap (custom_sdkconfig ruled out), and the risks tables gain 'update source' and 'version scheme'.
- 2026-12-19: User decided the fork's open questions (all as recommended): confirm at first screen (not after panic) + before deep sleep; Wi-Fi via SD file then the SD path; About shows A/B when the loader is present; loader-aware USB upload later; extend ota_version::isNewerThan() to order pre-release suffixes (2.1.0-ab.N). Fork PR #2 merged. Decisions pushed on fork branch docs/picco-ab-decisions (87a0a959), for the user to PR.
- 2026-12-19: Fork change 1 (boot-state module) started on feat/picco-ab-updates (from develop c0b495c1), uncommitted: src/network/PiccoBootRecord.{h,cpp} (record rules, no SDK; host tests test/picco_boot_record, 8/8 pass against mkstate.py records), src/network/PiccoLoader.{h,cpp} (esp_flash read/write with read-back, running copy via spi_flash_cache2phys; refuses writes without the loader or with a seq that wouldn't win). All behind FREEINK_DEVICE_PICCO. clang-format 21 installed in the fork's .venv (pip). Nothing calls the module yet (later changes do). Next: Picco build, then the fork's four handoff reviews.
- 2026-12-19: Change 1 Picco build passes (10 min incremental; PlatformIO's build cache refills most objects, the ~5 min link dominates), 0 warnings, firmware.bin still 5,407,024 B (module unreferenced so far; gc'd). Host tests 8/8. Waiting on the user before the four handoff reviews.
- 2026-12-19: Break. Change 1 pushed as WIP to the fork's feat/picco-ab-updates (user asked to push all changes); handoff reviews still to run. Next steps rewritten for a cold pick-up.
- 2026-12-19: Fork change 1 handoff: the four read-only reviews (correctness, architecture, embedded, i18n-docs) launched on ac0e70e2 against develop c0b495c1, user's go-ahead. clang-format 21 dry run clean on the new files. Waiting on results.
- 2026-12-19: Change 1 reviews in. Correctness + embedded both found a HIGH bug (confirmed with esptool): detection by a rodata marker's address range said "copy A" on a plain install at 0xE0000, because that image (DROM 0xE0020-0x3255E0) reaches into A's range; once change 2 allows state-sector writes it would erase inside the running image. User accepted exact-base detection: `spi_flash_cache2phys(esp_app_get_description())` must be exactly 0x100020 (A) or 0x820020 (B), new pure `slotOfAppDesc()`. Also: writeRecord refreshes the caller's BootState (stale-snapshot guard); README / plan doc detection text and test-plan row fixed (i18n-docs + architecture). Rejected: reuse credential CRC, move BootState. Carried forward: change 2 wrapper must reuse runningSlot()/the address constants (no range detection); 2 lands before 3/4 (until then writes abort); no record write during USB MSC or a display refresh (4 KB erase stalls the cache ~45 ms+). The loader repo's test app uses the same range rule (harmless: never runs at 0xE0000). Host tests 9/9; final `pio run -e picco` and the follow-up round (correctness, embedded) running; fixes uncommitted on feat/picco-ab-updates.
- 2026-12-19: Change 1 follow-up round clean (correctness, embedded). Final `pio run -e picco` SUCCESS, 0 warnings, 9 min 27 s, firmware.bin 5,407,024 B (module still unreferenced); log out/crosspoint-build/picco-build-3.log. Host tests 9/9. Remaining: user's design acceptance + hardware test plan, then commit (needs approval; amend or follow-up commit on the WIP ac0e70e2).
- 2026-12-19: User accepted change 1's design (exact-base detection; no record needed; absolute addresses via esp_flash; change 2 before 3/4). Amended the WIP commit into one change-1 commit 1ac603de on feat/picco-ab-updates (local; origin still has ac0e70e2, so a force push is needed). Handoff for change 1 complete apart from hardware tests (user, once change 3/4 calls the module). Next: change 2 (write-permission wrap), reusing runningSlot()/the address constants.
- 2026-12-19: Force-pushed 1ac603de to the fork's feat/picco-ab-updates (replaced WIP ac0e70e2), user-approved. Change 1 complete; next is change 2.
- 2026-12-19: Fork change 2 (write-permission wrap) written, uncommitted on feat/picco-ab-updates: pure `writeAllowed(running, addr, size)` in PiccoBootRecord (loader present, non-empty range wholly inside the inactive copy or the two state sectors; 64-bit end so no wrap-around), `__wrap_esp_partition_main_flash_region_safe` in PiccoLoader.cpp (else `__real_`), `-Wl,--wrap=esp_partition_main_flash_region_safe` in the three picco* envs, docs step 2.2. IDF 5.5.5 calls the check at the start of esp_flash_erase_region/write (CHECK_WRITE_ADDRESS, before spi1_start), so the wrapper may live in flash; the other caller (flash_ops.c is_safe_write_address) is unused in this config. Host tests 10/10. Picco build running (log out/crosspoint-build/picco-build-4.log).
- 2026-12-19: Change 2 Picco build SUCCESS, 0 warnings, 9 min 25 s (cache hit despite the platformio.ini flag change), firmware.bin 5,407,248 B (+224 B: wrapper + writeAllowed + runningSlot now linked). objdump: IDF's `main_flash_region_protected` (IRAM) calls `__wrap_esp_partition_main_flash_region_safe` (flash, 0x421b3ea4), and already calls the flash-resident `esp_partition_is_flash_region_writable` just before it, so a flash-resident wrapper matches IDF's own assumption. Log out/crosspoint-build/picco-build-4.log. Next: the four handoff reviews (ask user).
- 2026-12-19: Change 2 handoff: four read-only reviews launched on the uncommitted diff vs 1ac603de (pinned copy sha256 e0c9d245…), user's go-ahead. clang-format dry run clean. Packet: scratchpad packet2.md.
- 2026-12-19: Change 2 reviews in: no bugs (correctness, embedded clean; architecture sound). Fix batch applied (user-approved): runningSlot() cached once per boot (static, kSlotUnknown = -2) because cache2phys takes the MMU mutex on every flash write; new pre-script `scripts/check_picco_wrap.py` in [base] extra_scripts fails any FREEINK_DEVICE_PICCO env without the wrap flag (tested: fails in 7 s without it); docs: README status + item 3, plan status, the wrap test-plan row (writes outside app behave as stock; embedded reviewer's device checks), "re-check objdump after core updates". Host tests 10/10. Final build (out/crosspoint-build/picco-build-5.log) and follow-up round (correctness, embedded) running.
- 2026-12-19: Change 2 follow-up round clean (correctness, embedded). Final `pio run -e picco` SUCCESS, 0 warnings, 8 min 22 s; check_picco_wrap.py passed silently; objdump: main_flash_region_protected still calls __wrap_ (0x421b3eb4); firmware.bin 5,407,264 B. Log out/crosspoint-build/picco-build-5.log. Remaining: user's design acceptance + hardware test plan, then commit (approval) and push (explicit instruction).
- 2026-12-19: User accepted change 2's design (always-on under the loader; link-time wrap re-checked after core updates; wrapper in flash; a failed lookup sticks until reboot, fail-safe). Committed 84c88616 on feat/picco-ab-updates (local, 1 ahead of origin; push needs the user's say-so). Next: change 3 (SD update path).
- 2026-12-19: Pushed 84c88616 (change 2) to the fork's feat/picco-ab-updates, user-approved. Next: change 3 (SD update path).
- 2026-12-19: User merged fork PR #3 (decisions) into develop (a1f636dd) and opened PR #4 from feat/picco-ab-updates (title still "(WIP)"); it conflicted in README (status row). Rebased onto develop (user-approved), kept the branch's status line; code identical to before, host tests 10/10; force-pushed: change 1 = 0644a689, change 2 = cbb1ee07. Change 3 work-in-progress (SD update path, uncommitted) stashed and restored around the rebase.
- 2026-12-19: Fork change 3 (SD update path) written, uncommitted on feat/picco-ab-updates (on cbb1ee07): `flashFromSdPath()` takes a Picco branch when the loader is present (`flashInactiveCopy`): validate with kSlotSize, require the appended SHA-256 under the loader (new `NO_HASH`), erase/write the inactive copy with esp_flash_* 64 KB at a time, read back from flash (SHA-256 over len-32 == streamed trailer, and flash trailer == streamed trailer; new `VERIFY_FAIL`), then `trialRecord()` + `writeRecord()` (new `BOOT_STATE_FAIL`); no otadata. New pure `trialRecord()` in PiccoBootRecord, host-tested byte-identical to mkstate.py's TRIAL record. New `firmware_flash::updateSizeLimit()` used by SdFirmwareUpdateActivity (the Picco has no second OTA partition). Loader facts used: it needs hash_appended, checks rec.len == image_len (incl. 32-byte trailer) and rec.sha == appended digest. Host tests 12/12; docs (plan step 2.3, status, SD/read-back test rows; README). Build running (out/crosspoint-build/picco-build-6.log).
- 2026-12-19: Doc audit (user-asked): rule = the fork documents the contract with the loader and its own code; this repo the loader, install, test evidence and the working log. Fixed here: README §5 and plan 0.2 §5 rewritten as "CrossPoint changes (in the fork)": the fork's reference page is the source for the CrossPoint side, boot_state.h for the record; status; as-built summary (exact-base detection replaces the old "valid record at 0xF0000" rule; wrap implemented; SD path; confirm); risks rows (protected write implemented, update source / version scheme decided, assumptions audited); README banner. Uncommitted. Fork tidy-up left for a `docs:` commit after change 3: one numbered change list (reference page; README keeps overview, warning, status, link), decisions only on the reference page, refresh "Code this touches" (stale "as of 7afd5445"), drop the PROGRESS.md link from the reference page, shorten its install section to a link + warning.
- 2026-12-19: Change 3 Picco build SUCCESS, 0 warnings, 9 min 23 s, firmware.bin 5,409,920 B (+2,656). Log out/crosspoint-build/picco-build-6.log. Next: the four handoff reviews (ask user).
- 2026-12-19: Change 3 handoff: four read-only reviews launched on the uncommitted diff vs cbb1ee07 (pinned copy sha256 a05863e9…), user's go-ahead. Packet: scratchpad packet3.md.
- 2026-12-19: Change 3 reviews in. Correctness (and embedded, independently): updating while the running copy is itself on trial overwrites that record's fallback; the loader's rollback (`loader_main.c`, `used >= max_tries`) writes VALID for the fallback and boots it **without full_check**, so a failed update there could leave a VALID record on a broken copy. User chose refusal: pure `trialAllowed()`, `picco_loader::canStartTrial()` before anything is erased (`BOOT_STATE_FAIL`). Also (architecture): read-build-write moved to `picco_loader::startTrial()`; streamed trailer dropped, read-back = SHA(flash body) vs flash trailer (the loader's own check). Docs: step 2.3, SD/read-back rows (timings marked expected; large image, stack checks), code table, README item 4. Kept: progress at 100% during the ~2 s read-back; the copied write loop. Host tests 13/13. Builds running: picco (picco-build-7.log), then default/ESP32-C3 (default-build-1.log, first ever: toolchain download + full compile). Follow-up round (correctness, embedded) running.
- **Loader fix for later (not in the fork):** the TRIAL rollback branch should `full_check()` the fallback before writing VALID and booting it, as `fall_back()` does; needs phases 0-5 re-run.
- 2026-12-19: Change 3 follow-up round clean (correctness, embedded). Note for changes 4/7: the update reads the boot state before the long write; writeRecord's seq check only sees the sector it writes, so if anything could write the state during an update (e.g. a confirm), re-read the state in startTrial or serialize the writers.
- 2026-12-19: Change 3 final Picco build SUCCESS, 0 warnings, 8 min 11 s, firmware.bin 5,410,080 B (72.4% of a copy, 2,061,024 B free; +3,056 for changes 1-3). User skipped, for now, a post-build size check in the picco envs (fail > 7.125 MiB, warn > 6.5 MiB); the device still refuses oversize images (TOO_LARGE). default (ESP32-C3) build running (default-build-1.log).
- 2026-12-19: `pio run -e ws397` (non-Picco S3, prebuilt core) SUCCESS, 0 warnings, 26 min (tree 532be34c, unchanged). All change 3 checks done; next: user's design acceptance, then commit.
- 2026-12-19: User accepted change 3's design; committed 590ccacc on feat/picco-ab-updates (not pushed). Next: change 4 (confirm).
- 2026-12-19: Pushed 590ccacc (change 3) to the fork's feat/picco-ab-updates, user-approved; PR #4 now has changes 1-3.
- 2026-12-19: Change 4 (confirm) written: host tests 15/15, clang-format applied, Picco build started (picco-build-8.log).
- 2026-12-19: Change 4 Picco build SUCCESS, 0 warnings, 9 min 26 s, firmware.bin 5,410,288 B (+208 vs change 3); confirm/trialPending/confirmRecord/runningOnTrial linked. Next: ask the user to start the four handoff reviews.
- 2026-12-19: Change 4 handoff: four read-only reviews launched on the uncommitted diff vs 590ccacc (pinned sha256 a2f7a90b…), user's go-ahead. clang-format dry run clean. Brief and diff copied to out/handoff-change3/ (packet4.md, change4.diff).
- 2026-12-19: Change 4 reviews all in. HIGH (correctness + embedded, verified in code): on Splash boots (incl. the ESP.restart after an SD update) Home/reader is only queued (replaceActivity defers while BootActivity is current), so requestUpdateAndWait paints Boot and confirm runs before the first real screen. Proposed fix: one-shot confirm in loop() once a non-Boot screen has painted (new ActivityManager accessor), sleep guard retries only after a failed confirm and moves after Wi-Fi teardown. LOW: SD-error early return and short power-button wakes never confirm (proposed: accept + document). Docs points a-d. Awaiting user.
- 2026-12-19: User approved change 4 fixes and accepted the two limits (SD-error early return, short power-button wake never confirm). Applied: ActivityManager::isScreenPainted(); PiccoConfirm {None, Due, Failed}: setup() marks Due (waits for paint on SplashlessWake only), loop() confirms once a non-Boot screen painted and render idle; enterDeepSleep() retries only Failed, after Wi-Fi teardown. Docs a-d + limits. Host tests 15/15. Diff pinned sha256 288cdc8a (out/handoff-change3/change4-final.diff). Picco build picco-build-9.log running; follow-up round (correctness, embedded) running.
- 2026-12-19: Change 4 follow-up round clean (correctness, embedded); both Low notes (a render requested in the same pass may start after the erase) resolved by rewording comments/docs. Final diff sha256 c49d918e (out/handoff-change3/change4-final2.diff). Picco build SUCCESS, 0 warnings, 14 min 37 s, firmware.bin 5,410,448 B; main.cpp compiled after the last edit. Next: user's design acceptance, then commit.
- 2026-12-19: User accepted change 4's design; committed f035318d on feat/picco-ab-updates (not pushed). Next: change 5.
- 2026-12-19: Pushed f035318d (change 4) to the fork's feat/picco-ab-updates, user-approved; PR #4 now has changes 1-4.
- 2026-12-19: Change 5 written (SD update action shown under the loader only); Picco build started (picco-build-10.log).
- 2026-12-19: Phase 6 hardware need recorded: the user has no SD card module for the dev board (needed for the SD update / confirm tests); both USB ports must be cabled.
- 2026-12-19: Change 5 Picco build SUCCESS, 0 warnings, 9 min 31 s, 5,410,464 B (+16). Phase 6 SD: the Picco build uses 4-bit SDMMC (CLK41 CMD42 D0=40 D1=39 D2=44 D3=43); GPIO43/44 are the dev board's UART to the CH343, so the dev board needs 1-bit SDMMC (a dev-only bus-width setting) and a passive 3.3 V microSD breakout (no 74LVC125 buffer, no 5 V regulator), wired SCK->41 (CLK), MOSI->42 (CMD), MISO->40 (DAT0), CS (DAT3) tied to 3.3 V. Safe choice: Adafruit 4682 (SPI or SDIO). User is choosing a module.
- 2026-12-19: Change 5 handoff: four read-only reviews launched on the uncommitted diff vs f035318d (sha256 16e74bea), user's go-ahead. Brief: out/handoff-change3/packet5.md.
- 2026-12-19: Session paused on the usage limit during change 5's reviews (none completed). State recorded above; change 5 left uncommitted in the fork on purpose (not reviewed or accepted).
