"""Release notes come from CHANGES.md (packaging/release_notes.py, used by the release build)."""

import importlib.util
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402

_spec = importlib.util.spec_from_file_location("release_notes", os.path.join(ROOT, "packaging", "release_notes.py"))
release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(release_notes)

SAMPLE = """# What's new

Intro text.

## 2.1.0 (next version)

- Coming soon

## 2.0.0

- **Big thing** — with a dash
- Small thing

## Older notes

- not a version

## 1.9.0

- Old thing
"""


class ReleaseNotesTests(unittest.TestCase):
    def test_section(self):
        heading, body = release_notes.section(SAMPLE, "2.0.0")
        self.assertEqual(heading, "## 2.0.0")
        self.assertEqual(body, "- **Big thing** — with a dash\n- Small thing")

    def test_stops_at_any_heading(self):
        self.assertEqual(release_notes.section(SAMPLE, "2.1.0")[1], "- Coming soon")
        self.assertEqual(release_notes.section(SAMPLE, "1.9.0")[1], "- Old thing")

    def test_no_partial_matches(self):
        self.assertEqual(release_notes.section(SAMPLE, "2.0"), (None, ""))
        self.assertEqual(release_notes.section(SAMPLE, "1.0.0"), (None, ""))

    def test_notes_end_with_how_to_install(self):
        self.assertTrue(release_notes.notes(SAMPLE, "2.0.0").startswith("- **Big thing**"))
        self.assertTrue(release_notes.notes(SAMPLE, "2.0.0").endswith(release_notes.INSTALL + "\n"))
        self.assertEqual(release_notes.notes(SAMPLE, "3.0.0"), release_notes.INSTALL + "\n")

    def test_writes_utf8_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "notes.md")
            self.assertEqual(release_notes.main(["x", "1.2.0", out]), 0)
            with open(out, encoding="utf-8") as f:
                self.assertIn("5-day forecast", f.read())

    def test_this_version_has_notes(self):
        # A version bump needs a section in CHANGES.md for the new version (without "(next version)"),
        # so every release page says in plain words what's new.
        with open(release_notes.CHANGES, encoding="utf-8") as f:
            text = f.read()
        heading, body = release_notes.section(text, server.VERSION)
        self.assertIsNotNone(heading, f"CHANGES.md has no '## {server.VERSION}' section")
        self.assertTrue(body, f"CHANGES.md's {server.VERSION} section is empty")
        self.assertNotIn(release_notes.NEXT_MARK, heading, "remove '(next version)' when releasing it")

    def test_newest_first(self):
        with open(release_notes.CHANGES, encoding="utf-8") as f:
            versions = [tuple(map(int, m.group(1).split("."))) for m in
                        (release_notes.HEADING.match(line) for line in f) if m]
        self.assertEqual(versions, sorted(versions, reverse=True))


if __name__ == "__main__":
    unittest.main()
