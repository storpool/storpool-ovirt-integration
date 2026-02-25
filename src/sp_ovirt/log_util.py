"""Logging utilities"""

# SPDX-FileCopyrightText: 2026 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

import logging
import logging.handlers
import json
from typing import Dict, Optional, Set, Union
import re

# Fields from driver parameters that should be redacted from logs
SENSITIVE_FIELDS = {"sp_auth_token"}


class SensitiveDataFilter(logging.Filter):
    """A logging filter that redacts known sensitive strings from log records."""

    def __init__(
        self, sensitive_strings: Optional[Set[str]] = None, replacement: str = "***REDACTED***"
    ):
        super().__init__()
        self.replacement = replacement
        self._sensitive: Set[str] = set()
        self._pattern: re.Pattern | None = None

        if sensitive_strings:
            self.add_sensitive(*sensitive_strings)

    def add_sensitive(self, *strings: str) -> None:
        """Add new sensitive strings at runtime."""
        new = {s for s in strings if s and s not in self._sensitive}
        if new:
            self._sensitive.update(new)
            self._rebuild_pattern()

    def add_sensitive_driver_fields(self, driver: Union[str, Dict[str, str]]) -> None:
        """Add sensitive fields to the log filter"""
        if isinstance(driver, str):
            try:
                driver_params = json.loads(driver)
            except json.JSONDecodeError as e:
                raise RuntimeError(f"Invalid driver JSON: {e}") from e
        elif isinstance(driver, dict):
            driver_params = driver
        else:
            raise RuntimeError(f"Invalid driver type: {type(driver)}")
        for k, v in driver_params.items():
            if not isinstance(v, (str, int)):
                raise RuntimeError(f"Invalid driver parameter type for {k}: must be string or int")
            if k.lower() in SENSITIVE_FIELDS:
                self.add_sensitive(str(v))

    def _rebuild_pattern(self) -> None:
        if not self._sensitive:
            self._pattern = None
            return
        # Sort longest-first to avoid partial matches shadowing longer ones
        parts = sorted((re.escape(s) for s in self._sensitive), key=len, reverse=True)
        self._pattern = re.compile("|".join(parts))

    def _scrub(self, text: str) -> str:
        if self._pattern and isinstance(text, str):
            return self._pattern.sub(self.replacement, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        # Scrub the main message and its arguments
        record.msg = self._scrub(str(record.msg))
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self._scrub(str(v)) for k, v in record.args.items()}
            else:
                record.args = tuple(self._scrub(str(a)) for a in record.args)
        # Scrub exception info if present
        if record.exc_text:
            record.exc_text = self._scrub(record.exc_text)
        return True  # Always allow the record through (just scrubbed)


def setup_logging(file_log: Optional[str] = None) -> SensitiveDataFilter:
    """Enable logging through syslog and optionally a file"""
    sensitive_filter = SensitiveDataFilter()
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addFilter(sensitive_filter)
    syslog_handler = logging.handlers.SysLogHandler(address="/dev/log")
    syslog_handler.addFilter(sensitive_filter)
    root_logger.addHandler(syslog_handler)
    if file_log:
        try:
            file_handler = logging.FileHandler(file_log)
            file_handler.setLevel(logging.DEBUG)
            formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
            file_handler.setFormatter(formatter)
            file_handler.addFilter(sensitive_filter)
            root_logger.addHandler(file_handler)
        except Exception as e:  # pylint: disable=broad-except
            root_logger.warning("Failed to set up file logging to %s: %s", file_log, e)
    return sensitive_filter
