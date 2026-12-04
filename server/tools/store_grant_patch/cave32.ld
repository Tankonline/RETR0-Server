/* Project RETR0: 32-bit (armeabi-v7a) store-grant code. Placed over the Dear ImGui demo window's docking help text
   in .rodata of libRealRacing3.so (0x266a68, 1173 bytes, inside the R+X segment; used only by the never-shown demo
   window). Byte 0x266a68 is set to 0 so the text is empty; the code starts at 0x266a70. */
ENTRY(grant_entry32)
SECTIONS
{
    . = 0x266a70;
    .text : {
        *(.text .text.*)
        *(.rodata .rodata.*)
    }
    /DISCARD/ : {
        *(.comment) *(.note .note.*) *(.eh_frame .eh_frame_hdr) *(.ARM.exidx*) *(.ARM.attributes)
        *(.data .data.* .bss .bss.*)
    }
}
