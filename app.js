/* ============================================================================
 * RV32I Silicon Studio — Interactive Pyodide WebAssembly EDA Frontend
 * Zero backend servers, zero bundlers, pure Vanilla ES6 + Pyodide v0.26.2
 * ============================================================================ */

const ABI_NAMES = [
  "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
  "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
  "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
  "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6"
];

const SRC_PYTHON_FILES = [
  "src/__init__.py",
  "src/isa/__init__.py",
  "src/isa/constants.py",
  "src/isa/decoder.py",
  "src/core/__init__.py",
  "src/core/regfile.py",
  "src/core/alu.py",
  "src/core/memory.py",
  "src/core/cpu.py",
  "src/assembler/__init__.py",
  "src/assembler/lexer.py",
  "src/assembler/assembler.py"
];

const PRESET_PROGRAMS = {
  mmio_demo: `# ==========================================================
# RV32I Interactive Demo: Arithmetic + Loop + RAM + MMIO I/O
# - DIP Switches mapped at 0x10000008 (toggle at bottom!)
# - Virtual LEDs mapped at 0x10000004
# - Data Memory buffer at 0x00000100
# ==========================================================

main:
    addi s0, zero, 0x100      # s0 = Data RAM base (0x00000100)
    lui  s1, 0x10000          # s1 = MMIO base (0x10000000)
    addi t0, zero, 1          # t0 = loop counter i = 1
    addi t1, zero, 5          # t1 = loop bound (5)
    addi t2, zero, 0          # t2 = running sum = 0

sum_loop:
    add  t2, t2, t0           # sum += i
    sw   t2, 0(s0)            # store sum to RAM[0x100]
    addi t0, t0, 1            # i++
    blt  t0, t1, sum_loop     # repeat while i < 5 (sum = 10)

    lw   t3, 0(s0)            # verify load back from RAM[0x100]
    addi a0, zero, 'O'        # write "OK" to UART TX (0x10000000)
    sb   a0, 0(s1)
    addi a0, zero, 'K'
    sb   a0, 0(s1)

io_poll_loop:
    lw   t4, 8(s1)            # read 8 DIP switches from 0x10000008
    slli t5, t4, 4            # high nibble = switches << 4
    or   t6, t4, t5           # mirror switches across upper/lower nibbles
    xor  t6, t6, t3           # mix with computed RAM sum (0x0A)
    sw   t4, 4(s1)            # drive raw switch bits directly to LEDs (0x10000004)
    sw   t6, 4(s0)            # log mixed pattern into RAM[0x104]
    beq  zero, zero, io_poll_loop
`,

  fibonacci: `# ==========================================================
# Fibonacci Sequence Generator (F0..F9 -> RAM 0x100 & LEDs)
# ==========================================================

    addi s0, zero, 0x100      # RAM output pointer
    lui  s1, 0x10000          # MMIO base (0x10000000)
    addi t0, zero, 0          # F(n-2) = 0
    addi t1, zero, 1          # F(n-1) = 1
    addi t2, zero, 10         # count = 10 terms

fib_loop:
    sw   t0, 0(s0)            # store current Fibonacci term to RAM
    sw   t0, 4(s1)            # display low 8 bits on Virtual LEDs
    add  t3, t0, t1           # next = F(n-2) + F(n-1)
    addi t0, t1, 0            # shift window
    addi t1, t3, 0
    addi s0, s0, 4            # advance RAM word pointer
    addi t2, t2, -1           # count--
    bne  t2, zero, fib_loop

done:
    ebreak
`,

  bubble_sort: `# ==========================================================
# Signed 32-bit Bubble Sort in Data Memory (0x100..0x114)
# ==========================================================

    addi s0, zero, 0x100      # array base address
    addi t0, zero, 42
    sw   t0, 0(s0)
    addi t0, zero, -7
    sw   t0, 4(s0)
    addi t0, zero, 19
    sw   t0, 8(s0)
    addi t0, zero, -25
    sw   t0, 12(s0)
    addi t0, zero, 3
    sw   t0, 16(s0)

    addi s1, zero, 5          # N = 5 elements

outer:
    addi s1, s1, -1
    ble  s1, zero, finish
    addi t1, zero, 0          # j = 0
    addi t2, s0, 0            # ptr = base

inner:
    lw   t3, 0(t2)            # a = arr[j]
    lw   t4, 4(t2)            # b = arr[j+1]
    bge  t4, t3, noswap       # if a <= b, keep order
    sw   t4, 0(t2)            # swap arr[j], arr[j+1]
    sw   t3, 4(t2)

noswap:
    addi t2, t2, 4
    addi t1, t1, 1
    blt  t1, s1, inner
    beq  zero, zero, outer

finish:
    ebreak
`,

  knight_rider: `# ==========================================================
# Knight Rider 8-LED Scanner (MMIO 0x10000004)
# ==========================================================

    lui  s1, 0x10000          # MMIO base 0x10000000
    addi t0, zero, 1          # active LED bit = 0x01
    addi t1, zero, 0x80       # left boundary = bit 7
    addi t2, zero, 1          # right boundary = bit 0

scan_left:
    sw   t0, 4(s1)            # update LEDs
    beq  t0, t1, scan_right
    slli t0, t0, 1
    beq  zero, zero, scan_left

scan_right:
    sw   t0, 4(s1)            # update LEDs
    beq  t0, t2, scan_left
    srli t0, t0, 1
    beq  zero, zero, scan_right
`
};

