# =============================================================================
# Chuong trinh 1: Tinh day 12 so Fibonacci dau tien (F0..F11)
# Luu ket qua vao RAM tai dia chi 0x00000100..0x0000012C
# Ket thuc: a0 = F(10) = 55, a1 = F(11) = 89, LED hien thi 55 (0x37)
# =============================================================================

    .equ RAM_ARRAY, 0x00000100
    .equ UART_TX,   0x10000000
    .equ GPIO_LEDS, 0x10000004

main:
    li   s0, RAM_ARRAY       # Con tro mang ket qua trong RAM
    li   t0, 0               # F(0) = 0
    li   t1, 1               # F(1) = 1
    sw   t0, 0(s0)           # RAM[0x100] = 0
    sw   t1, 4(s0)           # RAM[0x104] = 1

    addi s1, s0, 8           # Dia chi ghi tiep theo (F2)
    li   t2, 2               # Bien dem i = 2
    li   t3, 12              # Tong so phan tu can tinh (F0..F11)

fib_loop:
    bge  t2, t3, fib_done    # Neu i >= 12 thi ket thuc vong lap
    add  t4, t0, t1          # F(i) = F(i-2) + F(i-1)
    sw   t4, 0(s1)           # Luu F(i) xuong RAM
    mv   t0, t1              # Cap nhat F(i-2) = F(i-1)
    mv   t1, t4              # Cap nhat F(i-1) = F(i)
    addi s1, s1, 4           # Tang con tro RAM them 4 byte
    addi t2, t2, 1           # i = i + 1
    j    fib_loop

fib_done:
    lw   a0, 40(s0)          # a0 = F(10) = 55
    lw   a1, 44(s0)          # a1 = F(11) = 89

    # Xuat F(10) = 55 (0x37) len day 8 bong den LED MMIO
    li   t5, GPIO_LEDS
    sb   a0, 0(t5)

    # In thong bao "F10=55\n" ra man hinh UART Console
    li   t6, UART_TX
    addi t0, zero, 'F'
    sb   t0, 0(t6)
    addi t0, zero, '1'
    sb   t0, 0(t6)
    addi t0, zero, '0'
    sb   t0, 0(t6)
    addi t0, zero, '='
    sb   t0, 0(t6)
    addi t0, zero, '5'
    sb   t0, 0(t6)
    sb   t0, 0(t6)
    addi t0, zero, '\n'
    sb   t0, 0(t6)

    ebreak
