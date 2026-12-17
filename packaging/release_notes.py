"""Release notes for one version, taken from CHANGES.md (the user-facing "What's new").

    python packaging/release_notes.py 1.6.0 notes.md [--strict]

writes that version's section, plus how to install, to notes.md. The release build passes the
file to `gh release create --notes-file`, and GitHub's list of merged pull requests follows it.
If CHANGES.md has no section for the version, only the install line is written. With --strict
(used when the build publishes a release) that, an empty section or a heading still marked
"(next version)" is an error instead, so no release goes out without its notes.
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CHANGES = os.path.join(os.path.dirname(HERE), "CHANGES.md")
HEADING = re.compile(r"^##\s+v?(\d+\.\d+(?:\.\d+)?)\b(.*)$")
NEXT_MARK = "(next version)"  # on a section written before its version is released
INSTALL = ("**To install or update:** download `DeskPulse-Setup.exe` below and run it. "
           "Updating keeps your settings, to-do list and Gmail connection.")


def section(text, version):
    """(heading, body) of `## <version>` in text, or (None, "") if there's no such section."""
    heading, lines = None, []
    for line in text.splitlines():
        m = HEADING.match(line)
        if m:
            if heading is not None:
                break
            if m.group(1) == version:
                heading = line
            continue
        if line.startswith("## ") and heading is not None:
            break
        if heading is not None:
            lines.append(line)
    return heading, "\n".join(lines).strip()


def notes(text, version):
    body = section(text, version)[1]
    return (body + "\n\n" if body else "") + INSTALL + "\n"


def problem(text, version):
    """Why this version's notes aren't ready to publish, or None."""
    heading, body = section(text, version)
    if heading is None:
        return f"CHANGES.md has no '## {version}' section"
    if not body:
        return f"CHANGES.md's {version} section is empty"
    if NEXT_MARK in heading:
        return f"CHANGES.md's {version} heading still says {NEXT_MARK}"
    return None


def main(argv):
    strict = "--strict" in argv
    args = [a for a in argv[1:] if a != "--strict"]
    if len(args) != 2:
        print(__doc__.strip())
        return 2
    version, out = args
    with open(CHANGES, encoding="utf-8") as f:
        text = f.read()
    why = problem(text, version)
    if why and strict:
        print(f"error: {why}", file=sys.stderr)
        return 1
    with open(out, "w", encoding="utf-8") as f:  # UTF-8 whatever the console uses
        f.write(notes(text, version))
    if why:
        print(f"note: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
