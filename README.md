# Bộ Giả Lập Kiến Trúc Máy Tính RISC-V RV32I (`riscv-python-sim`)

> **Golden Reference Model + Two-Pass Assembler + Visual Tkinter EDA + Pyodide WebAssembly Datapath**
> Hiện thực hóa chuẩn tập lệnh cơ sở **RISC-V 32-bit Integer (RV32I)** bằng **100% thư viện chuẩn Python 3** (`typing`, `dataclasses`, `struct`, `re`, `pathlib`, `argparse`, `tkinter`, `unittest`) — không phụ thuộc bất kỳ gói cài đặt bên thứ ba nào.
>
> **Live Web EDA Demo (GitHub Pages / Pyodide WASM):** https://bondomaster.github.io/riscv-python-sim/

---

## 1. Kiến trúc hệ thống & Cấu trúc thư mục

Dự án tuân thủ nguyên tắc tách biệt hoàn toàn giữa **Tập lệnh (ISA)**, **Phần cứng ảo hóa (Core Datapath)**, **Trình biên dịch hợp ngữ 2 lượt (Assembler)**, **Giao diện gỡ lỗi trực quan (GUI)** và **Kiểm thử tự động (Tests)**:

```mermaid
flowchart LR
    ASM[".asm Source"] --> LEX["Lexer\n(src/assembler/lexer.py)"]
    LEX --> PASS["Two-Pass Assembler\n(Symbol Table + Bit Packing)"]
    PASS --> HEX[".hex / .bin Image"]
    PASS --> RAM["64 KiB Little-Endian RAM\n+ MMIO Bus (src/core/memory.py)"]
    RAM <--> CPU["RV32I Single-Cycle CPU\nFetch - Decode - Execute"]
    CPU <--> REG["32x32-bit Register File\n(x0 Hardwired to 0)"]
    CPU --> ALU["32-bit Two's-Complement ALU"]
    RAM --> MMIO["Virtual UART (0x10000000)\n& 8-LED GPIO (0x10000004)"]
    CPU -. "Step / Breakpoint / Perf" .-> GUI["Tkinter 3-Column Visual Debugger"]
```

```text
riscv-python-sim/
├── README.md                 # Tài liệu kiến trúc, bảng tập lệnh RV32I & hướng dẫn sử dụng
├── main.py                   # Điểm chạy chính (hỗ trợ cả CLI chấm tự động & GUI tkinter)
├── src/
│   ├── isa/
│   │   ├── constants.py      # Opcode 7-bit, funct3, funct7, ánh xạ 32 thanh ghi ABI
│   │   └── decoder.py        # Tách bit 6 định dạng R/I/S/B/U/J & mở rộng dấu bù 2 (Sign-Extend)
│   ├── core/
│   │   ├── regfile.py        # 32 thanh ghi 32-bit (x0 cứng bằng 0, theo dõi thanh ghi vừa ghi)
│   │   ├── alu.py            # Khối tính toán số học, logic, so sánh có dấu/không dấu, SRL vs SRA
│   │   ├── memory.py         # RAM 64KB Little-Endian (struct <I, <H, <B) + kiểm tra lệch địa chỉ + MMIO
│   │   └── cpu.py            # Chu trình Fetch - Decode - Execute, Breakpoint & Performance Counters
│   ├── assembler/
│   │   ├── lexer.py          # Xóa comment (#, //), tách nhãn nhảy (Label) và toán hạng
│   │   └── assembler.py      # Quét 2 lượt (Two-Pass), mở rộng Pseudo-instructions & xuất .hex/.bin
│   └── gui/
│       └── debugger_app.py   # Giao diện gỡ lỗi 3 cột tkinter + đèn LED Canvas + UART Console
├── programs/
│   ├── fibonacci.asm         # Tính 12 số Fibonacci đầu tiên lưu vào RAM + xuất UART & LED
│   ├── factorial.asm         # Đệ quy tính 6! = 720 dùng Stack Pointer (sp) & thanh ghi trả về (ra)
│   ├── bubble_sort.asm       # Sắp xếp mảng 8 số nguyên có dấu trên RAM bằng Bubble Sort
│   └── mmio_led.asm          # Hiệu ứng đèn LED chạy (Knight Rider) & xuất chuỗi ASCII qua MMIO
└── tests/
    ├── test_alu.py           # Kiểm thử tràn số bù 2, SLT vs SLTU, SRL vs SRA, sign_extend
    ├── test_assembler.py     # Kiểm thử Lexer, nhãn nhảy tiến/lùi, Pseudo-instructions & xuất .hex
    └── test_cpu_rv32i.py     # Kiểm thử toàn bộ lệnh RV32I, Misaligned Trap, MMIO & 4 chương trình mẫu
```

---

## 2. Bản đồ bộ nhớ (Memory Map & MMIO)

