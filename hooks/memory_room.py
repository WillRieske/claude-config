"""How much memory the machine has free right now. Phase 1 of the memory check only reads
it, for the time log's `run` lines; phase 2 adds the ledger and the answer to "may this
run start".

Windows: one `GlobalMemoryStatusEx` call (83 microseconds, measured 2026-12-24).
Linux: `/proc/meminfo`. Elsewhere: not known.

Design: docs/superpowers/specs/Plan written/2026-12-24-run-memory-check-design.md
"""

import os
from dataclasses import dataclass
from pathlib import Path

MEMINFO = Path("/proc/meminfo")


@dataclass(frozen=True)
class MemoryReading:
    """The machine's memory at one moment."""

    available_mb: int  # physical memory a new process can get without paging
    memory_load: int  # percent of physical memory in use
    commit_gb: float  # memory promised to processes (it can exceed physical memory)


def parse_meminfo(text: str) -> MemoryReading | None:
    """The reading in `/proc/meminfo` text, or None when a field is missing or the text
    cannot be trusted (MemTotal is not positive, or MemAvailable exceeds it)."""
    fields: dict[str, int] = {}
    for line in text.splitlines():
        name, _, value = line.partition(":")
        parts = value.split()
        if parts and parts[0].isdigit():
            fields[name.strip()] = int(parts[0])  # kB
    try:
        total, available, committed = fields["MemTotal"], fields["MemAvailable"], fields["Committed_AS"]
    except KeyError:
        return None
    if total <= 0 or available > total:
        return None
    return MemoryReading(
        available_mb=available // 1024,
        memory_load=round(100 * (total - available) / total),
        commit_gb=round(committed / 1024 / 1024, 1),
    )


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GlobalMemoryStatusEx.restype = wintypes.BOOL
    _kernel32.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(_MemoryStatus),)

    def _read() -> MemoryReading | None:
        """The reading from GlobalMemoryStatusEx; None when the call fails."""
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not _kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return MemoryReading(
            available_mb=status.ullAvailPhys // 2**20,
            memory_load=int(status.dwMemoryLoad),
            commit_gb=round((status.ullTotalPageFile - status.ullAvailPageFile) / 2**30, 1),
        )

else:

    def _read() -> MemoryReading | None:
        """The reading from `/proc/meminfo`; None where there is no such file."""
        if not MEMINFO.is_file():
            return None
        return parse_meminfo(MEMINFO.read_text(encoding="utf-8", errors="replace"))


def read_memory() -> MemoryReading | None:
    """The machine's memory now, or None when it cannot be read. Never raises."""
    try:
        return _read()
    except Exception:
        return None