const appState = {
  pyodide: null,
  bridge: null,
  radix: "hex", // "hex" | "signed" | "binary"
  isRunning: false,
  runTimer: null,
  freqHz: 6,
  breakpoints: new Set(),
  pcToLine: {},
  lineToPc: {},
  lastSnapshot: null,
  errorLine: null,
  panX: 0,
  panY: 0,
  zoom: 1.0,
  isPanning: false,
  panStartX: 0,
  panStartY: 0,
  editingReg: null
};

// ============================================================================
// Formatting Utilities (32-bit Unsigned / Signed / Binary)
// ============================================================================

function toU32(val) {
  return (Number(val) >>> 0);
}

function toS32(val) {
  return (Number(val) | 0);
}

function fmtHex32(val) {
  return "0x" + toU32(val).toString(16).toUpperCase().padStart(8, "0");
}

function fmtBin32(val, grouped = false) {
  const raw = toU32(val).toString(2).padStart(32, "0");
  if (!grouped) {
    return "0b" + raw;
  }
  return raw.replace(/(.{8})(?=.)/g, "$1 ");
}

function formatByRadix(val, radix = appState.radix, compactForBadge = false) {
  const u = toU32(val);
  if (radix === "signed") {
    return String(toS32(u));
  }
  if (radix === "binary") {
    if (compactForBadge) {
      const b = u.toString(2).padStart(32, "0");
      return "0b" + b.slice(0, 4) + ".." + b.slice(-6);
    }
    return "0b" + u.toString(2).padStart(32, "0");
  }
  return fmtHex32(u);
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ============================================================================
// Pyodide Initialization & Relative Virtual Filesystem Mounting
// ============================================================================

function setBootProgress(pct, msg) {
  const bar = document.getElementById("boot-progress-bar");
  const txt = document.getElementById("boot-status");
  if (bar) bar.style.width = `${pct}%`;
  if (txt) txt.textContent = msg;
}

async function mountPythonProjectIntoFS(pyodide) {
  const cwd = pyodide.FS.cwd();
  const dirs = ["src", "src/isa", "src/core", "src/assembler"];
  for (const dir of dirs) {
    pyodide.FS.mkdirTree(`${cwd}/${dir}`);
  }

  let mountedCount = 0;
  await Promise.all(
    SRC_PYTHON_FILES.map(async (relPath) => {
      try {
        const resp = await fetch(`./${relPath}`, { cache: "no-store" });
        if (resp.ok) {
          const text = await resp.text();
          pyodide.FS.writeFile(`${cwd}/${relPath}`, text);
          mountedCount += 1;
        }
      } catch (_err) {
        // Non-fatal: `riscv_bridge.py` includes a full standalone RV32I core
      }
    })
  );

  const bridgeResp = await fetch("./riscv_bridge.py", { cache: "no-store" });
  if (!bridgeResp.ok) {
    throw new Error(`Failed to fetch ./riscv_bridge.py (HTTP ${bridgeResp.status})`);
  }
  const bridgeSource = await bridgeResp.text();
  pyodide.FS.writeFile(`${cwd}/riscv_bridge.py`, bridgeSource);
  return mountedCount;
}

async function bootSimulator() {
  try {
    setBootProgress(18, "Loading Pyodide v0.26.2 WebAssembly runtime...");
    const pyodide = await loadPyodide({
      indexURL: "https://cdn.jsdelivr.net/pyodide/v0.26.2/full/"
    });
    appState.pyodide = pyodide;

    setBootProgress(58, "Fetching pure-Python RV32I modules (./src/...) into pyodide.FS...");
    const mountedCount = await mountPythonProjectIntoFS(pyodide);

    setBootProgress(82, "Importing riscv_bridge.py silicon controller...");
    await pyodide.runPythonAsync(`
import sys
if "." not in sys.path:
    sys.path.insert(0, ".")
import riscv_bridge
    `);
    appState.bridge = pyodide.globals.get("riscv_bridge");

    setBootProgress(95, "Assembling default RV32I firmware...");
    assembleCurrentSource(false);

    const engineBadge = document.getElementById("engine-badge");
    if (engineBadge) {
      engineBadge.textContent =
        mountedCount > 0
          ? `Pyodide WASM • ./src (${mountedCount} modules)`
          : "Pyodide WASM • Standalone Core";
    }

    setBootProgress(100, "Ready.");
    setTimeout(() => {
      document.getElementById("loading-overlay").classList.add("hidden");
    }, 180);
  } catch (err) {
    console.error(err);
    setBootProgress(
      100,
      `Initialization error: ${err.message}. Serve directory via HTTP (e.g. GitHub Pages or 'python -m http.server 8000').`
    );
  }
}

// ============================================================================
// Python <-> JS JSON Endpoint Wrappers
// ============================================================================

function callBridgeAssemble(sourceCode) {
  const rawJson = appState.bridge.assemble(sourceCode);
  return JSON.parse(rawJson);
}

function callBridgeStep() {
  const rawJson = appState.bridge.step();
  return JSON.parse(rawJson);
}

function callBridgeReset() {
  const rawJson = appState.bridge.reset();
  return JSON.parse(rawJson);
}

function callBridgeToggleSwitch(index, nextState) {
  const rawJson = appState.bridge.toggle_switch(index, nextState);
  return JSON.parse(rawJson);
}

function callBridgeWriteReg(regId, valueStr) {
  const rawJson = appState.bridge.write_reg(regId, String(valueStr));
  return JSON.parse(rawJson);
}

function callBridgeSetDmemBase(baseAddrStr) {
  const rawJson = appState.bridge.set_dmem_base(String(baseAddrStr));
  return JSON.parse(rawJson);
}

// ============================================================================
// Editor Gutter, Line Numbers, Breakpoints & PC Line Highlight
// ============================================================================

function renderEditorGutter() {
  const editor = document.getElementById("asm-editor");
  const gutter = document.getElementById("line-gutter");
  const lineCount = Math.max(1, editor.value.split("\n").length);
  const activeLine = appState.lastSnapshot ? appState.lastSnapshot.active_line : null;

  const frag = document.createDocumentFragment();
  for (let ln = 1; ln <= lineCount; ln++) {
    const row = document.createElement("div");
    row.className = "gutter-row";
    if (appState.breakpoints.has(ln)) row.classList.add("has-bp");
    if (activeLine === ln && !(appState.lastSnapshot && appState.lastSnapshot.halted)) {
      row.classList.add("is-pc");
    }
    const pcMapped = appState.lineToPc[String(ln)];
    row.title =
      pcMapped !== undefined
        ? `Line ${ln} (PC 0x${Number(pcMapped).toString(16).toUpperCase().padStart(4, "0")}) — Click to toggle breakpoint`
        : `Line ${ln} — Click to toggle breakpoint`;

    const dot = document.createElement("span");
    dot.className = "bp-indicator";
    const num = document.createElement("span");
    num.textContent = String(ln);

    row.appendChild(dot);
    row.appendChild(num);
    row.addEventListener("click", () => {
      if (appState.breakpoints.has(ln)) {
        appState.breakpoints.delete(ln);
      } else {
        appState.breakpoints.add(ln);
      }
      renderEditorGutter();
    });
    frag.appendChild(row);
  }
  gutter.replaceChildren(frag);
  syncEditorOverlays();
}

function syncEditorOverlays() {
  const editor = document.getElementById("asm-editor");
  const gutter = document.getElementById("line-gutter");
  const pcBar = document.getElementById("pc-line-highlight");
  const errBar = document.getElementById("err-line-highlight");

  gutter.scrollTop = editor.scrollTop;
  const lineHeight = 20;
  const topPad = 10;

  const activeLine = appState.lastSnapshot ? appState.lastSnapshot.active_line : null;
  if (activeLine && !(appState.lastSnapshot && appState.lastSnapshot.halted)) {
    const y = topPad + (activeLine - 1) * lineHeight - editor.scrollTop;
    pcBar.style.top = `${y}px`;
    pcBar.hidden = false;
  } else {
    pcBar.hidden = true;
  }

  if (appState.errorLine) {
    const yErr = topPad + (appState.errorLine - 1) * lineHeight - editor.scrollTop;
    errBar.style.top = `${yErr}px`;
    errBar.hidden = false;
  } else {
    errBar.hidden = true;
  }
}

function scrollEditorToActiveLine(lineNo) {
  if (!lineNo) return;
  const editor = document.getElementById("asm-editor");
  const lineHeight = 20;
  const targetTop = (lineNo - 1) * lineHeight;
  const viewH = editor.clientHeight;
  if (targetTop < editor.scrollTop + 20 || targetTop > editor.scrollTop + viewH - 40) {
    editor.scrollTop = Math.max(0, targetTop - Math.floor(viewH / 3));
  }
  syncEditorOverlays();
}

function setStatusMessage(text, level = "ok") {
  const bar = document.getElementById("asm-status-bar");
  bar.textContent = text;
  bar.className = `asm-status-bar status-${level}`;
}

// ============================================================================
// Hardware UI Builders (Registers, Data Memory, Virtual FPGA I/O Strip)
// ============================================================================

function initFpgaIoStrip() {
  const swRow = document.getElementById("dip-switches-row");
  const ledRow = document.getElementById("leds-row");
  swRow.innerHTML = "";
  ledRow.innerHTML = "";

  // Render MSB (7) down to LSB (0) like a real FPGA development board
  for (let bit = 7; bit >= 0; bit--) {
    const sw = document.createElement("button");
    sw.type = "button";
    sw.className = "dip-switch";
    sw.dataset.bit = String(bit);
    sw.title = `Toggle DIP Switch SW${bit} (bit ${bit} at 0x10000008)`;
    sw.innerHTML = `
      <span class="dip-track"><span class="dip-knob"></span></span>
      <span class="io-bit-lbl">SW${bit}</span>
    `;
    sw.addEventListener("click", () => {
      if (!appState.bridge) return;
      const res = callBridgeToggleSwitch(bit, null);
      if (res.ok) {
        applyHardwareSnapshot(res.state, false);
      }
    });
    swRow.appendChild(sw);

    const led = document.createElement("div");
    led.className = "led-cell";
    led.dataset.bit = String(bit);
    led.title = `Virtual LED${bit} (bit ${bit} at 0x10000004)`;
    led.innerHTML = `
      <span class="led-lamp"></span>
      <span class="io-bit-lbl">LD${bit}</span>
    `;
    ledRow.appendChild(led);
  }
}

function initRegisterTable() {
  const tbody = document.getElementById("reg-tbody");
  const frag = document.createDocumentFragment();

  for (let i = 0; i < 32; i++) {
    const tr = document.createElement("tr");
    tr.dataset.reg = String(i);
    tr.title =
      i === 0
        ? "x0 (zero) is hardwired to 0"
        : `Double-click to edit x${i} (${ABI_NAMES[i]})`;
    tr.innerHTML = `
      <td class="reg-id-cell">x${i}</td>
      <td class="reg-abi-cell">${ABI_NAMES[i]}</td>
      <td class="reg-val-cell" id="reg-val-${i}">0x00000000</td>
    `;
    tr.addEventListener("dblclick", () => beginRegisterLiveEdit(i));
    frag.appendChild(tr);
  }
  tbody.replaceChildren(frag);
}

function beginRegisterLiveEdit(regId) {
  if (!appState.bridge) return;
  if (regId === 0) {
    setStatusMessage("Register x0 (zero) is hardwired to 0x00000000 in RISC-V.", "warn");
    return;
  }
  if (appState.editingReg !== null) return;
  appState.editingReg = regId;

  const cell = document.getElementById(`reg-val-${regId}`);
  const curVal = appState.lastSnapshot ? appState.lastSnapshot.registers[regId] : 0;
  const initialText = appState.radix === "signed" ? String(toS32(curVal)) : fmtHex32(curVal);

  const input = document.createElement("input");
  input.type = "text";
  input.className = "reg-edit-input";
  input.value = initialText;
  cell.replaceChildren(input);
  input.focus();
  input.select();

  let finished = false;
  const finish = (commit) => {
    if (finished) return;
    finished = true;
    appState.editingReg = null;
    if (commit) {
      const res = callBridgeWriteReg(regId, input.value.trim());
      if (res.ok) {
        applyHardwareSnapshot(res.state, false);
        setStatusMessage(
          `Updated x${regId} (${ABI_NAMES[regId]}) = ${fmtHex32(res.value)} (${toS32(res.value)})`,
          "ok"
        );
        return;
      }
      setStatusMessage(res.error || "Invalid register value", "err");
    }
    if (appState.lastSnapshot) {
      renderRegisters(appState.lastSnapshot);
    }
  };

  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      finish(true);
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      finish(false);
    }
  });
  input.addEventListener("blur", () => finish(true));
}

