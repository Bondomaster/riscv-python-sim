# =============================================================================
# Chuong trinh 3: Sap xep mang 8 so nguyen co dau tren RAM bang Bubble Sort
# Mang ban dau tai 0x00000100: [42, -7, 19, 0, -25, 88, 3, 19]
# Mang sau khi sap xep       : [-25, -7, 0, 3, 19, 19, 42, 88]
# =============================================================================

    .equ ARRAY_BASE, 0x00000100
    .equ ARRAY_LEN,  8
    .equ UART_TX,    0x10000000

main:
    li   s0, ARRAY_BASE

    # Khoi tao mang 8 phan tu co ca so duong, so 0 va so am bu 2
    li   t0, 42
    sw   t0, 0(s0)
    li   t0, -7
    sw   t0, 4(s0)
    li   t0, 19
    sw   t0, 8(s0)
    li   t0, 0
    sw   t0, 12(s0)
    li   t0, -25
    sw   t0, 16(s0)
    li   t0, 88
    sw   t0, 20(s0)
    li   t0, 3
    sw   t0, 24(s0)
    li   t0, 19
    sw   t0, 28(s0)

    li   s1, ARRAY_LEN
    addi s1, s1, -1          # outer_bound = n - 1 = 7

outer_loop:
    blez s1, sort_finished   # Neu outer_bound <= 0 -> mang da sap xep xong
    li   t1, 0               # j = 0
    mv   t2, s0              # ptr = &arr[0]
    li   t6, 0               # swapped = 0 (co toi uu dung som)

inner_loop:
    bge  t1, s1, next_pass
    lw   t3, 0(t2)           # a = arr[j]
    lw   t4, 4(t2)           # b = arr[j + 1]
    ble  t3, t4, no_swap     # Neu a <= b (so sanh co dau) -> giu nguyen

    # Hoan doi arr[j] va arr[j + 1] truc tiep tren RAM Little-Endian
    sw   t4, 0(t2)
    sw   t3, 4(t2)
    li   t6, 1               # Danh dau co hoan doi

no_swap:
    addi t2, t2, 4
    addi t1, t1, 1
    j    inner_loop

next_pass:
    beqz t6, sort_finished   # Neu ca luot khong co hoan doi -> dung som
    addi s1, s1, -1
    j    outer_loop

sort_finished:
    lw   a0, 0(s0)           # Phan tu nho nhat: a0 = -25
    lw   a1, 28(s0)          # Phan tu lon nhat: a1 = 88

    # In "SORT OK\n" ra UART Console
    li   t5, UART_TX
    addi t0, zero, 'S'
    sb   t0, 0(t5)
    addi t0, zero, 'O'
    sb   t0, 0(t5)
    addi t0, zero, 'R'
    sb   t0, 0(t5)
    addi t0, zero, 'T'
    sb   t0, 0(t5)
    addi t0, zero, ' '
    sb   t0, 0(t5)
    addi t0, zero, 'O'
    sb   t0, 0(t5)
    addi t0, zero, 'K'
    sb   t0, 0(t5)
    addi t0, zero, '\n'
    sb   t0, 0(t5)

    ebreak
