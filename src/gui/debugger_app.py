"""EDA Datapath GUI launcher delegating to the unified Interactive IC Datapath window."""

from pathlib import Path
import tkinter as tk

from main import MainWindow


def launch_debugger(initial_file: Path | None = None) -> None:
    """Starts the Interactive RV32I IC Datapath EDA Simulator."""
    root = tk.Tk()
    MainWindow(root, initial_asm_path=initial_file)
    root.mainloop()