// ============================================================================
// Master Hardware Snapshot Renderer (SVG Datapath + Tables + FPGA I/O)
// ============================================================================

function applyHardwareSnapshot(state, scrollEditor = true) {
  appState.lastSnapshot = state;

  // 1. Top Control Bar Telemetry
  document.getElementById("cycle-counter").textContent = String(state.cycle);
  document.getElementById("pc-badge").textContent =
    "PC 0x" + toU32(state.pc_current).toString(16).toUpperCase().padStart(4, "0");
  document.getElementById("inst-badge").textContent = state.halted
    ? `HALTED (${state.halt_reason})`
    : state.cycle === 0
      ? `Next: ${state.next_asm_text}`
      : state.asm_text;

  document.getElementById("datapath-stage-summary").textContent =
    state.cycle === 0
      ? `Ready | Next Fetch: ${state.next_asm_text}`
      : `Exec [0x${toU32(state.pc_executed).toString(16).toUpperCase().padStart(4, "0")}]: ${state.asm_text} | ${state.inst_format}-Type | ALU: ${state.alu_op}`;

  // 2. Center SVG RTL Wires, Control Nets, Blocks & Inline Badges
  const activeWireSet = new Set(state.active_wires || []);
  const activeBlockSet = new Set(state.active_blocks || []);

  document.querySelectorAll(".wire-net").forEach((netEl) => {
    const wid = netEl.dataset.wire;
    const isActive = activeWireSet.has(wid);
    netEl.classList.toggle("active", isActive);
    netEl.querySelectorAll(".wire-line").forEach((lineEl) => {
      if (lineEl.hasAttribute("marker-end")) {
        lineEl.setAttribute("marker-end", isActive ? "url(#arrow-active)" : "url(#arrow-idle)");
      }
    });
  });

  document.querySelectorAll(".ctrl-net").forEach((ctrlEl) => {
    const sig = ctrlEl.dataset.ctrl;
    const bitVal = state.ctrl && state.ctrl[sig] ? 1 : 0;
    ctrlEl.classList.toggle("active", bitVal === 1);
    const line = ctrlEl.querySelector(".ctrl-line");
    if (line) {
      line.setAttribute("marker-end", bitVal === 1 ? "url(#arrow-ctrl-on)" : "url(#arrow-ctrl-off)");
    }
  });

  document.querySelectorAll(".rtl-block").forEach((blkEl) => {
    const bid = blkEl.dataset.block;
    blkEl.classList.toggle("active", activeBlockSet.has(bid));
  });

  document.querySelectorAll(".bus-badge").forEach((badgeEl) => {
    const wid = badgeEl.dataset.badge;
    const rawVal = state.wire_values && wid in state.wire_values ? state.wire_values[wid] : 0;
    const isActive = activeWireSet.has(wid);
    badgeEl.classList.toggle("active", isActive);
    const txt = badgeEl.querySelector("text");
    if (txt) {
      txt.textContent = formatByRadix(rawVal, appState.radix, true);
    }
  });

  // Update internal SVG block micro-readouts
  document.getElementById("svg-pc-val").textContent =
    "0x" + toU32(state.pc_current).toString(16).toUpperCase().padStart(4, "0");
  document.getElementById("svg-imem-word").textContent = fmtHex32(state.instruction_word);
  document.getElementById("svg-imem-asm").textContent =
    state.cycle === 0 ? state.next_asm_text : state.asm_text;
  document.getElementById("svg-ctrl-fmt").textContent = `${state.inst_format}-TYPE`;
  document.getElementById("svg-alu-op").textContent = state.alu_op;
  document.getElementById("svg-imm-val").textContent = formatByRadix(state.imm_ext, appState.radix, true);
  document.getElementById("svg-reg-summary").textContent =
    state.modified_reg !== null
      ? `Wrote x${state.modified_reg} (${ABI_NAMES[state.modified_reg]})`
      : "x0 hardwired 0";
  document.getElementById("svg-dmem-info").textContent =
    state.ctrl.MemRead || state.ctrl.MemWrite
      ? `@0x${toU32(state.mem_addr).toString(16).toUpperCase().padStart(4, "0")}`
      : "64 KiB + MMIO";
  document.getElementById("svg-mmio-summary").textContent =
    `SW:0x${(state.dip_mask & 0xff).toString(16).toUpperCase().padStart(2, "0")} LED:0x${(state.led_mask & 0xff).toString(16).toUpperCase().padStart(2, "0")}`;

  // 3. Virtual FPGA I/O Strip (8 Switches + 8 LEDs + UART)
  renderFpgaIoStrip(state);

  // 4. Right Inspector (32 Registers + Data Memory)
  renderRegisters(state);
  renderDataMemory(state);

  // 5. Left Editor PC Highlight
  renderEditorGutter();
  if (scrollEditor && state.active_line) {
    scrollEditorToActiveLine(state.active_line);
  }
}

