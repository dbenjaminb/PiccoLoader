Boox Picco boot area, cut from your own full-flash backup (README.md §7). These are
Boox's binaries and are not in the repository. No NVS, so nothing private.

| File                | Offset  | Size   | SHA-256 (this project's Picco)                                     |
|---------------------|---------|--------|--------------------------------------------------------------------|
| bootloader.bin      | 0x0     | 0x8000 | 9743fe19a60c55a04ad65899f6b586d4f8241a4e0381ea6e9e8c76530e23792a  |
| partition-table.bin | 0x8000  | 0x1000 | b6a38bf1ae879646667da7e47dcef6855ff4bc9ef107b87e5a745795ea3182ac  |
| otadata.bin         | 0x15000 | 0x2000 | 7c0e7928b9f8d90fd5b0d4dcf7bf325674bf4367576345e4789c032e5475741f  |

The bootloader is ESP-IDF 5.5.4 (built Sep 14 2026); otadata selects ota_0 ("app").
