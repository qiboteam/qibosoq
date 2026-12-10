import logging
from logging import Logger

import pytest

import qibosoq
from qibosoq.log import collect_warnings, define_loggers


def test_define_loggers():
    qibosoq.configuration.MAIN_LOGGER_FILE = "/tmp/test_log.log"
    qibosoq.configuration.PROGRAM_LOGGER_FILE = "/tmp/test_log2.log"

    log1, log2 = define_loggers()
    assert isinstance(log1, Logger)
    assert isinstance(log2, Logger)


def test_define_loggers_routes_qick_warnings_to_main_log():
    qibosoq.configuration.MAIN_LOGGER_FILE = "/tmp/test_log.log"
    qibosoq.configuration.PROGRAM_LOGGER_FILE = "/tmp/test_log2.log"

    main, _ = define_loggers()
    assert set(main.handlers) <= set(logging.getLogger("qick").handlers)


def test_collect_warnings():
    qick_logger = logging.getLogger("qick.asm_v2")
    main_logger = logging.getLogger(qibosoq.configuration.MAIN_LOGGER_NAME)
    main_logger.setLevel(logging.DEBUG)
    with collect_warnings() as warnings:
        qick_logger.warning("pulse time %d conflicts", 3)
        main_logger.warning("rounded sweep")
        main_logger.info("not a warning")
        logging.getLogger("other").warning("not from qick or qibosoq")
        qick_logger.warning("pulse time %d conflicts", 3)
    qick_logger.warning("after the block")

    assert warnings == ["qick.asm_v2: pulse time 3 conflicts", "rounded sweep"]


def test_collect_warnings_removes_its_handler():
    before = list(logging.getLogger("qick").handlers)
    with pytest.raises(ValueError):
        with collect_warnings():
            raise ValueError
    assert logging.getLogger("qick").handlers == before
