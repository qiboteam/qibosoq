import os
import pathlib
from importlib import reload
from unittest import mock

import pytest

import qibosoq.configuration as cfg

variables = {
    "QIBOSOQ_HOST": "192.168.0.72",
    "QIBOSOQ_PORT": "7000",
    "QIBOSOQ_MAIN_LOGGER_FILE": "/logs/main.log",
    "QIBOSOQ_MAIN_LOGGER_NAME": "mylogger",
    "QIBOSOQ_PROGRAM_LOGGER_FILE": "/logs/program.log",
    "QIBOSOQ_PROGRAM_LOGGER_NAME": "myprogramlogger",
    "QIBOSOQ_BITSTREAM": "/qicksoc.bit",
}


@mock.patch.dict(os.environ, variables)
def test_configuration_changes():
    reload(cfg)
    assert cfg.HOST == "192.168.0.72"
    assert cfg.PORT == 7000
    assert cfg.MAIN_LOGGER_FILE == "/logs/main.log"
    assert cfg.MAIN_LOGGER_NAME == "mylogger"
    assert cfg.PROGRAM_LOGGER_FILE == "/logs/program.log"
    assert cfg.PROGRAM_LOGGER_NAME == "myprogramlogger"
    assert cfg.QICKSOC_LOCATION == "/qicksoc.bit"


@mock.patch.dict(os.environ, {}, clear=True)
def test_configuration_default():
    reload(cfg)
    assert cfg.HOST == "192.168.0.81"
    assert cfg.PORT == 6000
    assert cfg.MAIN_LOGGER_FILE == "/home/xilinx/logs/qibosoq.log"
    assert cfg.MAIN_LOGGER_NAME == "qibosoq_logger"
    assert cfg.PROGRAM_LOGGER_FILE == "/home/xilinx/logs/program.log"
    assert cfg.PROGRAM_LOGGER_NAME == "qick_program"
    # no BOARD: no default firmware
    assert cfg.QICKSOC_LOCATION == ""
    # multiplexing is detected from the firmware, not configured
    assert not hasattr(cfg, "IS_MULTIPLEXED")


@pytest.mark.parametrize(
    "board, firmware",
    [
        ("ZCU216", "zcu216_weighted/qick_216_weighted.bit"),
        ("RFSoC4x2", "rfsoc4x2_weighted/qick_4x2_weighted.bit"),
    ],
)
def test_default_firmware_of_the_board(board, firmware):
    with mock.patch.dict(os.environ, {"BOARD": board}, clear=True):
        reload(cfg)
        assert cfg.QICKSOC_LOCATION == str(cfg.FIRMWARES / firmware)
    # the firmware and its hwh are in the repository
    location = pathlib.Path(cfg.FIRMWARES / firmware)
    assert location.is_file()
    assert location.with_suffix(".hwh").is_file()
    reload(cfg)


def test_unknown_board():
    with mock.patch.dict(os.environ, {"BOARD": "ZCU111"}, clear=True):
        reload(cfg)
        assert cfg.QICKSOC_LOCATION == ""
    reload(cfg)
