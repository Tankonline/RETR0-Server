// Project RETR0 - Store preservation grant patch, 32-bit (armeabi-v7a libRealRacing3.so, Thumb-2, RR3 14.0.1).
// Independently written; the 32-bit port of store_grant_patch.S grant_entry / pack_entry (STORE_PRESERVATION_GRANTS
// SP-12..SP-15; 32-bit addresses SP-20). Same behaviour: for the store's currency packages (Gold 10051-10057,
// R$ 10045-10050, M$ 10461-10466) and currency packs (10061/10062/10063/10988/10989) the product is looked up in the
// game's own static store, its catalogue metadata is parsed into a reward and awarded through the game's own
// non-purchase award (the offerwall-claim path, last argument 1). No Google Play transaction, no receipt, no
// verification. Every other product runs the original function unchanged.
//
// 32-bit layout (from the 32-bit callers, run 49): store lookup 0x5978f0(storeMgr, id, 1) -> product (pack purchase
// 0xbf8546 uses the same call); product +4 = id, +8 = name, +0x54 = catalogue metadata (AwardProduct 0x5a01f0);
// reward parse 0x6a6d00(reward, meta, name, id); can-award 0x5999e4(reward, 0); award 0x599f34(reward, 0, 1)
// (offerwall claim 0xb34550/0xb3455c); reward dtor 0x498a28; save request 0xbbd414(saveMgr); log 0x974490(fmt, ...).
// Manager pointers: **GOT 0x16775f0 (store), **GOT 0x1677300 (save), loaded PC-relative (the library is PIC).
// Placement: the Dear ImGui demo window's docking help text (0x266a68, 1173 bytes, used only by the never-shown
// demo window 0x9e9c60); its first byte becomes 0 (empty string) and this code starts at 0x266a70.

    .syntax unified
    .thumb
    .text

    .globl grant_entry32
    .thumb_func
grant_entry32:                      // NimbleMTX::PurchaseStoreProduct (0x59e7a8): r0 = this, r1 = product id,
                                    // r2 = std::string* label ("Gold Store"), r3 = std::string* reward metadata
    movw    ip, #10045              // R$ 10045-10050, Gold 10051-10057
    sub     ip, r1, ip
    cmp     ip, #12
    bls     grant_plain
    movw    ip, #10461              // M$ 10461-10466
    sub     ip, r1, ip
    cmp     ip, #5
    bls     grant_plain
    // Run 49: any other product (VIP / car / sale packs) is granted from the reward metadata the store passes in r3
    // (e.g. "type:adhoc,contained_type:rec_pack,id:1000205" for a VIP pack; the same string a Google Play purchase
    // would carry to NimbleMTX::AwardProduct as transaction "metadata"). Run 50 (SP-24): with no metadata the
    // product is granted from its own catalogue metadata (e.g. "type:adjustable_pack": the store parser takes the
    // pack from the active sale offer for this product). Nothing is ever sent to Google Play.
    push    {r1, r2, r3, lr}
    mov     r0, r3
    bl      cstr
    ldrb    r0, [r0]
    pop     {r1, r2, r3, lr}
    cbz     r0, grant_plain
    mov     r2, r3                  // metadata override
    b       grant
grant_plain:
    movs    r2, #0
    b       grant

    .thumb_func
