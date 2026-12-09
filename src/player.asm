; DMSC's 16-bit-match LZSS decoder (2020), used under the MIT license.
; The license text accompanies generated copies of this source.
;
; Define ZP_BASE (24 bytes) and BUF (9 aligned pages) in the caller.
; Place this include in writable RAM. Reserve BUF separately.
; music_init selects segment A = 0 (intro) or A = 1 (loop).
; music_play emits one frame, including the first after music_init.
; Both routines clobber A/X/Y. music_ended becomes nonzero on the last frame.

    .error ZP_BASE<0
    .error ZP_BASE+23>$ff
    .error [BUF&$ff]<>0

music_copy  = ZP_BASE
music_pos   = ZP_BASE + 9
music_bufp  = ZP_BASE + 18
music_cur   = ZP_BASE + 20
music_chans = ZP_BASE + 21
music_bits  = ZP_BASE + 22
music_mask  = ZP_BASE + 23

music_init
    cmp #1
    beq mi_loop
    lda #<INTRO_DATA
    sta music_ptr
    lda #>INTRO_DATA
    sta music_ptr+1
    lda #<INTRO_FRAMES
    ldx #>INTRO_FRAMES
    jmp mi_count
mi_loop
    lda #<LOOP_DATA
    sta music_ptr
    lda #>LOOP_DATA
    sta music_ptr+1
    lda #<LOOP_FRAMES
    ldx #>LOOP_FRAMES
mi_count
    sta music_left
    stx music_left+1
    cpx #0
    bne mi_ready
    cmp #0
    bne mi_ready
    lda #1
    sta music_ended
    rts
mi_ready
    lda #0
    sta music_ended
    sta music_bufp
    sta music_cur
    lda #1
    sta music_first
    sta music_bits
    lda #3
    sta $d20f
    .if MUSIC_STEREO
    sta $d21f
    .endif
    rts

music_play
    lda music_ended
    bne mp_done
    lda music_first
    beq mp_decode
    dec music_first
    jsr music_start
    jmp mp_count
mp_decode
    jsr music_decode
mp_count
    lda music_left
    bne mp_low
    dec music_left+1
mp_low
    dec music_left
    lda music_left
    ora music_left+1
    bne mp_done
    inc music_ended
mp_done
    rts

.proc music_get
    lda $ffff
    inc music_ptr
    bne done
    inc music_ptr+1
done
    rts
.endp
music_ptr = music_get + 1

.proc music_start
    jsr music_get
    sta music_mask
    lda #>BUF
    sta music_bufp+1
    ldx #8
    ldy #255
first
    jsr music_get
    sta $d200,x
    .if MUSIC_STEREO
    sta $d210,x
    .endif
    sta (music_bufp),y
    lda #0
    sta music_copy,x
    inc music_bufp+1
    dex
    bpl first
    rts
.endp

.proc music_decode
    lda #>BUF
    sta music_bufp+1
    lda music_mask
    sta music_chans
    ldx #8
channel
    lsr music_chans
    bcs skip
    lda music_copy,x
    bne copy_byte
    lsr music_bits
    bne have_bit
    jsr music_get
    ror
    sta music_bits
have_bit
    jsr music_get
    bcs store
    sta music_pos,x
    jsr music_get
    sta music_copy,x
copy_byte
    dec music_copy,x
    inc music_pos,x
    ldy music_pos,x
    lda (music_bufp),y
store
    ldy music_cur
    sta $d200,x
    .if MUSIC_STEREO
    sta $d210,x
    .endif
    sta (music_bufp),y
skip
    inc music_bufp+1
    dex
    bpl channel
    inc music_cur
    rts
.endp

music_ended .byte 1
music_first .byte 0
music_left  .word 0