function renderFpgaIoStrip(state) {
  const dip = state.dip_mask & 0xff;
  const led = state.led_mask & 0xff;

  document.getElementById("dip-byte-readout").textContent =
    `0x${dip.toString(16).toUpperCase().padStart(2, "0")} (0b${dip.toString(2).padStart(8, "0")})`;
  document.getElementById("led-byte-readout").textContent =
    `0x${led.toString(16).toUpperCase().padStart(2, "0")} (0b${led.toString(2).padStart(8, "0")})`;

  document.querySelectorAll(".dip-switch").forEach((swEl) => {
    const bit = Number(swEl.dataset.bit);
    swEl.classList.toggle("is-on", Boolean((dip >> bit) & 1));
  });

  document.querySelectorAll(".led-cell").forEach((ledEl) => {
    const bit = Number(ledEl.dataset.bit);
    ledEl.classList.toggle("is-lit", Boolean((led >> bit) & 1));
  });

  const uartEl = document.getElementById("uart-output");
  uartEl.textContent = state.uart_output ? state.uart_output : "—";
}

function renderRegisters(state) {
  const regs = state.registers || [];
  for (let i = 0; i < 32; i++) {
    if (appState.editingReg === i) continue;
    const row = document.querySelector(`#reg-tbody tr[data-reg="${i}"]`);
    const cell = document.getElementById(`reg-val-${i}`);
    if (!row || !cell) continue;

    const val = toU32(regs[i] || 0);
    cell.textContent = formatByRadix(val, appState.radix, false);
    row.classList.toggle("reg-nonzero", val !== 0);

    // Re-trigger flash animation cleanly when modified in current cycle
    row.classList.remove("reg-modified");
    if (state.modified_reg === i) {
      void row.offsetWidth;
      row.classList.add("reg-modified");
    }
  }
}