cstr:                               // libc++ std::string* r0 -> const char* (short: bit0 of byte 0 clear, text at +1)
    cbz     r0, 2f
    ldrb    r1, [r0]
    lsls    r1, r1, #31
    ite     eq
    addeq   r0, r0, #1
    ldrne   r0, [r0, #8]
    bx      lr
2:  adr     r0, empty_str
    bx      lr

    .equ    PACK_COUNT, 5           // entries in pack_ids (checked after the table)

    .globl pack_entry32
    .thumb_func
pack_entry32:                       // PackManager pack purchase (0xbf84f4): r1 = pack offer, product id at +4
    ldr     ip, [r1, #4]
    push    {r0, r2, r3}            // r0-r3 are the original function's arguments: keep them for pack_other
    adr     r2, pack_ids
    movs.w  r3, #PACK_COUNT         // a number, not a label difference (newer clang rejects that); .w keeps the
                                    // original 4-byte encoding so the built library is unchanged
1:  cbz     r3, 2f
    ldr     r0, [r2], #4
    cmp     r0, ip
    beq     3f
    subs    r3, #1
    b       1b
2:  pop     {r0, r2, r3}
    b       pack_other
3:  pop     {r0, r2, r3}
    mov     r1, ip
    movs    r2, #0
    b       grant
pack_other:                         // run 49 probe: log the pack offer, then run the original pack purchase
    push    {r0, r1, r2, r3, r4, r5, r6, lr}
    mov     r4, r1
    add     r0, r4, #0x10           // 32-bit offer guess (64-bit: str +0x18, +0x30): strings +0x10 / +0x1c
    bl      cstr
    mov     r5, r0
    add     r0, r4, #0x1c
    bl      cstr
    mov     r6, r0
    ldr     r1, [r4, #4]
    ldr     r2, [r4]
    ldr     r3, [r4, #0xc]
    str     r6, [sp, #-8]!
    str     r5, [sp, #4]
    adr     r0, fmt_pack_probe
    bl      game_log32
    add     sp, #8
    pop     {r0, r1, r2, r3, r4, r5, r6, lr}
    push    {r4, r5, r6, r7, lr}    // displaced original instructions at 0xbf84f4
    add     r7, sp, #0xc
    b.w     pack_continue32         // 0xbf84f8

    .balign 4
pack_ids:                           // currency packs from the store catalogue (type:pack, consumable)
    .word   10061, 10062, 10063, 10988, 10989
pack_ids_end:
    .if (pack_ids_end - pack_ids) != PACK_COUNT * 4
    .error "PACK_COUNT does not match pack_ids"
    .endif

    .thumb_func
grant:                              // r1 = product id, r2 = std::string* reward metadata override or 0
    push    {r4, r5, r6, r7, lr}
    add     r7, sp, #0xc
    push    {r8}
    sub.w   sp, sp, #0x200          // reward object
    mov     r4, r1
    mov     r8, r2

    ldr     r0, .Lstore_got
.Lp_store:
    add     r0, pc
    ldr     r0, [r0]
    ldr     r0, [r0]                // store manager
    mov     r1, r4
    movs    r2, #1
    bl      store_lookup32          // 0x5978f0 -> product
    cbz     r0, not_found
    mov     r5, r0

    mov     r0, sp
    add     r1, r5, #0x54           // catalogue metadata, e.g. "type:wrench, qty:16"
    cmp     r8, #0
    it      ne
    movne   r1, r8                  // ... or the metadata the store passed (packs)
    add     r2, r5, #8
    ldr     r3, [r5, #4]
    bl      reward_parse32          // 0x6a6d00

    mov     r0, sp
    movs    r1, #0
    bl      mtx_can_award32         // 0x5999e4
    mov     r6, r0
    lsls    r0, r0, #31
    beq     after_award
    mov     r0, sp
    movs    r1, #0
    movs    r2, #1                  // non-purchase award (offerwall-claim path)
    bl      mtx_award32             // 0x599f34
after_award:
    mov     r0, sp
    bl      reward_dtor32           // 0x498a28

    ldr     r0, .Lsave_got
.Lp_save:
    add     r0, pc
    ldr     r0, [r0]
    ldr     r0, [r0]                // save manager
    bl      save_request32          // 0xbbd414

    adr     r0, fmt_grant
    mov     r1, r4
    and     r2, r6, #1
    bl      game_log32              // 0x974490 (printf-style)
    b       out

not_found:
    adr     r0, fmt_missing
    mov     r1, r4
    bl      game_log32

out:
    add.w   sp, sp, #0x200
    pop     {r8}
    pop     {r4, r5, r6, r7, pc}

    .balign 4
.Lstore_got:
    .word   got_store_mgr32 - (.Lp_store + 4)
.Lsave_got:
    .word   got_save_mgr32 - (.Lp_save + 4)
fmt_grant:
    .asciz  "RETR0 preservation grant (32-bit): store product %d awarded=%d (no purchase)\n"
fmt_missing:
    .asciz  "RETR0 preservation grant (32-bit): store product %d not in static store\n"
fmt_pack_probe:
    .asciz  "RETR0 pack probe: product %d word0 %d word8 %d s0c [%s] s18 [%s]\n"
empty_str:
    .byte   0
    .balign 4
