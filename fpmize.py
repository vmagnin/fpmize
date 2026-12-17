#!/usr/bin/env python3
# MIT License
#
# Copyright (c) 2026
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# -------------------------------------------------------------------------------
# Vibe-coded with Mistral AI Vibe
# -------------------------------------------------------------------------------

"""fpmize.py - turn a standalone Fortran source file into an fpm project.

fpm (https://fpm.fortran-lang.org/) is the Fortran Package Manager. This
script takes a single `.f90` file, makes a safety backup of it, runs
`fpm new . --backfill` to scaffold a project layout in the current
directory, then splits the source file into the two places fpm expects
them:

  - the main program        -> app/main.f90
  - modules, submodules and
    free-standing procedures -> src/<project_name>.f90

The original file is left untouched (besides the backup) so the user can
review the result and delete it manually.
"""

import argparse
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# A top-level unit starts with one of these keywords, optionally preceded by
# attribute prefixes such as "pure", "elemental", "recursive", etc.
# `module procedure` statements (used inside submodules) are handled
# separately below so they are not mistaken for new units.
UNIT_START_RE = re.compile(
    r"^\s*(?:(?:pure|elemental|impure|recursive|module)\s+)*"
    r"(program|module|submodule|subroutine|function)\b",
    re.IGNORECASE,
)
# `module procedure` introduces a procedure implementation inside a
# submodule, never a new top-level unit.
MODULE_PROCEDURE_RE = re.compile(r"^\s*module\s+procedure\b", re.IGNORECASE)
# An `end` line closes the current unit only when it is a bare `end`
# (a lone `end` is only legal as the end of a program unit) or when it
# carries the keyword of the unit being closed, e.g. `end module utils`.
# Lines like `end if`, `end do`, `end subroutine` nested inside a module
# match the regex too, but the keyword check in is_unit_end() rejects them.
UNIT_END_RE = re.compile(
    r"^\s*end\s*(program|module|submodule|subroutine|function)?\b\s*(\w+)?",
    re.IGNORECASE,
)


