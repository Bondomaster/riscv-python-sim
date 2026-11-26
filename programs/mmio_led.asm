# =============================================================================
# Chuong trinh 4: Dieu khien ngoai vi Memory-Mapped I/O (STM32 / ESP32 style)
# - Ghi ky tu ASCII ra UART Console tai dia chi 0x10000000
# - Tao hieu ung den LED duoi nhau (Knight Rider Chaser) tren 0x10000004
# =============================================================================

    .equ UART_TX,   0x10000000
    .equ GPIO_LEDS, 0x10000004

main:
    li   s0, UART_TX
    li   s1, GPIO_LEDS

    # 1. Xuat thong diep chao mung "RISC-V LED!\n" len man hinh UART
    addi t0, zero, 'R'
    sb   t0, 0(s0)
    addi t0, zero, 'I'
    sb   t0, 0(s0)
    addi t0, zero, 'S'
    sb   t0, 0(s0)
    addi t0, zero, 'C'
    sb   t0, 0(s0)
    addi t0, zero, '-'
    sb   t0, 0(s0)
    addi t0, zero, 'V'
    sb   t0, 0(s0)
    addi t0, zero, ' '
    sb   t0, 0(s0)
    addi t0, zero, 'L'
    sb   t0, 0(s0)
    addi t0, zero, 'E'
    sb   t0, 0(s0)
    addi t0, zero, 'D'
    sb   t0, 0(s0)
    addi t0, zero, '!'
    sb   t0, 0(s0)
    addi t0, zero, '\n'
    sb   t0, 0(s0)

    # 2. Quet sang 8 bong den LED tu phai sang trai (0x01 -> 0x80)
    li   t1, 1               # Mau bit ban dau: 0b00000001
    li   t2, 0x80            # Moc dung bit D7: 0b10000000

sweep_left:
    sb   t1, 0(s1)           # Cap nhat thanh ghi GPIO LED
    beq  t1, t2, sweep_right_init
    slli t1, t1, 1           # Dich sang trai 1 bong LED
    j    sweep_left

sweep_right_init:
    srli t1, t1, 1           # Bat dau lui tu D6 ve D0
    li   t3, 1

sweep_right:
    sb   t1, 0(s1)
    beq  t1, t3, finish_pattern
    srli t1, t1, 1
    j    sweep_right

finish_pattern:
    # Nhap nhay xen ke 0x55 -> 0xAA -> bat sang toan bo 8 bong 0xFF
    li   t4, 0x55
    sb   t4, 0(s1)
    li   t4, 0xAA
    sb   t4, 0(s1)
    li   a0, 0xFF
    sb   a0, 0(s1)

    ebreak