function renderDataMemory(state) {
  const tbody = document.getElementById("dmem-tbody");
  const words = state.dmem_words || [];
  const activeMemUsed = Boolean(state.ctrl && (state.ctrl.MemRead || state.ctrl.MemWrite));
  const alignedMemAddr = toU32(state.mem_addr) & ~0x3;

  const frag = document.createDocumentFragment();
  for (const item of words) {
    const tr = document.createElement("tr");
    const u = toU32(item.unsigned);
    if (u !== 0) tr.classList.add("dmem-nonzero");
    if (activeMemUsed && toU32(item.addr) === alignedMemAddr) {
      tr.classList.add("dmem-active-row");
    }

    const b0 = (u & 0xff).toString(16).toUpperCase().padStart(2, "0");
    const b1 = ((u >>> 8) & 0xff).toString(16).toUpperCase().padStart(2, "0");
    const b2 = ((u >>> 16) & 0xff).toString(16).toUpperCase().padStart(2, "0");
    const b3 = ((u >>> 24) & 0xff).toString(16).toUpperCase().padStart(2, "0");

    tr.innerHTML = `
      <td class="dmem-addr-cell">0x${toU32(item.addr).toString(16).toUpperCase().padStart(4, "0")}</td>
      <td class="dmem-bytes-cell">${b0} ${b1} ${b2} ${b3}</td>
      <td class="dmem-word-cell">${escapeHtml(formatByRadix(u, appState.radix, false))}</td>
    `;
    frag.appendChild(tr);
  }
  tbody.replaceChildren(frag);
}

