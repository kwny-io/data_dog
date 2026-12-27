"""Compatibility exports for data_dog.fleet.operations."""

from ..fleet.operations import (
    LEASE_SECONDS,
    Profile,
    claim,
    describe,
    device_key,
    get_device,
    heartbeat,
    history,
    ingest,
    register,
)

__all__ = [
    "LEASE_SECONDS",
    "Profile",
    "claim",
    "describe",
    "device_key",
    "get_device",
    "heartbeat",
    "history",
    "ingest",
    "register",
]
