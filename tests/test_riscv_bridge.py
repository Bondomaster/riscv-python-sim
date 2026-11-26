import ast
import json
from pathlib import Path
import unittest

import riscv_bridge


class TestRiscVWebBridge(unittest.TestCase):
    def setUp(self) -> None:
        riscv_bridge.reset()

    def test_strict_stdlib_imports_only(self) -> None:
        source = Path(riscv_bridge.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        top_imports: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module != "__future__":
                    top_imports.add(node.module.split(".")[0])

        self.assertEqual(top_imports, {"dataclasses", "json", "typing"})

    def test_assemble_step_mmio_switches_and_leds(self) -> None:
        asm = """
        main:
            addi s0, zero, 0x100
            lui  s1, 0x10000
            addi t0, zero, 7
            addi t1, zero, 5
            add  t2, t0, t1
            sw   t2, 0(s0)
            lw   t3, 8(s1)
            sw   t3, 4(s1)
            ebreak
        """
        res = json.loads(riscv_bridge.assemble(asm))
        self.assertTrue(res["ok"])
        self.assertEqual(res["word_count"], 9)

        # Toggle SW7 ON and SW0 OFF -> initial 0b00000101 becomes 0b10000100 (0x84)
        sw1 = json.loads(riscv_bridge.toggle_switch(7, True))
        self.assertTrue(sw1["ok"])
        sw2 = json.loads(riscv_bridge.toggle_switch(0, False))
        self.assertEqual(sw2["dip_mask"], 0x84)

        last_state = None
        for _ in range(12):
            step_res = json.loads(riscv_bridge.step())
            self.assertTrue(step_res["ok"])
            last_state = step_res["state"]
            if last_state["halted"]:
                break

        self.assertIsNotNone(last_state)
        assert last_state is not None
        self.assertTrue(last_state["halted"])
        self.assertEqual(last_state["registers"][7], 12)     # t2 = 7 + 5
        self.assertEqual(last_state["registers"][28], 0x84)  # t3 = DIP switches
        self.assertEqual(last_state["led_mask"], 0x84)       # LEDs = 0x84
        self.assertEqual(last_state["dmem_words"][0]["unsigned"], 12)

    def test_write_reg_and_x0_protection(self) -> None:
        json.loads(riscv_bridge.assemble("addi t0, zero, 1\nebreak\n"))

        x0_res = json.loads(riscv_bridge.write_reg(0, "0xDEADBEEF"))
        self.assertFalse(x0_res["ok"])

        edit_res = json.loads(riscv_bridge.write_reg("t1", "-16"))
        self.assertTrue(edit_res["ok"])
        self.assertEqual(edit_res["reg_id"], 6)
        self.assertEqual(edit_res["value"], 0xFFFFFFF0)

        rst = json.loads(riscv_bridge.reset())
        self.assertTrue(rst["ok"])
        self.assertEqual(rst["state"]["registers"][6], 0)
        self.assertEqual(rst["state"]["cycle"], 0)

    def test_standalone_assembler_matches_external_assembler(self) -> None:
        program = """
        start:
            addi t0, zero, 1
            addi t1, zero, 4
            addi t2, zero, 0
        loop:
            add  t2, t2, t0
            addi t0, t0, 1
            ble  t0, t1, loop
            sw   t2, 256(zero)
            lw   a0, 256(zero)
            ebreak
        """
        standalone = riscv_bridge.StandaloneAssembler()
        words_sa, _, _, _ = standalone.assemble(program)

        if riscv_bridge._ExternalAssembler is not None:
            ext = riscv_bridge._ExternalAssembler().assemble(program, base_addr=0)
            self.assertEqual(words_sa, list(ext.words))

    def test_web_frontend_svg_parity_and_demo_programs(self) -> None:
        root = Path(riscv_bridge.__file__).resolve().parent
        html = (root / "index.html").read_text(encoding="utf-8")
        css = (root / "style.css").read_text(encoding="utf-8")
        js = (root / "app.js").read_text(encoding="utf-8")

        self.assertIn("https://cdn.jsdelivr.net/pyodide/v0.26.2/full/pyodide.js", html)
        self.assertIn("#141619", css)
        self.assertIn("#00F5A0", css)
        self.assertIn("#2D323B", css)

        import re
        wires = set(re.findall(r'data-wire="([^"]+)"', html))
        blocks = set(re.findall(r'data-block="([^"]+)"', html))
        ctrls = set(re.findall(r'data-ctrl="([^"]+)"', html))

        self.assertEqual(wires, set(riscv_bridge.ALL_WIRE_IDS))
        self.assertEqual(blocks, set(riscv_bridge.ALL_BLOCK_IDS))
        self.assertEqual(ctrls, {"RegWrite", "ALUSrc", "MemRead", "MemWrite", "MemToReg", "PCSrc"})

        # Verify default preloaded demo program in app.js assembles and runs cleanly
        m = re.search(r"mmio_demo:\s*`([^`]+)`", js)
        self.assertIsNotNone(m)
        assert m is not None
        asm_res = json.loads(riscv_bridge.assemble(m.group(1)))
        self.assertTrue(asm_res["ok"], asm_res)
        for _ in range(35):
            st = json.loads(riscv_bridge.step())["state"]
        self.assertEqual(st["led_mask"], st["dip_mask"])
        self.assertEqual(st["uart_output"], "OK")
        self.assertEqual(st["dmem_words"][0]["unsigned"], 10)


if __name__ == "__main__":
    unittest.main()
