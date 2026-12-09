"""Loggers configuration."""

import logging
import logging.handlers
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Tuple

import qibosoq.configuration as cfg

QICK_LOGGER_NAME = "qick"


class WarningCollector(logging.Handler):
    """Keep the messages of the warnings it handles, without repetitions."""

    def __init__(self):
        """Collect warnings and errors."""
        super().__init__(logging.WARNING)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord):
        """Store the message, prefixed by the logger name if it comes from qick."""
        message = record.getMessage()
        if record.name.split(".")[0] == QICK_LOGGER_NAME:
            message = f"{record.name}: {message}"
        if message not in self.messages:
            self.messages.append(message)


@contextmanager
def collect_warnings() -> Iterator[List[str]]:
    """Collect the warnings logged by qick and qibosoq inside the block."""
    collector = WarningCollector()
    loggers = [
        logging.getLogger(QICK_LOGGER_NAME),
        logging.getLogger(cfg.MAIN_LOGGER_NAME),
    ]
    for logger in loggers:
        logger.addHandler(collector)
    try:
        yield collector.messages
    finally:
        for logger in loggers:
            logger.removeHandler(collector)


def configure_logger(name: str, filename: str, backup_count: int):
    """Create and configure logger."""
    # if the log directory does not exsist, create it
    dir_path = Path(filename).parent
    if not dir_path.exists():
        dir_path.mkdir()

    if name is not None:
        new_logger = logging.getLogger(name)
    else:
        new_logger = logging
    new_logger.setLevel(logging.DEBUG)
    formatter = logging.Formatter(
        "%(levelname)s :: %(asctime)s ::  %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    handler = logging.handlers.RotatingFileHandler(
        filename, mode="w", backupCount=backup_count, delay=True
    )
    if os.path.isfile(filename):
        handler.doRollover()
    handler.setFormatter(formatter)
    new_logger.addHandler(handler)
    return new_logger


def define_loggers() -> Tuple[logging.Logger, logging.Logger]:
    """Define main logger and program logger."""
    main = configure_logger(cfg.MAIN_LOGGER_NAME, cfg.MAIN_LOGGER_FILE, 5)
    # qick logs to its own loggers, with no handler on the board
    for handler in main.handlers:
        logging.getLogger(QICK_LOGGER_NAME).addHandler(handler)
    program = configure_logger(cfg.PROGRAM_LOGGER_NAME, cfg.PROGRAM_LOGGER_FILE, 3)
    return main, program