def die(message):
    """Print an error to stderr and exit with a non-zero status."""
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def read_text(path):
    """Read a file as UTF-8, falling back to Latin-1 for legacy encodings."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


def is_unit_end(line, kind):
    """Return True if `line` closes the unit of the given kind.

    A unit is closed by either a bare `end` (no keyword, no trailing word)
    or an `end <keyword>` whose keyword matches the unit kind, e.g.
    `end module utils` closes a module. Anything else (`end if`, `end do`,
    `end subroutine` nested inside a module, ...) does not close it.
    """
    match = UNIT_END_RE.match(line)
    if not match:
        return False
    keyword, tail = match.group(1), match.group(2)
    if keyword:
        return keyword.lower() == kind
    return tail is None


def unit_name(first_line, kind):
    """Extract the unit name from its first line, e.g. 'utils' from
    'module utils'. Returns None for anonymous units."""
    match = re.search(kind + r"\s+([a-z]\w*)", first_line, re.IGNORECASE)
    return match.group(1) if match else None


def parse_units(text):
    """Split Fortran source text into a list of top-level units.

    Returns a tuple (programs, lib_units, orphans):
      - programs:  units of kind 'program', in order of appearance
      - lib_units: every other unit (modules, submodules, free-standing
        subroutines/functions)
      - orphans:   non-empty, non-comment lines found outside any unit,
        typically preprocessor directives

    Each unit is a dict with its kind, name (or None) and the original
    source lines, so the text can be re-emitted verbatim.
    """
    programs = []
    lib_units = []
    orphans = []
    current = None
    for line in text.splitlines():
        if current is None:
            stripped = line.strip()
            if not stripped or stripped.startswith("!"):
                continue
            if MODULE_PROCEDURE_RE.match(line):
                orphans.append(line)
                continue
            match = UNIT_START_RE.match(line)
            if match:
                kind = match.group(1).lower()
                current = {
                    "kind": kind,
                    "name": unit_name(line, kind),
                    "lines": [line],
                }
            else:
                orphans.append(line)
        else:
            current["lines"].append(line)
            if is_unit_end(line, current["kind"]):
                if current["kind"] == "program":
                    programs.append(current)
                else:
                    lib_units.append(current)
                current = None
    if current is not None:
        die(
            f"unit '{current['kind']} {current['name'] or '?'}' is never closed "
            "(missing 'end'?): file left untouched, nothing was modified."
        )
    return programs, lib_units, orphans


def sanitize_name(stem):
    """Turn a file name stem into a valid fpm package name (lowercase
    letters, digits, hyphens and underscores, not starting with a digit)."""
    name = re.sub(r"[^a-z0-9_-]+", "-", stem.lower()).strip("-")
    if not name:
        name = "project"
    elif name[0].isdigit():
        name = "p" + name
    return name


def fpm_project_name():
    """Read the project name from fpm.toml, or return None.

    `fpm new .` derives the project name from the directory name, not from
    the source file, so fpm.toml is the authoritative source. The fallback
    (file stem) is only used when fpm.toml is missing or unreadable.
    """
    toml = Path("fpm.toml")
    if toml.is_file():
        match = re.search(
            r"(?m)^\s*name\s*=\s*[\"']([^\"']+)[\"']",
            toml.read_text(encoding="utf-8", errors="replace"),
        )
        if match:
            return match.group(1)
    return None


def make_backup(source):
    """Copy `source` to '<name>.f90.bak' next to it.

    If that backup already exists (e.g. the script is run twice), a
    timestamped backup is created instead so no earlier backup is lost.
    """
    backup = source.with_name(source.name + ".bak")
    if backup.exists():
        backup = source.with_name(
            source.name + ".bak." + datetime.now().strftime("%Y%m%d-%H%M%S")
        )
    shutil.copy2(source, backup)
    return backup


def run_fpm_new():
    """Run 'fpm new . --backfill' in the current directory.

    The undocumented --backfill option lets the directory pre-exist: fpm
    only creates the subdirectories and files that are still missing
    (fpm.toml, app/, src/, test/, example/...), leaving existing files
    alone.
    """
    try:
        result = subprocess.run(["fpm", "new", ".", "--backfill"])
    except FileNotFoundError:
        die("fpm was not found in PATH. Install it: https://fpm.fortran-lang.org/")
    if result.returncode != 0:
        die(f"fpm new . --backfill failed (exit code {result.returncode}).")


def write_app(programs):
    """Write the program unit(s) into the app/ directory.

    The first program replaces fpm's boilerplate app/main.f90 entirely
    (replacing is safer than editing in place: the generated file only
    holds placeholder code). If the source file contains several programs,
    each extra one goes to app/<program_name>.f90, which fpm builds as a
    separate executable. With no program at all, fpm's default main.f90
    is kept and the user is warned.
    """
    if not programs:
        print(
            "No main program found: the app/main.f90 generated by fpm was left as is "
            "(consider adapting or removing it, it references the project module)."
        )
        return
    main_program, extras = programs[0], programs[1:]
    app_main = Path("app") / "main.f90"
    app_main.parent.mkdir(parents=True, exist_ok=True)
    app_main.write_text("\n".join(main_program["lines"]).rstrip() + "\n", encoding="utf-8")
    print(f"app/main.f90: replaced with main program '{main_program['name'] or 'main'}'.")
    for index, program in enumerate(extras, 1):
        name = program["name"] or f"program{index}"
        target = Path("app") / f"{name}.f90"
        target.write_text("\n".join(program["lines"]).rstrip() + "\n", encoding="utf-8")
        print(f"  extra program '{name}' written to {target} (separate fpm executable).")


def write_src(lib_units, orphans, project_name):
    """Write the library units into src/<project_name>.f90.

    fpm scaffolds src/<project_name>.f90 with a placeholder module; that
    file is replaced with the user's modules and procedures. If the
    expected file does not exist (custom or pre-existing fpm.toml), a
    single .f90 file already present in src/ is reused instead, otherwise
    the file is created. Orphan lines (preprocessor directives, etc.) are
    appended at the end with a warning.
    """
    if not lib_units and not orphans:
        print("No modules found: the src/ file generated by fpm was left as is.")
        return
    src_dir = Path("src")
    candidate = src_dir / f"{project_name}.f90"
    if not candidate.exists():
        existing = sorted(src_dir.glob("*.f90")) if src_dir.is_dir() else []
        if len(existing) == 1:
            candidate = existing[0]
    parts = ["\n".join(unit["lines"]).rstrip() for unit in lib_units]
    if orphans:
        parts.append("\n".join(orphans).rstrip())
    candidate.parent.mkdir(parents=True, exist_ok=True)
    existed = candidate.exists()
    candidate.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    action = "replaced" if existed else "created"
    print(f"{candidate}: {action} with {len(lib_units)} library unit(s) (modules, procedures).")
    if orphans:
        print(f"  warning: {len(orphans)} line(s) outside any unit were appended at the end of {candidate}.")


def main():
    """Entry point: parse the argument, validate and split the source file,
    back it up, scaffold the fpm project, then dispatch the units."""
    parser = argparse.ArgumentParser(
        description="Turn a standalone Fortran (.f90) file into an fpm project in the current directory."
    )
    parser.add_argument("file", help="name of the Fortran file, e.g. myproject.f90")
    args = parser.parse_args()

    source = Path(args.file)
    if not source.is_file():
        die(f"file '{args.file}' does not exist in the current directory.")

    # Parse first: if the file cannot be split into units, abort before
    # touching anything on disk.
    text = read_text(source)
    programs, lib_units, orphans = parse_units(text)
    if not programs and not lib_units and not orphans:
        die("no Fortran unit found in this file: nothing to do.")

    backup = make_backup(source)
    print(f"Backed up '{source}' to '{backup}'.")

    run_fpm_new()
    project_name = fpm_project_name() or sanitize_name(source.stem)
    print(f"fpm project: {project_name}.")

    write_app(programs)
    write_src(lib_units, orphans, project_name)

    print()
    print("Conversion done. Deleting the following is left up to you:")
    print(f"  - the original Fortran file '{source}' (safety copy: {backup}),")
    print("  - any other pre-existing file in the project directory you do not want to keep.")
    print()
    print("To build and run the project: fpm run")


if __name__ == "__main__":
    main()
