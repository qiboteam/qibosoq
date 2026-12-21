"""Qibosoq configuration file."""

import os
from pathlib import Path


def from_env(name, default=None):
    """Get the value of a QIBOSOQ environment variable."""
    return os.getenv(f"QIBOSOQ_{name}", default)


HOST = from_env("HOST", "192.168.0.81")
"""Server address."""

PORT = int(from_env("PORT", 6000))
"""Port of the server."""

MAIN_LOGGER_FILE = from_env("MAIN_LOGGER_FILE", "/home/xilinx/logs/qibosoq.log")
"""Main logger file."""

MAIN_LOGGER_NAME = from_env("MAIN_LOGGER_NAME", "qibosoq_logger")
"""Main logger name."""

PROGRAM_LOGGER_FILE = from_env("PROGRAM_LOGGER_FILE", "/home/xilinx/logs/program.log")
"""Program logger file."""

PROGRAM_LOGGER_NAME = from_env("PROGRAM_LOGGER_NAME", "qick_program")
"""Program logger name."""

FIRMWARES = Path(__file__).resolve().parents[2] / "firmwares"
"""Firmwares of the repository, there when qibosoq runs from its source."""

BOARD_FIRMWARES = {
    "ZCU216": "zcu216_weighted/qick_216_weighted.bit",
    "RFSoC4x2": "rfsoc4x2_weighted/qick_4x2_weighted.bit",
}
"""Default firmware of each board, by the BOARD name PYNQ gives it."""


def default_bitstream() -> str:
    """Return the firmware of the board in the repository, empty if unknown."""
    firmware = BOARD_FIRMWARES.get(os.getenv("BOARD", ""))
    return str(FIRMWARES / firmware) if firmware else ""


QICKSOC_LOCATION = from_env("BITSTREAM", default_bitstream())
"""Path of the qick bitstream to load (the .hwh must be next to it)."""

EXT_CLK = from_env("EXT_CLK", "False") in ("True", "true", "1")
"""Whether the external clock is used as a reference or not."""
