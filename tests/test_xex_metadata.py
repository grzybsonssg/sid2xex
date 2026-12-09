from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.sidload import load_tune
from src.xex import screen_data


class XexMetadataTests(unittest.TestCase):
    def test_reads_fixed_width_metadata_and_renders_it_in_atari_screen_codes(self):
        header = bytearray(124)
        header[:6] = b"PSID\x00\x02"
        header[12:18] = b"\x10\x03\x00\x02\x00\x01"
        title = "Voyage — étude".ljust(31) + "!"
        header[22:54] = title.encode("cp1252")
        header[54:61] = b"D\xe9n\x00xxx"
        header[86:92] = b"\xa9 1985"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.sid"
            path.write_bytes(header)
            metadata = load_tune(path, 1).metadata

        self.assertEqual((metadata.title, metadata.author, metadata.released, metadata.songs),
                         (title, "Dén", "© 1985", 2))
        data, clock_offset = screen_data("test", metadata, 1)
        rows = [bytes(int(code[1:], 16) for code in row.split()[-1].split(",")) for row in data.splitlines()]
        self.assertEqual([len(row) for row in rows], [40] * 5)
        text = ["".join(chr(code + 32 if code < 64 else code) for code in row).strip() for row in rows]
        self.assertEqual(text[:4], ["Voyage - etude".ljust(31) + "!", "Den", "(c) 1985",
                                    "Podutwor 2/2".ljust(24) + "Czas 000:00"])
        self.assertEqual(b"".join(rows)[clock_offset:clock_offset + 6], b"\x10\x10\x10\x1a\x10\x10")