// ============================================================================
// Execution Control: Assemble, Step, Run/Pause Loop (1-30 Hz), Reset
// ============================================================================

function assembleCurrentSource(announce = true) {
  if (!appState.bridge) return false;
  pauseClockRun();

  const source = document.getElementById("asm-editor").value;
  const res = callBridgeAssemble(source);
  if (!res.ok) {
    appState.errorLine = res.error_line || 1;
    syncEditorOverlays();
    scrollEditorToActiveLine(appState.errorLine);
    setStatusMessage(`Assembler Error: ${res.error}`, "err");
    return false;
  }

  appState.errorLine = null;
  appState.pcToLine = res.pc_to_line || {};
  appState.lineToPc = res.line_to_pc || {};
  applyHardwareSnapshot(res.state, true);

  if (announce) {
    setStatusMessage(
      `Assembled ${res.word_count} RV32I instructions (${Object.keys(res.symbols || {}).length} labels). Ready at PC 0x0000.`,
      "ok"
    );
  }
  return true;
}

function stepSingleClock(fromAutoRun = false) {
  if (!appState.bridge) return;
  const res = callBridgeStep();
  if (!res.ok) return;

  const st = res.state;
  applyHardwareSnapshot(st, true);

  if (st.halted) {
    pauseClockRun();
    setStatusMessage(`CPU Halted at Cycle ${st.cycle}: ${st.halt_reason}`, "warn");
    return;
  }

  if (fromAutoRun && st.active_line && appState.breakpoints.has(st.active_line)) {
    pauseClockRun();
    setStatusMessage(
      `Breakpoint hit at Line ${st.active_line} (PC 0x${toU32(st.pc_current).toString(16).toUpperCase().padStart(4, "0")})`,
      "warn"
    );
    return;
  }

  setStatusMessage(
    `Cycle ${st.cycle} | Executed [0x${toU32(st.pc_executed).toString(16).toUpperCase().padStart(4, "0")}]: ${st.asm_text}`,
    "ok"
  );
}

function startClockRun() {
  if (!appState.bridge) return;
  if (appState.lastSnapshot && appState.lastSnapshot.halted) {
    setStatusMessage("CPU is halted. Click Reset or Assemble & Load to run again.", "warn");
    return;
  }
  appState.isRunning = true;
  updateRunButtonUI();
  scheduleNextTick();
}

function scheduleNextTick() {
  clearTimeout(appState.runTimer);
  if (!appState.isRunning) return;
  const intervalMs = Math.max(30, Math.round(1000 / appState.freqHz));
  appState.runTimer = setTimeout(() => {
    if (!appState.isRunning) return;
    stepSingleClock(true);
    if (appState.isRunning) {
      scheduleNextTick();
    }
  }, intervalMs);
}

function pauseClockRun() {
  appState.isRunning = false;
  clearTimeout(appState.runTimer);
  appState.runTimer = null;
  updateRunButtonUI();
}

function updateRunButtonUI() {
  const btn = document.getElementById("btn-run");
  const glyph = document.getElementById("run-glyph");
  const lbl = document.getElementById("run-label");
  btn.classList.toggle("is-running", appState.isRunning);
  glyph.innerHTML = appState.isRunning ? "&#10074;&#10074;" : "&#9654;";
  lbl.textContent = appState.isRunning ? "Pause" : "Run";
}

// ============================================================================
// SVG Viewport Pan & Wheel Zoom + Floating Logic-Probe Tooltip
// ============================================================================

function updateSvgViewportTransform() {
  const g = document.getElementById("viewport-group");
  g.setAttribute(
    "transform",
    `translate(${appState.panX.toFixed(1)}, ${appState.panY.toFixed(1)}) scale(${appState.zoom.toFixed(3)})`
  );
  document.getElementById("zoom-readout").textContent = `${Math.round(appState.zoom * 100)}%`;
}

function clientToSvgRootPoint(svg, clientX, clientY) {
  const ctm = svg.getScreenCTM();
  if (ctm) {
    const pt = svg.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    return pt.matrixTransform(ctm.inverse());
  }
  const rect = svg.getBoundingClientRect();
  return {
    x: ((clientX - rect.left) / Math.max(1, rect.width)) * 1220,
    y: ((clientY - rect.top) / Math.max(1, rect.height)) * 650
  };
}

