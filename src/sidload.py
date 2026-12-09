"""Read a PSID header and invoke the register capture used by the converter."""

from dataclasses import dataclass
from pathlib import Path
import subprocess

from .analyze import read_frames, read_psid_timing, SID_CLOCK_HZ


@dataclass(frozen=True)
class SidMetadata:
    title: str
    author: str
    released: str
    songs: int


@dataclass(frozen=True)
class Tune:
    clock: str
    clock_hz: int
    frame_cycles: int
    model: str
    warnings: tuple
    metadata: SidMetadata


def load_tune(path, subsong):
    with path.open("rb") as sid:
        header = sid.read(128)
    if header.startswith(b"RSID"):
        raise ValueError("RSID requires full C64 emulation, including its interrupts")
    clock, timing = read_psid_timing(path, subsong)
    version = int.from_bytes(header[4:6], "big")
    play = int.from_bytes(header[12:14], "big")
    flags = int.from_bytes(header[118:120], "big") if version > 1 else 0
    if version >= 3 and header[122] or version >= 4 and header[123] or version >= 5 and header[124:126] != b"\x00\x00":
        raise ValueError("Preprocessing a multi-SID tune requires an explicit mixdown to one SID")
    if flags & 1:
        raise ValueError("A PSID with external MUS data needs a separate C64 music player")
    if timing == "CIA" or not play:
        raise ValueError("This subsong needs interrupt timing from a C64 trace (CIA or implicit play address)")
    if flags & 2:
        raise ValueError("This PSID requires PlaySID-specific playback, which siddump cannot reproduce")

    warnings = []
    if clock is None:
        clock = "pal"
        warnings.append("PSID does not specify a single clock. Using PAL.")
    model = (flags >> 4) & 3
    if model in (0, 3):
        warnings.append("PSID does not specify a single SID model. Using MOS6581.")
    title, author, released = (header[i:i + 32].split(b"\0", 1)[0].decode("cp1252", errors="replace").strip()
                               for i in (22, 54, 86))
    metadata = SidMetadata(title, author, released, int.from_bytes(header[14:16], "big"))
    return Tune(clock, SID_CLOCK_HZ[clock], 19656 if clock == "pal" else 17095,
                "MOS8580" if model == 2 else "MOS6581", tuple(warnings), metadata)


def capture(siddump, sid, subsong, frames, directory):
    dump = Path(directory, "registers.bin")
    seconds = (frames + 49) // 50
    result = subprocess.run([siddump, str(sid), f"-a{subsong}", f"-t{seconds}", f"-x{dump}"],
                            capture_output=True, text=True)
    if result.returncode or not dump.exists():
        raise ValueError(f"siddump failed: {(result.stderr + result.stdout).strip()}")
    captured = read_frames(dump)
    if len(captured) != seconds * 50:
        raise ValueError(f"siddump returned {len(captured)} frames, expected {seconds * 50}")
    return captured[:frames]