| Dải địa chỉ | Kích thước | Mô tả phần cứng ảo hóa |
|---|---|---|
| `0x00000000 - 0x0000FFFF` | `64 KiB` | Bộ nhớ RAM chính (Little-Endian). Mặc định code nạp tại `0x00000000`, dữ liệu mẫu tại `0x00000100`, đỉnh ngăn xếp `sp (x2)` khởi tạo tại `0x00010000`. |
| `0x10000000` *(alias `0xFFFF0000`)* | `1 / 4 Byte` | **MMIO UART TX Data**: Ghi byte ASCII vào địa chỉ này sẽ in ký tự ra bộ đệm UART. |
| `0x10000004` *(alias `0xFFFF0004`)* | `1 / 4 Byte` | **MMIO 8-LED GPIO Output**: 8 bit thấp (`D7..D0`) bật/tắt trực tiếp dãy 8 bóng đèn LED tròn trên bản vẽ vi mạch. |
| `0x10000008` *(alias `0xFFFF0008`)* | `1 / 4 Byte` | **MMIO 8-DIP Switches Input**: Đọc trạng thái 8 công tắc gạt vật lý (`SW7..SW0`) người dùng click trực tiếp trên mạch. |

---

## 3. Tập lệnh RV32I & Lệnh giả (Pseudo-Instructions) được hỗ trợ

### 3.1. Tập lệnh cơ sở RV32I (40 lệnh chuẩn)

| Định dạng | Nhóm chức năng | Các lệnh hỗ trợ |
|---|---|---|
| **R-Type** (`0110011`) | ALU Thanh ghi - Thanh ghi | `add`, `sub`, `sll`, `slt`, `sltu`, `xor`, `srl`, `sra`, `or`, `and` |
| **I-Type** (`0010011`) | ALU Hằng số tức thời | `addi`, `slti`, `sltiu`, `xori`, `ori`, `andi`, `slli`, `srli`, `srai` |
| **I-Type** (`0000011`) | Đọc bộ nhớ (Load) | `lb`, `lh`, `lw`, `lbu`, `lhu` *(kiểm tra tự nhiên căn biên 2/4 byte)* |
| **S-Type** (`0100011`) | Ghi bộ nhớ (Store) | `sb`, `sh`, `sw` *(chuẩn Little-Endian qua `struct.pack_into`)* |
| **B-Type** (`1100011`) | Rẽ nhánh có điều kiện | `beq`, `bne`, `blt`, `bge`, `bltu`, `bgeu` |
| **U-Type** (`0110111`, `0010111`) | Nạp 20 bit cao | `lui`, `auipc` |
| **J / I-Type** (`1101111`, `1100111`) | Nhảy không điều kiện | `jal`, `jalr` *(xóa LSB về 0 và bảo toàn khi `rd == rs1`)* |
| **System / Fence** | Hệ thống & Đồng bộ | `ecall` *(hỗ trợ in số/ký tự/chuỗi & thoát)*, `ebreak`, `fence` |

### 3.2. Các lệnh giả (Pseudo-instructions) trong Assembler
- Thao tác thanh ghi: `nop`, `mv rd, rs`, `not rd, rs`, `neg rd, rs`, `seqz rd, rs`, `snez rd, rs`, `sltz rd, rs`, `sgtz rd, rs`
- Nạp hằng số 32-bit & địa chỉ nhãn: `li rd, imm32` *(tự động tối ưu thành 1 lệnh `addi`/`lui` hoặc 2 lệnh `lui + addi` có bù bit dấu bit 11)*, `la rd, label`
- Nhảy & Gọi hàm: `j label`, `call label`, `ret`, `jr rs`, `jal label`, `jalr rs`
- Nhánh mở rộng: `beqz`, `bnez`, `blez`, `bgez`, `bltz`, `bgtz`, `bgt`, `ble`, `bgtu`, `bleu`
- Chỉ thị dữ liệu/hằng: `.equ NAME, VAL`, `.word VAL`, `.text`, `.globl`

---

## 4. Các điểm kỹ thuật trọng tâm (Phục vụ báo cáo & vấn đáp)

1. **Xử lý tràn số 32-bit & Mở rộng dấu bù 2 (Sign-Extension) trong Python**:
   Số nguyên `int` trong Python có độ dài bit vô hạn nên không tự tràn ở biên 32-bit như phần cứng Verilog/C. Mọi phép tính đều đi qua mặt nạ `& 0xFFFFFFFF` và hàm mở rộng dấu tổng quát `(masked ^ sign_bit) - sign_bit` cho hằng số 8/12/13/16/21-bit.
2. **Sự khác biệt giữa `SRL` và `SRA`**:
   - `SRL` dịch phải trên giá trị không dấu `[0, 2^32 - 1]` nên tự chèn bit `0` vào bên trái.
   - `SRA` chuyển giá trị về bù 2 có dấu `[-2^31, 2^31 - 1]` trước khi dịch `>> shamt` rồi ép lại mặt nạ 32-bit, bảo toàn chính xác bit dấu `inst[31]`.