function setupSvgPanAndZoom() {
  const container = document.getElementById("svg-container");
  const svg = document.getElementById("datapath-svg");

  container.addEventListener("mousedown", (ev) => {
    if (ev.button !== 0) return;
    appState.isPanning = true;
    appState.panStartX = ev.clientX;
    appState.panStartY = ev.clientY;
    container.classList.add("is-panning");
  });

  window.addEventListener("mousemove", (ev) => {
    if (!appState.isPanning) return;
    const p0 = clientToSvgRootPoint(svg, appState.panStartX, appState.panStartY);
    const p1 = clientToSvgRootPoint(svg, ev.clientX, ev.clientY);
    appState.panX += p1.x - p0.x;
    appState.panY += p1.y - p0.y;
    appState.panStartX = ev.clientX;
    appState.panStartY = ev.clientY;
    updateSvgViewportTransform();
  });

  window.addEventListener("mouseup", () => {
    appState.isPanning = false;
    container.classList.remove("is-panning");
  });

  container.addEventListener(
    "wheel",
    (ev) => {
      ev.preventDefault();
      const svgPt = clientToSvgRootPoint(svg, ev.clientX, ev.clientY);
      const mouseX = svgPt.x;
      const mouseY = svgPt.y;

      const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12;
      const nextZoom = Math.min(2.8, Math.max(0.55, appState.zoom * factor));

      appState.panX = mouseX - ((mouseX - appState.panX) / appState.zoom) * nextZoom;
      appState.panY = mouseY - ((mouseY - appState.panY) / appState.zoom) * nextZoom;
      appState.zoom = nextZoom;
      updateSvgViewportTransform();
    },
    { passive: false }
  );

  document.getElementById("btn-zoom-in").addEventListener("click", () => {
    appState.zoom = Math.min(2.8, appState.zoom * 1.18);
    updateSvgViewportTransform();
  });
  document.getElementById("btn-zoom-out").addEventListener("click", () => {
    appState.zoom = Math.max(0.55, appState.zoom / 1.18);
    updateSvgViewportTransform();
  });
  document.getElementById("btn-zoom-reset").addEventListener("click", () => {
    appState.panX = 0;
    appState.panY = 0;
    appState.zoom = 1.0;
    updateSvgViewportTransform();
  });
}

function setupLogicProbeTooltip() {
  const container = document.getElementById("svg-container");
  const tooltip = document.getElementById("logic-tooltip");

  function positionTooltip(ev) {
    const rect = container.getBoundingClientRect();
    let x = ev.clientX - rect.left + 16;
    let y = ev.clientY - rect.top + 16;
    const tw = tooltip.offsetWidth || 260;
    const th = tooltip.offsetHeight || 120;
    if (x + tw > rect.width - 10) x = Math.max(8, ev.clientX - rect.left - tw - 14);
    if (y + th > rect.height - 10) y = Math.max(8, ev.clientY - rect.top - th - 14);
    tooltip.style.left = `${x}px`;
    tooltip.style.top = `${y}px`;
  }

  container.addEventListener("mousemove", (ev) => {
    const st = appState.lastSnapshot;
    if (!st || appState.isPanning) {
      tooltip.hidden = true;
      return;
    }

    const wireEl = ev.target.closest(".wire-net");
    const ctrlEl = ev.target.closest(".ctrl-net");
    const blockEl = ev.target.closest(".rtl-block");

    if (wireEl) {
      const wid = wireEl.dataset.wire;
      const label = wireEl.dataset.label || wid;
      const val = st.wire_values && wid in st.wire_values ? st.wire_values[wid] : 0;
      const active = (st.active_wires || []).includes(wid);
      tooltip.innerHTML = `
        <div class="probe-header">
          <span class="probe-title">${escapeHtml(label)}</span>
          <span class="probe-state ${active ? "on" : ""}">${active ? "ACTIVE" : "IDLE"}</span>
        </div>
        <div class="probe-row"><span class="probe-key">Signal ID</span><span class="probe-val">${escapeHtml(wid)}</span></div>
        <div class="probe-row"><span class="probe-key">32-bit Hex</span><span class="probe-val">${fmtHex32(val)}</span></div>
        <div class="probe-row"><span class="probe-key">Signed Int</span><span class="probe-val">${toS32(val)}</span></div>
        <div class="probe-row"><span class="probe-key">Binary</span><span class="probe-val">${fmtBin32(val, true)}</span></div>
      `;
      tooltip.hidden = false;
      positionTooltip(ev);
      return;
    }

    if (ctrlEl) {
      const sig = ctrlEl.dataset.ctrl;
      const desc = ctrlEl.dataset.desc || sig;
      const bit = st.ctrl && st.ctrl[sig] ? 1 : 0;
      tooltip.innerHTML = `
        <div class="probe-header">
          <span class="probe-title">Ctrl: ${escapeHtml(sig)}</span>
          <span class="probe-state ${bit ? "on" : ""}">${bit ? "ASSERTED (1)" : "LOW (0)"}</span>
        </div>
        <div class="probe-row"><span class="probe-key">Function</span><span class="probe-val">${escapeHtml(desc)}</span></div>
        <div class="probe-row"><span class="probe-key">32-bit Hex</span><span class="probe-val">${fmtHex32(bit)}</span></div>
        <div class="probe-row"><span class="probe-key">Signed Int</span><span class="probe-val">${bit}</span></div>
        <div class="probe-row"><span class="probe-key">Binary</span><span class="probe-val">${fmtBin32(bit, true)}</span></div>
      `;
      tooltip.hidden = false;
      positionTooltip(ev);
      return;
    }

    if (blockEl) {
      const bid = blockEl.dataset.block;
      const title = blockEl.dataset.title || bid;
      const active = (st.active_blocks || []).includes(bid);
      const ports = (st.block_probes && st.block_probes[bid]) || {};

      let rowsHtml = "";
      for (const [k, v] of Object.entries(ports)) {
        if (typeof v === "number") {
          rowsHtml += `
            <div class="probe-row">
              <span class="probe-key">${escapeHtml(k)}</span>
              <span class="probe-val">${fmtHex32(v)} (${toS32(v)})</span>
            </div>
          `;
        } else {
          rowsHtml += `
            <div class="probe-row">
              <span class="probe-key">${escapeHtml(k)}</span>
              <span class="probe-val">${escapeHtml(String(v))}</span>
            </div>
          `;
        }
      }

      // Include full 32-bit binary breakdown of primary numeric port
      const firstNumeric = Object.values(ports).find((v) => typeof v === "number");
      if (firstNumeric !== undefined) {
        rowsHtml += `
          <div class="probe-row">
            <span class="probe-key">Binary</span>
            <span class="probe-val">${fmtBin32(firstNumeric, true)}</span>
          </div>
        `;
      }

      tooltip.innerHTML = `
        <div class="probe-header">
          <span class="probe-title">${escapeHtml(title)}</span>
          <span class="probe-state ${active ? "on" : ""}">${active ? "ACTIVE" : "IDLE"}</span>
        </div>
        ${rowsHtml}
      `;
      tooltip.hidden = false;
      positionTooltip(ev);
      return;
    }

    tooltip.hidden = true;
  });

  container.addEventListener("mouseleave", () => {
    tooltip.hidden = true;
  });
}

