#!/usr/bin/env python3
"""Load a sid2xex binary via Atari DOS 2.0S and compare its POKEY trace."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
from struct import pack, unpack_from
from subprocess import DEVNULL, Popen, TimeoutExpired
from tempfile import TemporaryDirectory
from time import monotonic, sleep


TEST_NAME = "VERIFY.XEX"
PAL_FRAME = 35568


def make_test_disk(master, program, output):
    disk = bytearray(master.read_bytes())
    if len(disk) != 16 + 720 * 128 or unpack_from("<HHH", disk) != (0x0296, 5760, 128):
        raise ValueError("Expected a 90 KiB DOS 2.0S ATR with 128-byte sectors")
    vtoc = 16 + 359 * 128
    directory = 16 + 360 * 128
    if disk[vtoc] != 2:
        raise ValueError("Expected a DOS 2 VTOC")

    slot = None
    for i in range(64):
        offset = directory + i * 16
        name = bytes(disk[offset + 5:offset + 16])
        if disk[offset] == 0:
            if slot is None:
                slot = i
            break
        if name == b"AUTORUN SYS":
            # Keep the copied disk at the DOS menu. Do not reclaim its sectors.
            disk[offset] = 0x80
        if disk[offset] & 0x80 and slot is None:
            slot = i
        if name == b"VERIFY  XEX" and disk[offset] & 0x40:
            raise ValueError(f"DOS image already contains {TEST_NAME}")
    if slot is None:
        raise ValueError("DOS directory has no free slot")

    code = program.read_bytes()
    needed = (len(code) + 124) // 125
    free = [s for s in range(4, 720) if not 360 <= s <= 368
            and disk[vtoc + 10 + s // 8] & (0x80 >> (s % 8))][:needed]
    free_count = unpack_from("<H", disk, vtoc + 3)[0]
    if not needed or len(free) != needed or free_count < needed:
        raise ValueError("DOS disk has insufficient free space for the program")
    for i, sector in enumerate(free):
        block = code[i * 125:(i + 1) * 125]
        next_sector = free[i + 1] if i + 1 < needed else 0
        start = 16 + (sector - 1) * 128
        link = bytes([(slot << 2) | (next_sector >> 8), next_sector & 255, len(block)])
        disk[start:start + 128] = block.ljust(125, b"\x00") + link
        disk[vtoc + 10 + sector // 8] &= ~(0x80 >> (sector % 8))
    disk[vtoc + 3:vtoc + 5] = pack("<H", free_count - needed)
    entry = directory + slot * 16
    disk[entry:entry + 16] = pack("<BHH11s", 0x42, needed, free[0], b"VERIFY  XEX")
    output.write_bytes(disk)


@contextmanager
def bridge_session(server, directory):
    from altirra_bridge import AltirraBridge

    log = directory / "bridge.stderr"
    with log.open("wb") as stderr:
        process = Popen([str(server), "--bridge=tcp:127.0.0.1:0", "--memory=64K"],
                        cwd=directory, stdin=DEVNULL, stdout=DEVNULL, stderr=stderr)
        try:
            deadline = monotonic() + 10
            while process.poll() is None and monotonic() < deadline:
                output = log.read_text()
                match = re.search(r"token-file: (\S+)", output)
                if match and Path(match[1]).is_file():
                    with AltirraBridge.from_token_file(match[1]) as bridge:
                        bridge.pause()
                        yield bridge
                        bridge.quit()
                    break
                sleep(0.05)
            else:
                raise RuntimeError(f"AltirraBridge did not start: {log.read_text()}")
        finally:
            try:
                process.wait(timeout=2)
            except TimeoutExpired:
                process.terminate()
                process.wait(timeout=2)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def registers_equal(trace, writes, frames, stereo):
    chips = [bytearray(row[:9]) for row in trace["initial"]]
    previous_tick = None
    update = []

    def compare(events, index):
        start, end = events[0]["tick"], events[-1]["tick"]
        if previous_tick is not None:
            require(round((start - previous_tick) / PAL_FRAME) == 1,
                    f"Invalid PAL frame cadence at update {index}")
        sequence = [[], []]
        for event in events:
            chip, reg, value = event["chip"] - 1, event["reg"], event["value"]
            require(0 <= chip < len(chips), f"Unexpected POKEY number {chip + 1}")
            chips[chip][reg] = value
            sequence[chip].append((reg, value))
        if stereo:
            require(sequence[0] == sequence[1], f"Stereo writes differ at frame {index}")
        elif len(chips) == 2:
            require(not sequence[1], f"Mono player wrote to POKEY 2 at frame {index}")
        if index < len(frames):
            for chip in chips[:2 if stereo else 1]:
                require(chip == frames[index],
                        f"Frame {index}: POKEY {chip.hex()} != reference {frames[index].hex()}")
        return start, end - start

    groups, longest_update = 0, 0
    for event in writes:
        if event["reg"] > 8:
            continue
        if update and event["tick"] - update[-1]["tick"] > PAL_FRAME // 2:
            previous_tick, elapsed = compare(update, groups)
            longest_update = max(longest_update, elapsed)
            groups += 1
            update = []
        update.append(event)
    if update:
        _, elapsed = compare(update, groups)
        longest_update = max(longest_update, elapsed)
        groups += 1
    require(len(frames) <= groups <= len(frames) + 1,
            f"Expected {len(frames)} complete updates, got {groups}")
    return longest_update


def verify(bridge, disk, executable, frames, loop_start, binary_stereo, hardware_stereo):
    bridge.config("stereo", "on" if hardware_stereo else "off")
    bridge.mount(0, str(disk), mode="ro")
    bridge.cold_reset()
    bridge.frame(350)
    require(any("VERSION 2.0S" in row for row in bridge.screen_text()), "DOS 2.0S menu did not boot")
    memlo = bridge.peek16(0x02E7)
    require(memlo <= 0x2000, f"MEMLO ${memlo:04X} overlaps the player buffer")

    bridge.key("L")
    bridge.key("RETURN")
    bridge.frame(25)
    require(any("LOAD FROM" in row for row in bridge.screen_text()), "DOS binary-load prompt did not open")
    bp = bridge.bp_set(executable.runad)
    result = bridge.type(f"D1:{TEST_NAME}")
    require(not result["skipped"], "Altirra skipped characters in the DOS filename")
    bridge.key("RETURN")
    bridge.frame(900)
    runad = bridge.peek16(0x02E0)
    require(runad == executable.runad and int(bridge.regs()["PC"][1:], 16) == runad,
            "DOS did not reach the executable's RUNAD")
    for segment in executable.segments:
        if segment.start >= memlo:
            loaded = bridge.memdump(segment.start, len(segment))
            require(loaded == segment.data, f"DOS loaded different bytes at ${segment.start:04X}")
    bridge.bp_clear(bp)

    expected = frames if loop_start < 0 else frames + frames[loop_start:]
    trace = bridge.pokey_trace_start()
    writes = []
    for first in range(0, len(expected) + 1, 512):
        bridge.frame(min(512, len(expected) + 1 - first))
        while True:
            batch = bridge.pokey_trace_read()
            require(batch["valid"] and not batch["dropped"], "Altirra POKEY trace lost writes")
            writes.extend(batch["events"])
            if not batch["queued"]:
                break
    bridge.pokey_trace_stop()
    burst_cycles = registers_equal(trace, writes, expected, binary_stereo and hardware_stereo)
    initialized = {event["chip"] for event in writes if event["reg"] == 15 and event["value"] == 3}
    required = {1, 2} if binary_stereo and hardware_stereo else {1}
    require(required <= initialized, "Missing SKCTL=$03 at startup")

    if loop_start >= 0:
        bridge.key("ESC")
    bridge.frame(30)
    pc = int(bridge.regs()["PC"][1:], 16)
    require(not any(seg.start <= pc <= seg.end for seg in executable.segments if seg.start >= 0x2000),
            "The executable did not return to DOS")
    require(any("SELECT ITEM OR RETURN FOR MENU" in row for row in bridge.screen_text()),
            "DOS did not return to its menu")
    for chip in range(1, 3 if hardware_stereo else 2):
        pokey = bridge.pokey(chip)
        require(all(int(pokey[f"AUDC{i}"][1:], 16) & 15 == 0 for i in range(1, 5)),
                f"POKEY {chip} still audible after DOS return")
    return {"hardware": "dual POKEY" if hardware_stereo else "single POKEY",
            "dos": "2.0S", "memlo": f"${memlo:04X}", "runad": f"${runad:04X}",
            "frames_matched": len(expected), "max_register_write_span_cycles": burst_cycles,
            "total_pokey_writes": len(writes), "returned_to_dos": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, type=Path)
    parser.add_argument("--dos", required=True, type=Path)
    parser.add_argument("xex", type=Path)
    args = parser.parse_args()
    try:
        from altirra_bridge import BridgeError
        from altirra_bridge.loader import load_xex
    except ImportError as error:
        parser.exit(1, f"verify_altirra: add sdk/python from AltirraBridge to PYTHONPATH ({error})\n")
    try:
        executable = load_xex(args.xex)
        require(executable.runad is not None, "Missing XEX RUNAD vector")
        stem = args.xex.stem
        raw = args.xex.with_name(f"{stem}_ref.sapr").read_bytes()
        data = args.xex.with_name(f"{stem}_data.asm").read_text()
        loop_start = int(re.search(r"(?m)^LOOP_FRAME\s*=\s*(-?\d+)", data)[1])
        binary_stereo = re.search(r"(?m)^MUSIC_STEREO\s*=\s*([01])", data)[1] == "1"
        require(raw and len(raw) % 9 == 0 and -1 <= loop_start < len(raw) // 9,
                "Invalid reference SAP-R stream or loop frame")
        frames = [raw[i:i + 9] for i in range(0, len(raw), 9)]
        with TemporaryDirectory(prefix="sid2xex-altirra-") as temp:
            directory = Path(temp)
            disk = directory / "test.atr"
            make_test_disk(args.dos, args.xex, disk)
            with bridge_session(args.server.resolve(strict=True), directory) as bridge:
                results = [verify(bridge, disk, executable, frames, loop_start, binary_stereo, stereo)
                           for stereo in (False, True)]
        evidence = {"xex_sha256": sha256(args.xex.read_bytes()).hexdigest(), "runs": results}
        print(json.dumps(evidence, indent=2))
    except (OSError, ValueError, RuntimeError, BridgeError) as error:
        parser.exit(1, f"verify_altirra: {error}\n")


if __name__ == "__main__":
    main()
