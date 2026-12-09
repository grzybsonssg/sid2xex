"""Pack SAP-R frames, assemble the library and wrappers, and verify 6502 playback."""

from dataclasses import dataclass
from math import ceil
from pathlib import Path
import re
from struct import unpack_from
import subprocess
from unicodedata import combining, normalize
import wave

import numpy as np
from py65.devices.mpu6502 import MPU


SOURCE_DIR = Path(__file__).resolve().parent
RAM_START = 0x2000
RAM_END = 0x9C00  # Below the standard screen with the BASIC ROM enabled.
ATARI_FRAME_CYCLES = 35568
ATARI_CLOCK_HZ = 1773447
ATARI_FRAME_TIME = ATARI_FRAME_CYCLES / ATARI_CLOCK_HZ
SCREEN_WIDTH = 40
SCREEN_REGISTERS = (0x022F, 0x0230, 0x0231, 0x026F, 0x02C5, 0x02C6, 0x02C7, 0x02C8, 0x02F3, 0x02F4)
SCREEN_REPLACEMENTS = str.maketrans({"©": "(c)", "‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})

WRAPPER = """; Standalone Atari PAL player, invoked via RUNAD.
ZP_BASE = $80
BUF     = $2000
RTCLOK2 = $14
CH      = $02fc
PAL_FRAME_CYCLES = {frame_cycles}
PAL_CLOCK_HZ    = {clock_hz}

    org BUF + 9 * 256
xex_start
    cld
    lda #$ff
    sta CH
    lda #START_SEGMENT
    jsr music_init
    jsr xex_wait_frame
    jsr xex_show_screen
    jmp xex_update
xex_wait
    jsr xex_wait_frame
xex_update
    jsr xex_frame
xex_after_frame
    bcs xex_exit
    lda CH
    cmp #$ff
    beq xex_wait
xex_exit
    lda #0
    sta $d201
    sta $d203
    sta $d205
    sta $d207
    .if MUSIC_STEREO
    sta $d211
    sta $d213
    sta $d215
    sta $d217
    .endif
    jsr xex_restore_screen
    lda #$ff
    sta CH
    rts

xex_wait_frame
    lda RTCLOK2
xex_poll
    cmp RTCLOK2
    beq xex_poll
    rts

xex_frame
    lda music_ended
    beq xex_play
    .if LOOP_FRAMES
    lda #1
    jsr music_init
    .else
    sec
    rts
    .endif
xex_play
    jsr music_play
xex_play_return
    jsr xex_tick_clock
    clc
    rts

{screen_code}
    icl '{name}_player.asm'

    ; Keep ANTIC's list and all five text rows inside one page.
    org (* + $ff) & $ff00
xex_display_list
    .byte $70,$70,$70,$70,$70,$70,$70,$70,$70,$70
    .byte $42
    .word xex_screen_text
    .byte $02,$02,$70,$02,$70,$02,$41
    .word xex_display_list
xex_screen_text
{screen_rows}
xex_clock_digits = xex_screen_text + {clock_offset}
    run xex_start
"""

SAP_WRAPPER = """ZP_BASE = $80
BUF     = $2000
SAP_EXPORT = {standalone}
    org BUF + 9 * 256
sap_init
    lda #START_SEGMENT
    jmp music_init
sap_player
    lda music_ended
    beq sap_play
    .if LOOP_FRAMES && (INTRO_FRAMES || SAP_EXPORT)
    .if SAP_EXPORT = 0
    lda sap_started_loop
    bne sap_done
    inc sap_started_loop
    .endif
    lda #1
    jsr music_init
    .else
    .if SAP_EXPORT
    lda #0
    sta $d201
    sta $d203
    sta $d205
    sta $d207
    .if MUSIC_STEREO
    sta $d211
    sta $d213
    sta $d215
    sta $d217
    .endif
    .endif
    rts
    .endif
sap_play
    jmp music_play
    .if SAP_EXPORT = 0
sap_done
    rts
sap_started_loop .byte 0
    .endif
    icl '{name}_player.asm'
"""


def run(command, directory):
    process = subprocess.run(command, cwd=directory, text=True, capture_output=True)
    if process.returncode:
        raise ValueError(f"{command[0]} failed: {(process.stdout + process.stderr).strip()}")
    return process.stdout


def pack(lzss, stream, destination):
    if not len(stream):
        destination.write_bytes(b"")
        return
    if len(stream) > 65535:
        raise ValueError("An LZSS segment can contain at most 65535 frames")
    source = destination.with_suffix(".rsap")
    source.write_bytes(b"SAP\r\nTYPE R\r\n\r\n" + stream.tobytes())
    run([lzss, "-6", "-e", "-q", source.name, destination.name], destination.parent)
    source.unlink()


def screen_text(text):
    characters = normalize("NFKD", text.translate(SCREEN_REPLACEMENTS))
    ascii_text = "".join(c if c.isprintable() else " " for c in characters if not combining(c))
    return ascii_text.encode("ascii", errors="replace").decode("ascii")


def screen_codes(text):
    return [ord(c) - 0x20 if c < "\x60" else ord(c) for c in text]


def screen_data(name, metadata, subsong):
    title = screen_text(metadata.title) if metadata else ""
    author = screen_text(metadata.author) if metadata else ""
    released = screen_text(metadata.released) if metadata else ""
    status = f"Podutwor {subsong + 1}/{metadata.songs}" if metadata else ""
    prefix = status.ljust(24) + "Czas "
    fields = [title.strip() or screen_text(name), author, released]
    rows = [field[:SCREEN_WIDTH].center(SCREEN_WIDTH) for field in fields]
    rows += [(prefix + "000:00").ljust(SCREEN_WIDTH), "Dowolny klawisz - powrot".center(SCREEN_WIDTH)]
    assembly = "\n".join("    .byte " + ",".join(f"${code:02x}" for code in screen_codes(row)) for row in rows)
    return assembly, len(fields) * SCREEN_WIDTH + len(prefix)


def emit(directory, name, frames, loop_start, stereo, lzss, *, metadata=None, subsong=0):
    split = len(frames) if loop_start is None else loop_start
    intro, loop = frames[:split], frames[split:]
    for role, stream in (("intro", intro), ("loop", loop)):
        pack(lzss, stream, directory / f"{name}_{role}.lzss")

    data = f"""; SAP-R register values and segment addresses for {name}.
AUDCTL        = ${int(frames[0, 8]):02x}
FRAMES        = {len(frames)}
LOOP_FRAME    = {loop_start if loop_start is not None else -1}
INTRO_FRAMES  = {len(intro)}
LOOP_FRAMES   = {len(loop)}
START_SEGMENT = {int(not len(intro))}
MUSIC_STEREO  = {int(stereo)}

INTRO_DATA
    .if INTRO_FRAMES
    ins '{name}_intro.lzss'
    .endif
INTRO_END
LOOP_DATA
    .if LOOP_FRAMES
    ins '{name}_loop.lzss'
    .endif
LOOP_END
"""
    (directory / f"{name}_data.asm").write_text(data, encoding="ascii")
    decoder = (SOURCE_DIR / "player.asm").read_text(encoding="ascii")
    license_text = (SOURCE_DIR / "LZSS_LICENSE.txt").read_text(encoding="utf-8")
    comments = "\n".join(f"; {line}" for line in license_text.splitlines())
    player = f"{decoder}\n{comments}\n\n    icl '{name}_data.asm'\n"
    (directory / f"{name}_player.asm").write_text(player, encoding="utf-8")
    screen_code = (SOURCE_DIR / "xex_screen.asm").read_text(encoding="ascii")
    screen_rows, clock_offset = screen_data(name, metadata, subsong)
    wrapper = WRAPPER.format(name=name, frame_cycles=ATARI_FRAME_CYCLES, clock_hz=ATARI_CLOCK_HZ,
                             screen_code=screen_code, screen_rows=screen_rows, clock_offset=clock_offset)
    (directory / f"{name}_xex.asm").write_text(wrapper, encoding="ascii")
    (directory / f"{name}_ref.sapr").write_bytes(frames.tobytes())


def assemble(mads, directory, source, out):
    labels = f"{out}.lab"
    run([mads, source, f"-o:{out}", f"-t:{labels}", "-s"], directory)
    symbols = {}
    for line in (directory / labels).read_text(encoding="ascii").splitlines():
        row = line.split()
        if len(row) == 3 and row[0] == "00":
            address, symbol = row[1:]
            symbols[symbol.lower()] = int(address, 16)
    return symbols


def sap_tag(text):
    ascii_text = screen_text(text).replace('"', "'")
    return re.sub(r"[^ -_a-z|]", "?", ascii_text).strip() or "<?>"


def write_sap(mads, directory, name, destination, *, frames=None, loop=False, stereo=False, metadata=None):
    source = f"{name}_sap.asm"
    standalone = frames is not None
    wrapper = SAP_WRAPPER.format(name=name, standalone=int(standalone))
    (directory / source).write_text(wrapper, encoding="ascii")
    binary = f"{name}_sap_player.xex"
    labels = assemble(mads, directory, source, binary)
    tags = ["SAP"]
    if metadata is not None:
        year = re.search(r"\b[0-9]{4}\b", metadata.released)
        tags.extend((f'AUTHOR "{sap_tag(metadata.author)}"', f'NAME "{sap_tag(metadata.title or name)}"',
                     f'DATE "{year[0] if year else "<?>"}"'))
    tags.extend(("TYPE B", "SONGS 1", "FASTPLAY 312",
                 f"INIT {labels['sap_init']:04X}", f"PLAYER {labels['sap_player']:04X}"))
    if stereo:
        tags.append("STEREO")
    if standalone:
        seconds, milliseconds = divmod(round(frames * ATARI_FRAME_TIME * 1000), 1000)
        duration = f"{seconds // 60:02d}:{seconds % 60:02d}.{milliseconds:03d}"
        tags.append(f"TIME {duration}{' LOOP' if loop else ''}")
    header = "\r\n".join(tags) + ("\r\n" if standalone else "\r\n\r\n")
    (directory / destination).write_bytes(header.encode("ascii") + (directory / binary).read_bytes())


def render_pokey(mads, asapconv, directory, name, frames, *, mute=()):
    sap = f"{name}_preview.sap"
    write_sap(mads, directory, name, sap)
    seconds = ceil((frames + 2) * ATARI_FRAME_TIME)
    command = [asapconv, "-o", "render.wav", "-t", f"{seconds // 60:02d}:{seconds % 60:02d}"]
    if mute:
        command.append("--mute=" + ",".join(map(str, mute)))
    run([*command, sap], directory)
    with wave.open(str(directory / "render.wav"), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (44100, 1, 2):
            raise ValueError("Expected ASAP PCM output at 44100 Hz in mono")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")


class AtariBus(list):
    def __init__(self):
        super().__init__([0] * 65536)
        self.tick = 0
        self.writes = []

    def __getitem__(self, address):
        if address == 0x14:
            self.tick += 1
            return self.tick & 255
        return super().__getitem__(address)

    def __setitem__(self, address, value):
        super().__setitem__(address, value)
        if isinstance(address, int) and 0xD200 <= address <= 0xD21F:
            self.writes.append((address, value))


def load_xex(path, bus):
    raw = path.read_bytes()
    if not raw.startswith(b"\xff\xff"):
        raise ValueError("XEX is missing its binary load marker")
    offset, ranges = 2, []
    while offset < len(raw):
        if raw[offset:offset + 2] == b"\xff\xff":
            offset += 2
        if offset + 4 > len(raw):
            raise ValueError("Incomplete XEX segment header")
        start, end = unpack_from("<HH", raw, offset)
        size = end - start + 1
        offset += 4
        if size <= 0 or offset + size > len(raw):
            raise ValueError("Incomplete XEX segment")
        if (start, end) != (0x02E0, 0x02E1):
            if not RAM_START <= start <= end < RAM_END:
                raise ValueError(f"XEX segment ${start:04X}–${end:04X} outside the DOS playback area")
            ranges.append((start, end))
        bus[start:end + 1] = raw[offset:offset + size]
        offset += size
    runad = bus[0x02E0] | (bus[0x02E1] << 8)
    if not any(start <= runad <= end for start, end in ranges):
        raise ValueError("RUNAD does not point inside a loaded segment")
    return runad, ranges


@dataclass(frozen=True)
class Verification:
    frames: int
    cycles: np.ndarray
    play_cycles: np.ndarray
    runad: int
    ranges: list


def verify(path, labels, reference, loop_start, stereo):
    bus = AtariBus()
    runad, ranges = load_xex(path, bus)
    if runad != labels["xex_start"]:
        raise ValueError("RUNAD does not point to the wrapper entry")
    cpu = MPU(memory=bus, pc=runad)
    return_pc = 0x1000
    cpu.stPushWord(return_pc - 1)
    saved_screen = tuple(range(1, len(SCREEN_REGISTERS) + 1))
    for address, value in zip(SCREEN_REGISTERS, saved_screen):
        bus[address] = value
    clock = labels.get("xex_clock_digits")
    previous_seconds = -1

    length = len(reference)
    target = length if loop_start is None else length + length - loop_start
    cycles = []
    played = []
    frame_cycles = play_start = 0
    for _ in range((target + 4) * 400):
        if cpu.pc == labels["xex_frame"]:
            frame_cycles = cpu.processorCycles
        if cpu.pc == labels["music_play"]:
            play_start = cpu.processorCycles
        if cpu.pc == labels["xex_play_return"]:
            played.append(cpu.processorCycles - play_start)
        if cpu.pc == labels["xex_after_frame"] and not (cpu.p & cpu.CARRY):
            index = len(cycles)
            if index >= target:
                raise ValueError("One-shot player emitted an extra frame")
            source = index if index < length else loop_start + index - length
            got = bytes(bus[0xD200:0xD209])
            if got != reference[source].tobytes() or bus[0xD20F] != 3:
                raise ValueError(f"Frame {index}, source {source}: POKEY {got.hex()} != {reference[source].tobytes().hex()}")
            primary = [(address + 16, value) for address, value in bus.writes if 0xD200 <= address <= 0xD20F]
            secondary = [(address, value) for address, value in bus.writes if address >= 0xD210]
            if secondary != (primary if stereo else []):
                raise ValueError(f"Unexpected second POKEY writes on frame {index}")
            if stereo and got != bytes(bus[0xD210:0xD219]):
                raise ValueError(f"Second POKEY state differs on frame {index}")
            if clock is not None:
                seconds = (index + 1) * ATARI_FRAME_CYCLES // ATARI_CLOCK_HZ % 60000
                if seconds != previous_seconds:
                    clock_text = screen_codes(f"{seconds // 60:03d}:{seconds % 60:02d}")
                    previous_seconds = seconds
                if bus[clock:clock + 6] != clock_text:
                    raise ValueError(f"Elapsed time display is wrong on frame {index}")
                if not index and bus[0x0230] + 256 * bus[0x0231] != labels["xex_display_list"]:
                    raise ValueError("The player did not select its display list")
            bus.writes.clear()
            cycles.append(cpu.processorCycles - frame_cycles)
            if len(cycles) == target and loop_start is not None:
                bus[0x02FC] = 0x1C  # ESC after two complete passes through the loop.
        if cpu.pc == return_pc:
            if len(cycles) != target or any(bus[0xD201:0xD208:2]) or (stereo and any(bus[0xD211:0xD218:2])):
                raise ValueError("Playback did not finish and silence the POKEY")
            if tuple(bus[address] for address in SCREEN_REGISTERS) != saved_screen:
                raise ValueError("The player did not restore the OS display")
            return Verification(target, np.asarray(cycles), np.asarray(played), runad, ranges)
        cpu.step()
    raise ValueError(f"6502 verification timed out after {len(cycles)} of {target} frames")