// ============================================================================
// Event Wiring & Startup
// ============================================================================

function bindWorkspaceEvents() {
  const editor = document.getElementById("asm-editor");
  editor.value = PRESET_PROGRAMS.mmio_demo;
  renderEditorGutter();

  editor.addEventListener("input", () => {
    appState.errorLine = null;
    renderEditorGutter();
  });
  editor.addEventListener("scroll", syncEditorOverlays);
  editor.addEventListener("keydown", (ev) => {
    if (ev.key === "Tab") {
      ev.preventDefault();
      const start = editor.selectionStart;
      const end = editor.selectionEnd;
      editor.setRangeText("    ", start, end, "end");
      renderEditorGutter();
    }
  });

  document.getElementById("preset-select").addEventListener("change", (ev) => {
    const key = ev.target.value;
    if (PRESET_PROGRAMS[key]) {
      appState.breakpoints.clear();
      editor.value = PRESET_PROGRAMS[key];
      renderEditorGutter();
      assembleCurrentSource(true);
    }
  });

  document.getElementById("btn-assemble").addEventListener("click", () => assembleCurrentSource(true));
  document.getElementById("btn-step").addEventListener("click", () => {
    pauseClockRun();
    stepSingleClock(false);
  });
  document.getElementById("btn-run").addEventListener("click", () => {
    if (appState.isRunning) {
      pauseClockRun();
    } else {
      startClockRun();
    }
  });
  document.getElementById("btn-reset").addEventListener("click", () => {
    if (!appState.bridge) return;
    pauseClockRun();
    const res = callBridgeReset();
    if (res.ok) {
      applyHardwareSnapshot(res.state, true);
      setStatusMessage("CPU Reset: PC = 0x00000000, Registers & RAM restored.", "ok");
    }
  });

  document.getElementById("btn-clear-bp").addEventListener("click", () => {
    appState.breakpoints.clear();
    renderEditorGutter();
    setStatusMessage("Cleared all hardware breakpoints.", "ok");
  });

  const freqSlider = document.getElementById("freq-slider");
  freqSlider.addEventListener("input", () => {
    appState.freqHz = Number(freqSlider.value);
    document.getElementById("freq-readout").textContent = `${appState.freqHz} Hz`;
    if (appState.isRunning) {
      scheduleNextTick();
    }
  });

  document.querySelectorAll(".radix-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".radix-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      appState.radix = btn.dataset.radix;
      if (appState.lastSnapshot) {
        applyHardwareSnapshot(appState.lastSnapshot, false);
      }
    });
  });

  document.getElementById("dmem-region-select").addEventListener("change", (ev) => {
    if (!appState.bridge) return;
    const res = callBridgeSetDmemBase(ev.target.value);
    if (res.ok) {
      applyHardwareSnapshot(res.state, false);
    }
  });

  window.addEventListener("keydown", (ev) => {
    if (ev.key === "F10") {
      ev.preventDefault();
      pauseClockRun();
      stepSingleClock(false);
    } else if (ev.key === "F5") {
      ev.preventDefault();
      if (appState.isRunning) pauseClockRun();
      else startClockRun();
    }
  });
}

window.addEventListener("DOMContentLoaded", () => {
  initFpgaIoStrip();
  initRegisterTable();
  setupSvgPanAndZoom();
  setupLogicProbeTooltip();
  bindWorkspaceEvents();
  bootSimulator();
});
