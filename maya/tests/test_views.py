"""Review images must compare like-for-like and respect occlusion."""
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from visculpt_maya import views


def decode(path):
    """Read the RGB, filter-zero PNG subset emitted by the contact sheet."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("PNG signature")
    data = data[8:]
    chunks = {}
    while data:
        length, code = struct.unpack(">I4s", data[:8])
        content = data[8:8+length]
        crc, = struct.unpack(">I", data[8+length:12+length])
        if zlib.crc32(code+content) != crc:
            raise AssertionError("PNG checksum")
        chunks[code] = content
        data = data[12+length:]
    width, height = struct.unpack(">II", chunks[b"IHDR"][:8])
    pixels = zlib.decompress(chunks[b"IDAT"])
    stride = 3*width+1
    if len(pixels) != height * stride or any(pixels[::stride]):
        raise AssertionError("Unexpected scanlines")
    return [pixels[k+1:k+stride] for k in range(0, len(pixels), stride)]


class ReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "review.png"
        self.base = [(x, y, z) for z in (0., 1.) for x, y in
                     ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        self.faces = [[0, 1, 2, 3], [4, 5, 6, 7]]

    def render(self, **changes):
        args = dict(path=self.path, points=self.base, faces=self.faces,
                    after=self.base, allow=[0, 1, 2], seeds=[1], locked=[2], max_mm=2, size=64)
        return views.render(**dict(args, **changes))

    def test_nearest_surface_wins_even_when_not_editable(self):
        for faces in (self.faces, self.faces[::-1]):
            with self.subTest(faces=faces):
                result = self.render(faces=faces)
                json.dumps(result, allow_nan=False)
                self.assertEqual(result["columns"], ["+Z", "+X", "-Z", "-X"])
                self.assertEqual(result["rows"], ["MASK", "BEFORE", "AFTER", "DELTA"])
                counts = result["mask_pixels"]
                self.assertGreater(counts["+Z"]["other"], 0)
                for name in ("seed", "allow", "lock"):
                    self.assertEqual(counts["+Z"][name], 0)
                    self.assertGreater(counts["-Z"][name], 0)
                self.assertEqual(sum(counts["+X"].values()), 0)
                self.path.unlink()

    def test_png_and_matched_framing(self):
        meta = self.render()
        rows = decode(self.path)
        self.assertEqual(len(rows), meta["height"])
        self.assertEqual(len(rows[0]), meta["width"] * 3)
        # At size 64 the first row starts at y=14 with a six-pixel gutter.
        # Row labels differ: compare the tiles, not the left-hand gutter.
        self.assertEqual([r[90:] for r in rows[84:148]], [r[90:] for r in rows[154:218]])
        self.assertEqual(meta["peak_mm"], 0)

    def test_heat_is_in_mm_and_respects_occlusion(self):
        offset = [(x, y, z+.2) for x, y, z in self.base[:4]] + self.base[4:]
        result = self.render(after=offset, allow=[0, 1, 2, 3], locked=[])
        self.assertAlmostEqual(result["peak_mm"], 2.)
        rows = decode(self.path)
        # Centre of delta image, first (+Z) and third (-Z) columns.
        for col, index in ((0, 0), (2, 255)):
            x = 30 + col*70 + 32
            self.assertEqual(rows[256][3*x:3*x+3], views._HEAT[index])

    def test_bad_inputs_never_create_output(self):
        for args in ({"after": self.base[:-1]}, {"max_mm": float("nan")},
                     {"size": 999999}, {"allow": []}, {"seeds": [2]},
                     {"seeds": [True]}, {"locked": [99]}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.render(**args)
            self.assertFalse(self.path.exists())

    def test_never_overwrite(self):
        self.path.write_bytes(b"art review")
        with self.assertRaises(FileExistsError):
            self.render()
        self.assertEqual(self.path.read_bytes(), b"art review")
