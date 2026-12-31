# -*- coding: utf-8 -*-

from collections import deque
import logging
from logging.handlers import RotatingFileHandler
import os
from typing import Deque, Optional

from aqt.qt import QObject, pyqtSignal

LOG_FILE_NAME = "efdrn.log"
LOG_MAX_BYTES = 512 * 1024
LOG_BACKUP_COUNT = 2


class LogSignal(QObject):
    new_record = pyqtSignal()


_log_signal: Optional[LogSignal] = None
_file_logging_configured = False


def _get_log_signal() -> LogSignal:
    global _log_signal
    if _log_signal is None:
        try:
            _log_signal = LogSignal()
        except Exception:
            # Fallback: create without parent if QApplication not ready
            _log_signal = LogSignal.__new__(LogSignal)  # type: ignore
            QObject.__init__(_log_signal)  # type: ignore
    return _log_signal


class LogHandler(logging.Handler):
    def __init__(self, max_records: int = 1000):
        super().__init__()
        self.max_records = max_records
        self.records: Deque[str] = deque(maxlen=max_records)

    def emit(self, record):
        try:
            msg = self.format(record)
            self.records.append(msg)
            try:
                _get_log_signal().new_record.emit()
            except Exception:
                # Signal emitted before Qt event loop ready, off main thread, or after app quit
                pass
        except Exception:
            self.handleError(record)


_log_handler = LogHandler()
_log_handler.setFormatter(logging.Formatter("%(asctime)s - %(levelname)s - %(message)s"))

logger = logging.getLogger("efdrn")
logger.setLevel(logging.DEBUG)
if _log_handler not in logger.handlers:
    logger.addHandler(_log_handler)


def get_log_content() -> str:
    return "\n".join(_log_handler.records)


def clear_logs() -> None:
    _log_handler.records.clear()


def setup_file_logging() -> None:
    global _file_logging_configured
    if _file_logging_configured:
        return
    try:
        addon_path = os.path.dirname(__file__)
        log_path = os.path.join(addon_path, LOG_FILE_NAME)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
        )
        logger.addHandler(file_handler)
        _file_logging_configured = True
    except Exception:
        pass


def connect_log_signal(slot) -> None:
    try:
        _get_log_signal().new_record.connect(slot)
    except Exception:
        pass


def disconnect_log_signal(slot) -> None:
    try:
        if _log_signal is not None:
            _log_signal.new_record.disconnect(slot)
    except Exception:
        pass
