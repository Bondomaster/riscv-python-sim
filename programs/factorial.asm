# =============================================================================
# Chuong trinh 2: Tinh giai thua de quy n! (n = 6 -> 6! = 720 = 0x2D0)
# Su dung Stack Pointer (sp), Return Address (ra) va Saved Register (s0)
# Ket hop thu tuc nhan shift-and-add thuan tap lenh co so RV32I
# =============================================================================

    .equ RESULT_ADDR, 0x00000100
    .equ UART_TX,     0x10000000

main:
    li   a0, 6               # Tinh 6! = 720
    call factorial           # Ket qua tra ve trong thanh ghi a0

    li   t0, RESULT_ADDR
    sw   a0, 0(t0)           # Luu 720 (0x000002D0) vao RAM[0x100]

    # Xuat "6!=720\n" ra UART Console
    li   t1, UART_TX
    addi t2, zero, '6'
    sb   t2, 0(t1)
    addi t2, zero, '!'
    sb   t2, 0(t1)
    addi t2, zero, '='
    sb   t2, 0(t1)
    addi t2, zero, '7'
    sb   t2, 0(t1)
    addi t2, zero, '2'
    sb   t2, 0(t1)
    addi t2, zero, '0'
    sb   t2, 0(t1)
    addi t2, zero, '\n'
    sb   t2, 0(t1)

    ebreak

# -----------------------------------------------------------------------------
# int factorial(int n) — De quy chuan ABI: cap phat khung ngan xep 16 byte
# -----------------------------------------------------------------------------
factorial:
    addi sp, sp, -16
    sw   ra, 12(sp)
    sw   s0, 8(sp)

    li   t0, 1
    ble  a0, t0, fact_base   # Neu n <= 1 -> tra ve 1

    mv   s0, a0              # Giữ n hiện tại trong thanh ghi bảo toàn s0
    addi a0, a0, -1          # Chuẩn bị đối số (n - 1)
    call factorial           # a0 = factorial(n - 1)

    mv   a1, s0              # a1 = n
    call mul_u32             # a0 = a0 * a1 (thuần RV32I dịch bit & cộng)
    j    fact_epilogue

fact_base:
    li   a0, 1

fact_epilogue:
    lw   s0, 8(sp)
    lw   ra, 12(sp)
    addi sp, sp, 16
    ret

# -----------------------------------------------------------------------------
# uint32 mul_u32(uint32 a0, uint32 a1) -> a0 = a0 * a1 (Shift-and-Add)
# -----------------------------------------------------------------------------
mul_u32:
    mv   t0, a0              # Multiplicand
    mv   t1, a1              # Multiplier
    li   a0, 0               # Accumulator = 0

mul_loop:
    beqz t1, mul_done
    andi t2, t1, 1
    beqz t2, mul_skip_add
    add  a0, a0, t0

mul_skip_add:
    slli t0, t0, 1
    srli t1, t1, 1
    j    mul_loop

mul_done:
    ret
