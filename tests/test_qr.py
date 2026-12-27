from __future__ import annotations

import unittest

from linumac.core.qr import QRError, make_qr, qr_ascii, qr_svg


class QRTests(unittest.TestCase):
    def test_version_and_size(self):
        # 43 bytes needs version 3 (v2 L capacity is 34 bytes) -> 29 modules.
        for text, size in (("hi", 21), ("https://example.com/export/abc?token=xyz", 29), ("A" * 140, 45)):
            matrix = make_qr(text)
            n = len(matrix)
            self.assertTrue(all(len(row) == n for row in matrix))
            self.assertEqual((n - 17) % 4, 0)
            self.assertGreaterEqual(n, 21)
            if size is not None:
                self.assertEqual(n, size)

    def test_finder_patterns(self):
        matrix = make_qr("https://linumac.local/export/build?token=1234567890")
        n = len(matrix)
        for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
            for y in range(7):
                for x in range(7):
                    expected = x in (0, 6) or y in (0, 6) or (2 <= x <= 4 and 2 <= y <= 4)
                    self.assertEqual(matrix[oy + y][ox + x], expected, f"finder at {ox},{oy} cell {x},{y}")

    def test_deterministic_and_versions(self):
        text = "https://192.168.1.20:4310/export/b20261227?token=abcdef"
        self.assertEqual(make_qr(text), make_qr(text))
        self.assertEqual(make_qr("x", ecc="L"), make_qr("x", ecc="L"))
        self.assertEqual(make_qr("x", ecc="M"), make_qr("x", ecc="M"))
        # version 7+ includes version info; 140 bytes requires v7 (156-byte capacity)
        matrix = make_qr("x" * 140)
        self.assertEqual(len(matrix), 17 + 4 * 7)

    def test_too_large(self):
        with self.assertRaises(QRError):
            make_qr("A" * 1000)

    def test_svg_and_ascii(self):
        svg = qr_svg("hello")
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn("<rect", svg)
        self.assertIn("</svg>", svg)
        art = qr_ascii("hello", border=1)
        lines = art.splitlines()
        self.assertGreater(len(lines), 21)
        self.assertIn("██", art)

    def test_optional_decode_with_opencv(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("opencv not installed")
        for text in (
            "hi",
            "https://192.168.1.20:4310/export/b20261227?token=abcdef",
            "A" * 140,
            "D" * 270,
        ):
            matrix = make_qr(text)
            n = len(matrix)
            scale, border = 8, 4
            dim = (n + border * 2) * scale
            img = np.full((dim, dim), 255, dtype=np.uint8)
            for y, row in enumerate(matrix):
                for x, val in enumerate(row):
                    if val:
                        img[(y + border) * scale:(y + border + 1) * scale,
                            (x + border) * scale:(x + border + 1) * scale] = 0
            decoded, _pts, _ = cv2.QRCodeDetector().detectAndDecode(img)
            self.assertEqual(decoded, text, f"QR decode failed for length {len(text)}")


if __name__ == "__main__":
    unittest.main()
