"""3-Column Tkinter Visual Debugger for the RV32I Golden Reference Simulator.

Layout:
  - Column 1 (Left)  : Assembly Editor with active PC line highlight + Disassembly/Breakpoint table
  - Column 2 (Center): 32 Architectural Registers (Hex / Signed / Unsigned + yellow write highlight)
  - Column 3 (Right) : 8-LED GPIO Canvas (0x10000004), UART Console (0x10000000), and RAM Inspector
  - Bottom Bar       : Cycle & Instruction-Mix Performance Counters
"""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from src.assembler.assembler import AssembledProgram, Assembler
from src.assembler.lexer import AssemblerSyntaxError
from src.core.cpu import CPU
from src.core.memory import MemoryAccessError
from src.isa.constants import ABI_NAMES, ABI_ROLES
from src.isa.decoder import decode, to_signed32


DEFAULT_STARTER_ASM = """\
# Demo nhanh RV32I: In chuoi "Hi!" ra UART (0x10000000) va bat den LED (0x10000004)
li t0, 0x10000000       # Dia chi MMIO UART TX
li t1, 0x10000004       # Dia chi MMIO 8-LED GPIO

addi a0, zero, 'H'
sb a0, 0(t0)
addi a0, zero, 'i'
sb a0, 0(t0)
addi a0, zero, '!'
sb a0, 0(t0)
addi a0, zero, '\\n'
sb a0, 0(t0)

li a1, 0b10100101       # Bat xen ke 8 bong den LED
sb a1, 0(t1)
ebreak
"""


