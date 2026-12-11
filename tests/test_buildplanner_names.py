import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))

from pob_mcp.buildplanner import file_stem


def test_file_stem_rejects_windows_reserved_device_names():
    for name in (
        "CON", "con.txt", "PRN .anything", "AUX...", "NUL ", "COM0", "COM9.log",
        "LPT0", "LPT9.more", "COM¹", "COM².dat", "COM³...", "LPT¹", "LPT².foo",
        "LPT³ ", "CONIN$", "CONOUT$.txt",
    ):
        assert file_stem(name).startswith("_")

    for name in ("COM10", "LPT10", "CONSOLE", "BUILD.COM1"):
        assert not file_stem(name).startswith("_")
