import os

import memory_room
import pytest
from memory_room import MemoryReading

MEMINFO = """MemTotal:       16000000 kB
MemFree:          500000 kB
MemAvailable:    4000000 kB
Committed_AS:   20971520 kB
"""


class TestParseMeminfo:
    def test_a_full_file(self):
        """When the text has the three fields, parse_meminfo should return the reading.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Act
        result = memory_room.parse_meminfo(MEMINFO)

        # Assert
        assert result == MemoryReading(available_mb=3906, memory_load=75, commit_gb=20.0)

    @pytest.mark.parametrize("missing", ["MemTotal", "MemAvailable", "Committed_AS"])
    def test_a_field_is_missing(self, missing: str):
        """When one of the three fields is missing, parse_meminfo should return None.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Arrange
        text = "".join(line + "\n" for line in MEMINFO.splitlines() if not line.startswith(missing + ":"))

        # Act
        result = memory_room.parse_meminfo(text)

        # Assert
        assert result is None

    def test_a_total_of_zero(self):
        """When MemTotal is 0, parse_meminfo should return None.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Act
        result = memory_room.parse_meminfo(MEMINFO.replace("16000000", "0"))

        # Assert
        assert result is None

    def test_available_exceeds_total(self):
        """When MemAvailable is larger than MemTotal, parse_meminfo should return None.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Arrange
        text = MEMINFO.replace("4000000", "17000000")

        # Act
        result = memory_room.parse_meminfo(text)

        # Assert
        assert result is None

    def test_a_value_that_is_not_a_number(self):
        """When a value is not a number, parse_meminfo should return None.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Arrange
        text = MEMINFO.replace("4000000 kB", "lots kB")

        # Act
        result = memory_room.parse_meminfo(text)

        # Assert
        assert result is None

    def test_windows_line_endings(self):
        """When the text has Windows line endings, parse_meminfo should return the same reading.

        Function under test: :func:`memory_room.parse_meminfo`
        """
        # Arrange
        text = MEMINFO.replace("\n", "\r\n")

        # Act
        result = memory_room.parse_meminfo(text)

        # Assert
        assert result == MemoryReading(available_mb=3906, memory_load=75, commit_gb=20.0)


class TestReadMemory:
    @pytest.mark.skipif(os.name != "nt" and not os.path.exists("/proc/meminfo"), reason="no memory reader here")
    def test_on_this_machine(self):
        """When the platform has a reader, read_memory should return plausible numbers.

        Function under test: :func:`memory_room.read_memory`
        """
        # Act
        result = memory_room.read_memory()

        # Assert
        assert result is not None
        assert result.available_mb > 0
        assert 0 <= result.memory_load <= 100
        assert result.commit_gb > 0

    def test_the_reader_fails(self, monkeypatch):
        """When the platform's reader raises, read_memory should return None.

        Function under test: :func:`memory_room.read_memory`
        """
        # Arrange
        def broken() -> MemoryReading:
            raise OSError("no")

        monkeypatch.setattr(memory_room, "_read", broken)

        # Act
        result = memory_room.read_memory()

        # Assert
        assert result is None
