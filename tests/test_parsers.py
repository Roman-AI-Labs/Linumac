from __future__ import annotations

import unittest

from linumac.backends.parsers import parse_diagnostics, parse_xcodebuild_line


class ParserTests(unittest.TestCase):
    def test_parse_lines(self):
        d = parse_xcodebuild_line("/Users/me/App/Sources/ContentView.swift:12:5: error: cannot find 'Foo' in scope")
        self.assertIsNotNone(d)
        self.assertEqual(d.path, "/Users/me/App/Sources/ContentView.swift")
        self.assertEqual(d.line, 12)
        self.assertEqual(d.column, 5)
        self.assertEqual(d.severity, "error")
        self.assertIn("cannot find", d.message)

        w = parse_xcodebuild_line("/Users/me/App/Sources/App.swift:3: warning: unused variable 'x'")
        self.assertIsNotNone(w)
        self.assertEqual(w.line, 3)
        self.assertEqual(w.column, 0)
        self.assertEqual(w.severity, "warning")

        n = parse_xcodebuild_line("/tmp/File.swift:1:2: note: declared here")
        self.assertEqual(n.severity, "note")
        self.assertIsNone(parse_xcodebuild_line("CompileSwift normal arm64 /path/File.swift"))
        self.assertIsNone(parse_xcodebuild_line(""))

    def test_dedupe_and_limit(self):
        lines = [
            "/a/F.swift:1:1: error: boom",
            "/a/F.swift:1:1: error: boom",
            "/a/F.swift:2:1: warning: meh",
        ]
        diags = parse_diagnostics(lines)
        self.assertEqual(len(diags), 2)
        self.assertEqual(diags[0].severity, "error")
        self.assertEqual(diags[1].severity, "warning")
        self.assertEqual(len(parse_diagnostics(lines, max_count=1)), 1)


if __name__ == "__main__":
    unittest.main()
