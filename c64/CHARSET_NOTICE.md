# C64 character set

This project uses the current custom 64-character set stored in `chars.bin`. The file contains a two-byte `$3800` load header followed by 512 bytes of 8×8 glyph data.

The configurator validates the header and embeds the glyph data in each generated PRG at `$2000`. The VIC-II selects it for the program's 40-column character screen. To update the visible glyphs, replace `c64/chars.bin` and rebuild the PRG.

Charset from Attack of The Mutant Camels C64 game