class RiscVDebuggerApp:
    """Interactive Tkinter GUI Debugger for RV32I assembly programs."""

    def __init__(self, root: tk.Tk, initial_file: Path | None = None) -> None:
        self.root = root
        self.root.title("RISC-V RV32I Visual Debugger & Golden Reference Simulator")
        self.root.geometry("1420x860")
        self.root.minsize(1160, 700)

        self.assembler = Assembler()
        self.cpu = CPU()
        self.cpu.memory.on_uart_tx = self._on_uart_char
        self.cpu.memory.on_leds_change = self._on_leds_update

        self.assembled: AssembledProgram | None = None
        self.running_job: str | None = None
        self.reg_format_var = tk.StringVar(value="Hex")
        self.ram_base_var = tk.StringVar(value="0x00000000")
        self.speed_ms_var = tk.IntVar(value=40)
        self.status_var = tk.StringVar(value="Status: Ready — Click 'Assemble' to load code")
        self.perf_var = tk.StringVar(
            value="Cycles: 0 | ALU: 0 (0.0%) | Mem: 0 (0.0%) | Branch/Jump: 0 (0.0%)"
        )

        self.programs_dir = Path(__file__).resolve().parents[2] / "programs"
        self.led_ovals: list[int] = []
        self.led_hex_label: ttk.Label | None = None

        self._configure_styles()
        self._build_toolbar()
        self._build_three_columns()
        self._build_statusbar()
        self._bind_shortcuts()

        if initial_file and initial_file.exists():
            self._load_file_into_editor(initial_file)
        else:
            sample_default = self.programs_dir / "mmio_led.asm"
            if sample_default.exists():
                self._load_file_into_editor(sample_default)
            else:
                self.editor.insert("1.0", DEFAULT_STARTER_ASM)

        self.assemble_code()

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Treeview", rowheight=23, font=("Consolas", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))
        style.configure("Toolbar.TButton", padding=(10, 5), font=("Segoe UI", 9, "bold"))
        style.configure("PC.TLabel", font=("Consolas", 11, "bold"), foreground="#0369a1")

    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(bar, text="Open .asm", command=self.open_file_dialog).pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Export .hex", command=self.export_hex_dialog).pack(side=tk.LEFT, padx=3)

        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)

        ttk.Label(bar, text="Sample:").pack(side=tk.LEFT, padx=(0, 4))
        sample_names = sorted(p.name for p in self.programs_dir.glob("*.asm")) if self.programs_dir.exists() else []
        self.sample_combo = ttk.Combobox(bar, values=sample_names, state="readonly", width=18)
        self.sample_combo.pack(side=tk.LEFT, padx=3)
        self.sample_combo.bind("<<ComboboxSelected>>", self._on_sample_selected)

        ttk.Separator(bar, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=8)

        ttk.Button(bar, text="Assemble (Ctrl+B)", style="Toolbar.TButton", command=self.assemble_code).pack(
            side=tk.LEFT, padx=3
        )
        ttk.Button(bar, text="Step (F10)", style="Toolbar.TButton", command=self.step_once).pack(
            side=tk.LEFT, padx=3
        )
        self.run_btn = ttk.Button(
            bar, text="Run (F5)", style="Toolbar.TButton", command=self.toggle_run
        )
        self.run_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(bar, text="Reset (Ctrl+R)", style="Toolbar.TButton", command=self.reset_cpu).pack(
            side=tk.LEFT, padx=3
        )
        ttk.Button(bar, text="Breakpoint (F9)", command=self.toggle_breakpoint_at_cursor).pack(
            side=tk.LEFT, padx=6
        )

        ttk.Label(bar, text="Step Delay (ms):").pack(side=tk.LEFT, padx=(10, 3))
        speed_spin = ttk.Spinbox(bar, from_=1, to=500, textvariable=self.speed_ms_var, width=5)
        speed_spin.pack(side=tk.LEFT)

        self.pc_banner = ttk.Label(bar, text="PC: 0x00000000", style="PC.TLabel")
        self.pc_banner.pack(side=tk.RIGHT, padx=8)

    def _build_three_columns(self) -> None:
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=4)

        # --- Column 1: Assembly Editor + Disassembly / Breakpoints -----------
        col1 = ttk.Frame(paned, padding=4)
        paned.add(col1, weight=3)

        ttk.Label(
            col1,
            text="1. Assembly Source (Yellow/Cyan = Active PC, Red = Breakpoint)",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 3))

        editor_frame = ttk.Frame(col1)
        editor_frame.pack(fill=tk.BOTH, expand=True)

        self.editor = tk.Text(
            editor_frame,
            wrap=tk.NONE,
            font=("Consolas", 10),
            undo=True,
            background="#0f172a",
            foreground="#e2e8f0",
            insertbackground="#38bdf8",
            padx=8,
            pady=6,
            height=18,
        )
        ed_scroll_y = ttk.Scrollbar(editor_frame, orient=tk.VERTICAL, command=self.editor.yview)
        self.editor.configure(yscrollcommand=ed_scroll_y.set)
        self.editor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ed_scroll_y.pack(side=tk.RIGHT, fill=tk.Y)

        self.editor.tag_configure("pc_line", background="#1d4ed8", foreground="#ffffff")
        self.editor.tag_configure("bp_line", background="#7f1d1d", foreground="#fecaca")

        ttk.Label(
            col1,
            text="Assembled Machine Code (Double-click row to toggle Breakpoint)",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(6, 2))

        dis_frame = ttk.Frame(col1)
        dis_frame.pack(fill=tk.BOTH, expand=True)

        self.disasm_tree = ttk.Treeview(
            dis_frame,
            columns=("bp", "pc", "hex", "asm"),
            show="headings",
            height=10,
        )
        self.disasm_tree.heading("bp", text="BP")
        self.disasm_tree.heading("pc", text="PC")
        self.disasm_tree.heading("hex", text="Machine Hex")
        self.disasm_tree.heading("asm", text="Decoded RV32I")
        self.disasm_tree.column("bp", width=36, anchor=tk.CENTER, stretch=False)
        self.disasm_tree.column("pc", width=92, anchor=tk.CENTER, stretch=False)
        self.disasm_tree.column("hex", width=96, anchor=tk.CENTER, stretch=False)
        self.disasm_tree.column("asm", width=210, anchor=tk.W)
        self.disasm_tree.tag_configure("active_pc", background="#bae6fd")
        self.disasm_tree.tag_configure("has_bp", foreground="#dc2626")
        self.disasm_tree.bind("<Double-1>", self._on_disasm_double_click)

        dis_scroll = ttk.Scrollbar(dis_frame, orient=tk.VERTICAL, command=self.disasm_tree.yview)
        self.disasm_tree.configure(yscrollcommand=dis_scroll.set)
        self.disasm_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        dis_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # --- Column 2: 32 Architectural Registers ----------------------------
        col2 = ttk.Frame(paned, padding=4)
        paned.add(col2, weight=3)

        reg_hdr = ttk.Frame(col2)
        reg_hdr.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(reg_hdr, text="2. 32 RV32I Registers", font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT
        )
        for fmt in ("Unsigned", "Signed", "Hex"):
            ttk.Radiobutton(
                reg_hdr,
                text=fmt,
                value=fmt,
                variable=self.reg_format_var,
                command=self._refresh_registers,
            ).pack(side=tk.RIGHT, padx=4)

        reg_frame = ttk.Frame(col2)
        reg_frame.pack(fill=tk.BOTH, expand=True)

        self.reg_tree = ttk.Treeview(
            reg_frame,
            columns=("reg", "abi", "val", "role"),
            show="headings",
            height=32,
        )
        self.reg_tree.heading("reg", text="Reg")
        self.reg_tree.heading("abi", text="ABI")
        self.reg_tree.heading("val", text="Value")
        self.reg_tree.heading("role", text="Role")
        self.reg_tree.column("reg", width=48, anchor=tk.CENTER, stretch=False)
        self.reg_tree.column("abi", width=56, anchor=tk.CENTER, stretch=False)
        self.reg_tree.column("val", width=118, anchor=tk.E, stretch=False)
        self.reg_tree.column("role", width=150, anchor=tk.W)
        self.reg_tree.tag_configure("modified", background="#fef08a", foreground="#713f12")

        reg_scroll = ttk.Scrollbar(reg_frame, orient=tk.VERTICAL, command=self.reg_tree.yview)
        self.reg_tree.configure(yscrollcommand=reg_scroll.set)
        self.reg_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        reg_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        for idx in range(32):
            self.reg_tree.insert(
                "",
                tk.END,
                iid=f"x{idx}",
                values=(f"x{idx}", ABI_NAMES[idx], "0x00000000", ABI_ROLES[idx]),
            )

        # --- Column 3: MMIO LEDs + UART Console + RAM Viewer -----------------
        col3 = ttk.Frame(paned, padding=4)
        paned.add(col3, weight=3)

        # 3a. 8-Bit LED GPIO Strip
        led_box = ttk.LabelFrame(col3, text="MMIO 8-LED GPIO (0x10000004 / 0xFFFF0004)", padding=6)
        led_box.pack(fill=tk.X, pady=(0, 6))

        self.led_canvas = tk.Canvas(led_box, height=56, background="#111827", highlightthickness=0)
        self.led_canvas.pack(fill=tk.X)
        self.led_ovals.clear()
        for bit in range(7, -1, -1):
            pos = 7 - bit
            x0 = 18 + pos * 46
            y0 = 10
            oval = self.led_canvas.create_oval(
                x0, y0, x0 + 26, y0 + 26, fill="#334155", outline="#64748b", width=2
            )
            self.led_canvas.create_text(
                x0 + 13, y0 + 38, text=f"D{bit}", fill="#94a3b8", font=("Consolas", 8, "bold")
            )
            self.led_ovals.append(oval)

        self.led_hex_label = ttk.Label(
            led_box, text="GPIO State: 0x00 (0b00000000)", font=("Consolas", 9, "bold")
        )
        self.led_hex_label.pack(anchor=tk.W, pady=(4, 0))

        # 3b. UART Console
        uart_box = ttk.LabelFrame(col3, text="MMIO Virtual UART Console (0x10000000 / 0xFFFF0000)", padding=6)
        uart_box.pack(fill=tk.X, pady=(0, 6))

        self.uart_text = tk.Text(
            uart_box,
            height=6,
            font=("Consolas", 10),
            background="#020617",
            foreground="#4ade80",
            state=tk.DISABLED,
            padx=6,
            pady=4,
        )
        self.uart_text.pack(fill=tk.X)

        # 3c. RAM Inspector
        ram_hdr = ttk.Frame(col3)
        ram_hdr.pack(fill=tk.X, pady=(2, 2))
        ttk.Label(ram_hdr, text="3. Little-Endian RAM (64 KiB)", font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT
        )
        ttk.Button(ram_hdr, text="Go", width=4, command=self._refresh_ram).pack(side=tk.RIGHT, padx=2)
        ram_combo = ttk.Combobox(
            ram_hdr,
            textvariable=self.ram_base_var,
            values=("0x00000000", "0x00000100", "0x00000200", "0x0000FFC0"),
            width=12,
        )
        ram_combo.pack(side=tk.RIGHT, padx=2)
        ram_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_ram())
        ttk.Label(ram_hdr, text="Base:").pack(side=tk.RIGHT)

        ram_frame = ttk.Frame(col3)
        ram_frame.pack(fill=tk.BOTH, expand=True)

        self.ram_tree = ttk.Treeview(
            ram_frame,
            columns=("addr", "hex", "signed", "ascii"),
            show="headings",
            height=14,
        )
        self.ram_tree.heading("addr", text="Address")
        self.ram_tree.heading("hex", text="Word (Hex)")
        self.ram_tree.heading("signed", text="Signed Int")
        self.ram_tree.heading("ascii", text="ASCII")
        self.ram_tree.column("addr", width=94, anchor=tk.CENTER, stretch=False)
        self.ram_tree.column("hex", width=98, anchor=tk.CENTER, stretch=False)
        self.ram_tree.column("signed", width=98, anchor=tk.E, stretch=False)
        self.ram_tree.column("ascii", width=66, anchor=tk.CENTER)

        ram_scroll = ttk.Scrollbar(ram_frame, orient=tk.VERTICAL, command=self.ram_tree.yview)
        self.ram_tree.configure(yscrollcommand=ram_scroll.set)
        self.ram_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ram_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_statusbar(self) -> None:
        footer = ttk.Frame(self.root, padding=(10, 5), relief=tk.GROOVE)
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(footer, textvariable=self.status_var, font=("Segoe UI", 9, "bold")).pack(
            side=tk.LEFT
        )
        ttk.Label(footer, textvariable=self.perf_var, font=("Consolas", 9)).pack(side=tk.RIGHT)

    def _bind_shortcuts(self) -> None:
        self.root.bind("<F10>", lambda _e: self.step_once())
        self.root.bind("<F5>", lambda _e: self.toggle_run())
        self.root.bind("<F9>", lambda _e: self.toggle_breakpoint_at_cursor())
        self.root.bind("<Control-b>", lambda _e: self.assemble_code())
        self.root.bind("<Control-r>", lambda _e: self.reset_cpu())

    # --- File & Sample Loading -----------------------------------------------

    def _load_file_into_editor(self, path: Path) -> None:
        self.editor.delete("1.0", tk.END)
        self.editor.insert("1.0", path.read_text(encoding="utf-8"))
        if path.parent == self.programs_dir:
            self.sample_combo.set(path.name)

    def _on_sample_selected(self, _event: object) -> None:
        chosen = self.sample_combo.get()
        path = self.programs_dir / chosen
        if path.exists():
            self._stop_running_loop()
            self._load_file_into_editor(path)
            self.assemble_code()

    def open_file_dialog(self) -> None:
        file_path = filedialog.askopenfilename(
            initialdir=str(self.programs_dir),
            title="Open RV32I Assembly File",
            filetypes=[("RISC-V Assembly", "*.asm *.s"), ("All Files", "*.*")],
        )
        if file_path:
            self._stop_running_loop()
            self._load_file_into_editor(Path(file_path))
            self.assemble_code()

    def export_hex_dialog(self) -> None:
        if self.assembled is None or not self.assembled.words:
            messagebox.showwarning("Export .hex", "Please assemble a valid program first.")
            return
        file_path = filedialog.asksaveasfilename(
            defaultextension=".hex",
            filetypes=[("Hex Memory Image", "*.hex"), ("Binary Image", "*.bin")],
            title="Export Machine Code",
        )
        if not file_path:
            return
        target = Path(file_path)
        if target.suffix.lower() == ".bin":
            self.assembled.save_bin(target)
        else:
            self.assembled.save_hex(target)
        self.status_var.set(f"Exported {len(self.assembled.words)} machine words to {target.name}")

    # --- Assemble / Step / Run / Reset / Breakpoints -------------------------

    def assemble_code(self) -> bool:
        self._stop_running_loop()
        source = self.editor.get("1.0", tk.END)
        try:
            program = self.assembler.assemble(source, base_addr=0)
        except AssemblerSyntaxError as exc:
            self.status_var.set(f"Assemble Error — {exc}")
            messagebox.showerror("RV32I Assembler Error", str(exc))
            return False

        self.assembled = program
        self.cpu.breakpoints.clear()
        self._clear_uart_widget()
        self.cpu.load_program(program.words, base_addr=program.base_addr)

        self._populate_disassembly()
        self._refresh_all()
        self.status_var.set(
            f"Assembled {len(program.words)} words ({len(program.symbols)} labels) — Ready at PC=0x00000000"
        )
        return True

    def step_once(self) -> None:
        if self.assembled is None:
            if not self.assemble_code():
                return
        if self.cpu.halted:
            self.status_var.set(f"Halted: {self.cpu.halt_reason} (Click Reset to run again)")
            return
        try:
            res = self.cpu.step()
            self._refresh_all()
            if res is None or self.cpu.halted:
                self.status_var.set(f"HALTED — {self.cpu.halt_reason}")
            else:
                self.status_var.set(
                    f"Executed [0x{res.pc_before:08X}]: {res.decoded.disassemble()}"
                )
        except MemoryAccessError as exc:
            self.cpu.halted = True
            self.cpu.halt_reason = str(exc)
            self._refresh_all()
            self.status_var.set(f"MEMORY TRAP — {exc}")
            messagebox.showerror("RV32I Hardware Trap", str(exc))

    def toggle_run(self) -> None:
        if self.running_job is not None:
            self._stop_running_loop()
            self.status_var.set(f"Paused at PC=0x{self.cpu.pc:08X}")
            return

        if self.assembled is None and not self.assemble_code():
            return
        if self.cpu.halted:
            self.reset_cpu()

        self.run_btn.configure(text="Pause (F5)")
        self.status_var.set("Running...")
        self._run_tick(first_step=True)

    def _run_tick(self, first_step: bool = False) -> None:
        self.running_job = None
        if self.cpu.halted:
            self.run_btn.configure(text="Run (F5)")
            self._refresh_all()
            self.status_var.set(f"HALTED — {self.cpu.halt_reason}")
            return

        if not first_step and self.cpu.pc in self.cpu.breakpoints:
            self.run_btn.configure(text="Run (F5)")
            self._refresh_all()
            self.status_var.set(f"BREAKPOINT hit at PC=0x{self.cpu.pc:08X}")
            return

        try:
            # Execute small burst when delay == 1ms for snappy loops, or 1 step when animated
            delay = max(1, int(self.speed_ms_var.get()))
            burst = 12 if delay <= 2 else 1
            for i in range(burst):
                if i > 0 and self.cpu.pc in self.cpu.breakpoints:
                    self.run_btn.configure(text="Run (F5)")
                    self._refresh_all()
                    self.status_var.set(f"BREAKPOINT hit at PC=0x{self.cpu.pc:08X}")
                    return
                res = self.cpu.step()
                if res is None or self.cpu.halted:
                    break
            self._refresh_all()
        except Exception as exc:
            self.cpu.halted = True
            self.run_btn.configure(text="Run (F5)")
            self._refresh_all()
            self.status_var.set(f"TRAP — {exc}")
            messagebox.showerror("Execution Trap", str(exc))
            return

        if self.cpu.halted:
            self.run_btn.configure(text="Run (F5)")
            self.status_var.set(f"HALTED — {self.cpu.halt_reason}")
            return

        self.running_job = self.root.after(delay, self._run_tick)

    def _stop_running_loop(self) -> None:
        if self.running_job is not None:
            self.root.after_cancel(self.running_job)
            self.running_job = None
        self.run_btn.configure(text="Run (F5)")

    def reset_cpu(self) -> None:
        self._stop_running_loop()
        self._clear_uart_widget()
        if self.assembled is not None:
            self.cpu.load_program(self.assembled.words, base_addr=self.assembled.base_addr)
        else:
            self.cpu.reset(clear_memory=True)
        self._refresh_all()
        self.status_var.set("CPU Reset — PC=0x00000000, sp=0x00010000")

    def toggle_breakpoint_at_cursor(self) -> None:
        if self.assembled is None:
            return
        cursor_index = self.editor.index(tk.INSERT)
        line_no = int(cursor_index.split(".")[0])
        pcs = self.assembled.line_to_pcs.get(line_no)
        if not pcs:
            self.status_var.set(f"Line {line_no} does not map to an executable instruction")
            return
        self._toggle_bp_pc(pcs[0])

    def _on_disasm_double_click(self, _event: object) -> None:
        sel = self.disasm_tree.selection()
        if not sel:
            return
        pc_val = int(sel[0])
        self._toggle_bp_pc(pc_val)

    def _toggle_bp_pc(self, pc_val: int) -> None:
        if pc_val in self.cpu.breakpoints:
            self.cpu.breakpoints.remove(pc_val)
            self.status_var.set(f"Removed breakpoint at PC=0x{pc_val:08X}")
        else:
            self.cpu.breakpoints.add(pc_val)
            self.status_var.set(f"Set breakpoint at PC=0x{pc_val:08X}")
        self._refresh_highlights()

    # --- UI Refresh & Peripheral Callbacks -----------------------------------

    def _on_uart_char(self, ch: str) -> None:
        self.uart_text.configure(state=tk.NORMAL)
        self.uart_text.insert(tk.END, ch)
        self.uart_text.see(tk.END)
        self.uart_text.configure(state=tk.DISABLED)

    def _clear_uart_widget(self) -> None:
        self.uart_text.configure(state=tk.NORMAL)
        self.uart_text.delete("1.0", tk.END)
        self.uart_text.configure(state=tk.DISABLED)

    def _on_leds_update(self, mask: int) -> None:
        for idx, oval in enumerate(self.led_ovals):
            bit = 7 - idx
            lit = bool((mask >> bit) & 1)
            self.led_canvas.itemconfigure(
                oval,
                fill="#22c55e" if lit else "#334155",
                outline="#86efac" if lit else "#64748b",
            )
        if self.led_hex_label is not None:
            self.led_hex_label.configure(text=f"GPIO State: 0x{mask:02X} (0b{mask:08b})")

    def _populate_disassembly(self) -> None:
        for row in self.disasm_tree.get_children():
            self.disasm_tree.delete(row)
        if self.assembled is None:
            return
        for i, word in enumerate(self.assembled.words):
            pc = self.assembled.base_addr + i * 4
            try:
                asm_str = decode(word).disassemble()
            except Exception:
                asm_str = f".word 0x{word:08X}"
            self.disasm_tree.insert(
                "",
                tk.END,
                iid=str(pc),
                values=("", f"0x{pc:08X}", f"0x{word:08X}", asm_str),
            )

    def _refresh_all(self) -> None:
        self.pc_banner.configure(text=f"PC: 0x{self.cpu.pc:08X}")
        self._refresh_registers()
        self._refresh_ram()
        self._refresh_highlights()
        self._refresh_perf()

    def _refresh_registers(self) -> None:
        fmt = self.reg_format_var.get()
        mod_idx = self.cpu.regs.last_written
        for idx in range(32):
            uval = self.cpu.regs.read(idx)
            if fmt == "Signed":
                val_str = str(to_signed32(uval))
            elif fmt == "Unsigned":
                val_str = str(uval)
            else:
                val_str = f"0x{uval:08X}"
            tags = ("modified",) if mod_idx == idx else ()
            self.reg_tree.item(
                f"x{idx}",
                values=(f"x{idx}", ABI_NAMES[idx], val_str, ABI_ROLES[idx]),
                tags=tags,
            )

    def _refresh_ram(self) -> None:
        for row in self.ram_tree.get_children():
            self.ram_tree.delete(row)
        try:
            base = int(self.ram_base_var.get().strip(), 0)
        except ValueError:
            base = 0
        for addr, word, chunk in self.cpu.memory.dump_words(base, word_count=48):
            ascii_repr = "".join(chr(b) if 32 <= b <= 126 else "." for b in chunk)
            self.ram_tree.insert(
                "",
                tk.END,
                values=(f"0x{addr:08X}", f"0x{word:08X}", str(to_signed32(word)), ascii_repr),
            )

    def _refresh_highlights(self) -> None:
        self.editor.tag_remove("pc_line", "1.0", tk.END)
        self.editor.tag_remove("bp_line", "1.0", tk.END)
        if self.assembled is None:
            return

        for bp_pc in self.cpu.breakpoints:
            bp_ln = self.assembled.pc_to_line.get(bp_pc)
            if bp_ln is not None:
                self.editor.tag_add("bp_line", f"{bp_ln}.0", f"{bp_ln}.end+1c")

        active_ln = self.assembled.pc_to_line.get(self.cpu.pc)
        if active_ln is not None and not self.cpu.halted:
            self.editor.tag_add("pc_line", f"{active_ln}.0", f"{active_ln}.end+1c")
            self.editor.see(f"{active_ln}.0")

        for item_id in self.disasm_tree.get_children():
            pc_val = int(item_id)
            has_bp = pc_val in self.cpu.breakpoints
            is_pc = (pc_val == self.cpu.pc) and not self.cpu.halted
            cur_vals = list(self.disasm_tree.item(item_id, "values"))
            cur_vals[0] = "●" if has_bp else ""
            tags: list[str] = []
            if is_pc:
                tags.append("active_pc")
            elif has_bp:
                tags.append("has_bp")
            self.disasm_tree.item(item_id, values=cur_vals, tags=tuple(tags))
            if is_pc:
                self.disasm_tree.see(item_id)

    def _refresh_perf(self) -> None:
        s = self.cpu.perf.summary()
        self.perf_var.set(
            f"Cycles: {s['cycles']} | "
            f"ALU: {s['alu_count']} ({s['alu_pct']}%) | "
            f"Mem: {s['mem_count']} ({s['mem_pct']}%) | "
            f"Branch/Jump: {s['branch_count']} ({s['branch_pct']}%, Taken: {s['branches_taken']})"
        )


def launch_debugger(initial_file: Path | None = None) -> None:
    """Starts the Tkinter main event loop for the RV32I Visual Debugger."""
    root = tk.Tk()
    RiscVDebuggerApp(root, initial_file=initial_file)
    root.mainloop()
