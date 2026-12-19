/*
 * Loader stage 1 link map.
 *
 * The whole loader image must fit in 64 KB (0xE0000-0xF0000). Both flash
 * segments therefore sit in the image's first 64 KB flash page:
 *   DROM 0x3C000020: app descriptor (must be first) + stage 2 image
 *   IROM 0x4200F000: 16-byte placeholder; elf2image pads the file so this lands
 *                    at file offset 0xF000 (vaddr and file offset must agree
 *                    modulo 64 KB). On the S3, IROM and DROM page 0 share MMU
 *                    entry 0, and both map flash page 0 of the image: consistent.
 *   IRAM 0x40380000: stage 1 code, in normal app RAM, clear of the bootloader
 *                    window (0x403C8700-0x403D2700) and its DRAM alias.
 */
ENTRY(stage1_entry)

MEMORY
{
  drom (R)  : org = 0x3C000020, len = 0xE000
  irom (RX) : org = 0x4200F000, len = 0x10
  iram (RWX): org = 0x40380000, len = 0x1000
}

SECTIONS
{
  .flash.appdesc : ALIGN(16)
  {
    KEEP(*(.flash.appdesc))
  } > drom

  .flash.rodata : ALIGN(16)
  {
    KEEP(*(.flash.rodata.stage2))
    *(.rodata .rodata.*)
  } > drom

  .flash.text :
  {
    KEEP(*(.flash.text.dummy))
  } > irom

  .iram0.text : ALIGN(4)
  {
    *(.literal .literal.* .text .text.*)
  } > iram

  /* Stage 1 must not need RAM initialisation. */
  .data : { *(.data .data.* .bss .bss.* COMMON) }
  ASSERT(SIZEOF(.data) == 0, "stage 1 must have no .data/.bss")

  /DISCARD/ : { *(.comment) *(.xtensa.info) *(.note.*) }
}