3. **Bắt lỗi truy cập lệch biên (Misaligned Memory Access Trap)**:
   Mọi thao tác `LH`/`LHU`/`SH` tại địa chỉ lẻ hoặc `LW`/`SW`/Fetch lệnh tại địa chỉ không chia hết cho 4 đều phát sinh ngoại lệ phần cứng `MisalignedAccessError` giống đặc tả gốc RISC-V.

---

## 5. Hướng dẫn chạy chương trình

### 5.1. Mở giao diện Interactive IC Datapath EDA Simulator (`tkinter` Dark Theme `#1E1E1E`)
```bash
cd d:\msrv\riscv-python-sim

# Khởi động trình mô phỏng sơ đồ vi mạch trực quan (Vivado Dark Style)
python main.py
python main.py --gui programs/bubble_sort.asm
```
**Tính năng tương tác trực tiếp trên bản vẽ vi mạch (IC Datapath):**
- **Hiệu ứng dòng điện thời gian thực**: Dây dẫn (Bus) đang mang tín hiệu hoạt động tự động sáng màu **xanh neon (`#00FF88`)** kèm nhãn giá trị Hex; dây nghỉ chuyển về xám tối (`#3A3A3A`). Các đường điều khiển nét đứt (`PCSrc`, `RegWrite`, `ALUSrc`, `MemRead`, `MemWrite`, `MemToReg`, `Branch`) đổi màu theo bit `0 / 1`.
- **Kéo thả & Phóng to/Thu nhỏ**: Giữ chuột kéo để **Pan** di chuyển bản mạch; lăn con lăn chuột để **Scroll Zoom** (`0.5x` - `2.4x`); bấm `Fit Circuit` để căn chỉnh về mặc định.
- **Đầu dò tín hiệu (Signal Probe Tooltip & Block Inspector)**: Rê chuột lên bất kỳ dây dẫn hoặc khối phần cứng (`PC`, `IMEM`, `Control Unit`, `Register File`, `ImmGen`, `ALU` hình thang vát chữ V, `DMEM`, `MUX`) để xem chi tiết **Hex / Signed Decimal / Binary 32-bit**; click vào khối để ghim bảng chân tín hiệu.
- **Ngoại vi phần cứng trực tiếp**: Click gạt **8 công tắc DIP (`0x10000008`)** ngay góc dưới bản vẽ để bơm dữ liệu đầu vào cho lệnh `LW`, và quan sát **8 đèn LED (`0x10000004`)** sáng/tắt theo lệnh `SW`.
- **Breakpoints & Live-Edit Thanh ghi**: Click vào **cột số dòng** bên trái khung code để bật/tắt chấm đỏ Breakpoint (`●`); **nhấp đúp** vào bất kỳ thanh ghi `x1..x31` bên cột phải để sửa nóng giá trị ngay khi đang gỡ lỗi; điều chỉnh thanh trượt tần số Clock từ **`0.5 Hz` đến `20 Hz`**.

### 5.2. Chạy bằng dòng lệnh (CLI & Chấm điểm tự động)
```bash
# Chạy từng bài hợp ngữ mẫu và xem báo cáo Performance Counters
python main.py programs/fibonacci.asm --dump-ram 0x100:12
python main.py programs/factorial.asm --dump-ram 0x100:1
python main.py programs/bubble_sort.asm --dump-ram 0x100:8
python main.py programs/mmio_led.asm

# Bật chế độ in vết từng chu kỳ lệnh (--trace) và xuất file .hex nạp Vivado/ModelSim
python main.py programs/fibonacci.asm --trace --export-hex fibonacci.hex

# Xuất kết quả định dạng JSON phục vụ script chấm tự động
python main.py programs/factorial.asm --json
```

### 5.3. Chạy phiên bản Web EDA Frontend (Pyodide WebAssembly — GitHub Pages)
Dự án tích hợp sẵn giao diện Web EDA 3 cột (`index.html`, `style.css`, `app.js`, `riscv_bridge.py`, `.nojekyll`) chạy hoàn toàn trên trình duyệt qua **Pyodide v0.26.2 (WebAssembly)** — không cần backend server và không cần bước build `npm`:

```bash
cd d:\msrv\riscv-python-sim

# Chạy máy chủ tĩnh cục bộ để kiểm thử trước khi đẩy lên GitHub Pages
python -m http.server 8000
# Mở trình duyệt tại: http://localhost:8000
```
- **Triển khai GitHub Pages**: Đẩy toàn bộ nhánh `main` lên GitHub và bật **Settings -> Pages -> Deploy from a branch (`main` / `/root`)**. Các đường dẫn tương đối (`./src/...`, `./riscv_bridge.py`) và file `.nojekyll` đảm bảo trang hoạt động ngay trên `https://<user>.github.io/<repo>/`.

### 5.4. Chạy bộ kiểm thử tự động (`unittest`)
```bash
python -m unittest discover -s tests -v
```
