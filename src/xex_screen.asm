; Standalone player display. The VBI copies these OS shadows into ANTIC/GTIA.
SDMCTL  = $022f
GPRIOR  = $026f
COLOR1  = $02c5
CHACT   = $02f3

xex_show_screen
    lda #0
    sta xex_clock_cycles
    sta xex_clock_cycles+1
    sta xex_clock_cycles+2
    lda #$10
    sta xex_clock_digits
    sta xex_clock_digits+1
    sta xex_clock_digits+2
    sta xex_clock_digits+4
    sta xex_clock_digits+5

; Swap our settings with the OS settings. A second swap restores the caller's display.
xex_restore_screen
    ldx #2
xex_swap_dma
    ldy SDMCTL,x
    lda xex_dma,x
    sta SDMCTL,x
    tya
    sta xex_dma,x
    dex
    bpl xex_swap_dma
    ldx #3
xex_swap_colors
    ldy COLOR1,x
    lda xex_colors,x
    sta COLOR1,x
    tya
    sta xex_colors,x
    dex
    bpl xex_swap_colors
    ldx #1
xex_swap_font
    ldy CHACT,x
    lda xex_font,x
    sta CHACT,x
    tya
    sta xex_font,x
    dex
    bpl xex_swap_font
    ldy GPRIOR
    lda xex_priority
    sta GPRIOR
    sty xex_priority
    rts

xex_dma
    .byte $22
    .word xex_display_list
xex_colors
    .byte $0e,$82,$00,$82
xex_font
    .byte $02,$e0
xex_priority
    .byte 0

xex_tick_clock
    clc
    lda xex_clock_cycles
    adc #<PAL_FRAME_CYCLES
    sta xex_clock_cycles
    lda xex_clock_cycles+1
    adc #>PAL_FRAME_CYCLES
    sta xex_clock_cycles+1
    lda xex_clock_cycles+2
    adc #0
    sta xex_clock_cycles+2
    cmp #(PAL_CLOCK_HZ >> 16)
    bcc xex_clock_done
    bne xex_second
    lda xex_clock_cycles+1
    cmp #>PAL_CLOCK_HZ
    bcc xex_clock_done
    bne xex_second
    lda xex_clock_cycles
    cmp #<PAL_CLOCK_HZ
    bcc xex_clock_done
xex_second
    sec
    lda xex_clock_cycles
    sbc #<PAL_CLOCK_HZ
    sta xex_clock_cycles
    lda xex_clock_cycles+1
    sbc #>PAL_CLOCK_HZ
    sta xex_clock_cycles+1
    lda xex_clock_cycles+2
    sbc #(PAL_CLOCK_HZ >> 16)
    sta xex_clock_cycles+2

    ; Increment screen-code digits directly, skipping the colon.
    ldx #5
xex_next_digit
    inc xex_clock_digits,x
    lda xex_clock_digits,x
    cmp xex_clock_limits,x
    bcc xex_clock_done
    lda #$10
    sta xex_clock_digits,x
    dex
    bmi xex_clock_done
    cpx #3
    bne xex_next_digit
    dex
    bpl xex_next_digit
xex_clock_done
    rts

xex_clock_cycles
    .byte 0,0,0
xex_clock_limits
    .byte $1a,$1a,$1a,0,$16,$1a
