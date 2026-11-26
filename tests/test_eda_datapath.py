"""Tests for `DatapathState`, `RV32IDatapathEngine`, MMIO DIP/LEDs, and `DatapathCanvas` itemconfig."""

import tkinter as tk
import unittest

import main as eda


class TestEdaDatapathSimulator(unittest.TestCase):
    def test_demo_program_wires_dip_switches_and_leds(self) -> None:
        asm = eda.TwoPassAssembler()
        img = asm.assemble(eda.DEFAULT_DEMO_ASM)
        eng = eda.RV32IDatapathEngine()
        eng.load_image(img)

        # Default DIP switch = 0b00000101 (5) -> step through first iteration of hardware_loop
        # Default DIP (5) + 1 = 6 -> written to RAM[0x100] and LED[0x10000004]
        saw_mmio_load = False
        saw_mmio_store = False
        for _ in range(16):
            st = eng.step_clock()
            if st.ctrl["MemRead"] and st.mmio_accessed:
                saw_mmio_load = True
                self.assertIn("w_mmio_bus", st.active_wires)
                self.assertIn("w_dmem_to_wb", st.active_wires)
            if st.ctrl["MemWrite"] and st.mmio_accessed:
                saw_mmio_store = True
                self.assertIn("w_mmio_bus", st.active_wires)

        self.assertTrue(saw_mmio_load)
        self.assertTrue(saw_mmio_store)
        self.assertEqual(eng.led_mask, 6)

        # Flip SW3 ON (5 ^ 8 = 13) -> next loop adds (13 + 1) = 14 -> 6 + 14 = 20 (0x14)
        self.assertEqual(eng.toggle_dip_bit(3), 13)
        for _ in range(8):
            eng.step_clock()
        self.assertEqual(eng.led_mask, 20)

    def test_live_edit_register_protects_x0(self) -> None:
        eng = eda.RV32IDatapathEngine()
        eng.write_register_live(0, 0x12345678)
        self.assertEqual(eng.regs[0], 0)

        eng.write_register_live(5, -42)
        self.assertEqual(eng.regs[5], 0xFFFFFFD6)
        self.assertEqual(eda.to_signed32(eng.regs[5]), -42)

    def test_canvas_itemconfig_never_recreates_objects_across_clocks(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Display server unavailable in headless environment")
            return

        root.withdraw()
        try:
            win = eda.MainWindow(root)
            canvas = win.datapath_canvas.canvas
            initial_items = canvas.find_all()
            self.assertGreater(len(initial_items), 60)

            for _ in range(12):
                win.step_clock()

            after_items = canvas.find_all()
            # Item IDs must remain 100% identical (updated via itemconfig, zero redraw!)
            self.assertEqual(initial_items, after_items)

            # Test Zoom and Reset View preserve all items
            win.datapath_canvas._apply_zoom(400, 300, 1.15)
            win.datapath_canvas.reset_view()
            self.assertEqual(canvas.find_all(), initial_items)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
