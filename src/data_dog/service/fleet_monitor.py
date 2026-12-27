"""Compatibility exports for data_dog.fleet.monitor."""

from ..fleet.monitor import (
    CLOCK_TOLERANCE,
    FRESH_SECONDS,
    JOINTS,
    LABELS,
    LEGS,
    SIGNALS,
    archive_revision,
    describe_monitor,
    device_monitor,
    public_warning,
    record,
    unread_warning,
)

__all__ = [
    "CLOCK_TOLERANCE",
    "FRESH_SECONDS",
    "JOINTS",
    "LABELS",
    "LEGS",
    "SIGNALS",
    "archive_revision",
    "describe_monitor",
    "device_monitor",
    "public_warning",
    "record",
    "unread_warning",
]
