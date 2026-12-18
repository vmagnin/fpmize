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

"""fpmize.py - turn standalone Fortran source files into an fpm project.

fpm (https://fpm.fortran-lang.org/) is the Fortran Package Manager. This
script takes one or more `.f90` files - given in compilation order, just
like on a `gfortran` command line - makes a safety backup of each of
them, runs `fpm new . --backfill` to scaffold a project layout in the
current directory, then dispatches the sources where fpm expects them:

  - each main program        -> app/main.f90 (first one), extra programs
                                to app/<program_name>.f90 (separate
                                executables)
  - each other file (modules,
    submodules, free-standing
    procedures)              -> src/<original file name>, kept as an
                                individual file: fpm analyzes the module
                                dependencies itself and compiles the
                                files in the correct order

Comment headers at the top of each file (purpose, license...) and the
comments between units are preserved and re-emitted with their unit.

When free-standing procedures (outside any module) are present, the
script adds the following to fpm.toml so they can be called without
providing Fortran interfaces:

  [fortran]
  implicit-external = true

The original files are left untouched (besides the backups) so the user
can review the result and delete them manually.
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


def parse_units(text, filename):
    """Split one Fortran source file into its top-level units.

    Returns a tuple (programs, lib_units, orphans):
      - programs:  units of kind 'program', in order of appearance
      - lib_units: every other unit (modules, submodules, free-standing
        subroutines/functions)
      - orphans:   non-empty, non-comment lines found outside any unit,
        typically preprocessor directives

    Each unit is a dict with its kind, name (or None), the original
    source lines, and the comment/blank lines that preceded it in the
    original file (`leading`): the file header (purpose, license...) and
    the comments between units are kept this way and re-emitted with
    their unit.
    """
    programs = []
    lib_units = []
    orphans = []
    current = None
    leading = []
    for line in text.splitlines():
        if current is None:
            stripped = line.strip()
            if not stripped or stripped.startswith("!"):
                leading.append(line)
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
                    "leading": leading,
                    "source": filename,
                }
                leading = []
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
            f"{filename}: unit '{current['kind']} {current['name'] or '?'}' is never "
            "closed (missing 'end'?): files left untouched, nothing was modified."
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
    the source files, so fpm.toml is the authoritative source. The fallback
    (first file stem) is only used when fpm.toml is missing or unreadable.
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


def add_implicit_external():
    """Add 'implicit-external = true' under the [fortran] section of
    fpm.toml, creating the section if needed.

    This lets the main program call free-standing procedures (outside any
    module) without providing Fortran interfaces, mirroring what a plain
    `gfortran <files>` link step would do.
    """
    toml = Path("fpm.toml")
    if not toml.is_file():
        return
    content = toml.read_text(encoding="utf-8", errors="replace")
    if re.search(r"(?m)^\s*implicit-external\s*=", content):
        return
    lines = content.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "[fortran]":
            # Insert the key right after the existing [fortran] header;
            # key order inside a TOML section does not matter.
            lines.insert(index + 1, "implicit-external = true")
            break
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[fortran]")
        lines.append("implicit-external = true")
    toml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("fpm.toml: added 'implicit-external = true' under [fortran] "
          "(free-standing procedures can be called without interfaces).")


def normalize(text):
    """Trim the text and collapse blank-line runs, keeping at most one
    blank line between blocks."""
    return re.sub(r"\n{3,}", "\n\n", text.strip()) + "\n"


def emit_unit(unit):
    """Re-emit a unit with the comment/blank lines (file header, section
    comments) that preceded it in the original source file."""
    return "\n".join(unit["leading"] + unit["lines"]).strip()


def count_lines(path):
    """Count the lines of a file as splitlines() does."""
    return len(path.read_text(encoding="utf-8").splitlines())


def write_app(programs, outputs):
    """Write the program unit(s) into the app/ directory.

    The first program replaces fpm's boilerplate app/main.f90 entirely
    (replacing is safer than editing in place: the generated file only
    holds placeholder code). If the sources contain several programs,
    each extra one goes to app/<program_name>.f90, which fpm builds as a
    separate executable. With no program at all, fpm's default main.f90
    is kept and the user is warned. Every written file is recorded in
    `outputs`, keyed by its input file, for the line statistics.
    """
    if not programs:
        print(
            "No main program found: the app/main.f90 generated by fpm was left as is "
            "(consider adapting or removing it, it references the project module)."
        )
        return
    main_program, extras = programs[0], programs[1:]
    # Validate all executable names before writing anything, so a conflict
    # aborts cleanly instead of leaving a half-written app/ directory.
    used_names = {"main"}
    for program in extras:
        name = program["name"] or "program"
        if name in used_names:
            die(f"program '{name}' conflicts with another executable file in app/: "
                "rename it so each executable gets its own file.")
        used_names.add(name)
    app_main = Path("app") / "main.f90"
    app_main.parent.mkdir(parents=True, exist_ok=True)
    app_main.write_text(normalize(emit_unit(main_program)), encoding="utf-8")
    outputs.setdefault(main_program["source"], []).append((app_main, count_lines(app_main)))
    print(f"app/main.f90: replaced with main program '{main_program['name'] or 'main'}'.")
    for program in extras:
        name = program["name"] or "program"
        target = Path("app") / f"{name}.f90"
        target.write_text(normalize(emit_unit(program)), encoding="utf-8")
        outputs.setdefault(program["source"], []).append((target, count_lines(target)))
        print(f"  extra program '{name}' written to {target} (separate fpm executable).")


def write_src(file_results, outputs):
    """Write the library files into src/, one output file per input file.

    Each file containing modules, submodules or free-standing procedures
    keeps its own name in src/ (no concatenation): this is more convenient
    for the user, and fpm analyzes the module dependencies itself to
    compile the files in the correct order. A file that also contains a
    program keeps its library part here, the program goes to app/.
    Orphan lines (preprocessor directives, etc.) are appended at the end
    of their file with a warning. Every written file is recorded in
    `outputs`, keyed by its input file, for the line statistics. Returns
    the list of file names written.
    """
    src_dir = Path("src")
    src_dir.mkdir(parents=True, exist_ok=True)
    written = []
    used_names = set()
    for result in file_results:
        if not result["lib_units"] and not result["orphans"]:
            continue
        target = src_dir / result["source"].name
        if target.name in used_names:
            die(f"several input files are named '{target.name}': "
                "rename them so each gets its own file in src/.")
        used_names.add(target.name)
        parts = [emit_unit(unit) for unit in result["lib_units"]]
        if result["orphans"]:
            parts.append("\n".join(result["orphans"]).rstrip())
        existed = target.exists()
        target.write_text(normalize("\n\n".join(parts)), encoding="utf-8")
        outputs.setdefault(result["source"], []).append((target, count_lines(target)))
        action = "replaced" if existed else "created"
        print(f"{target}: {action} from {result['source']} "
              f"({len(result['lib_units'])} library unit(s)).")
        if result["orphans"]:
            print(f"  warning: {len(result['orphans'])} line(s) outside any unit "
                  f"were appended at the end of {target}.")
        written.append(target.name)
    if not written:
        print("No modules found: the src/ file generated by fpm was left as is.")
    return written


def remove_fpm_placeholder(project_name, written, pre_existing_src):
    """Remove the placeholder src/<project_name>.f90 scaffolded by fpm,
    now that real source files live in src/.

    It is only removed when it was generated by this run's `fpm new`
    (not pre-existing) and no input file already overwrote it. With no
    library file written at all, the placeholder is kept and the user is
    warned in write_src().
    """
    placeholder = Path("src") / f"{project_name}.f90"
    if not written:
        return
    if placeholder.name in written:
        return
    if placeholder.name in pre_existing_src:
        return
    if placeholder.is_file():
        placeholder.unlink()
        print(f"{placeholder}: removed (fpm placeholder, replaced by your own source files).")


def print_stats(file_results, outputs):
    """Print line statistics: for each input file, its line count before
    the conversion and the total lines of the files derived from it.

    The conversion is almost verbatim, so the counts should match; small
    differences come from the normalization (blank-line runs collapsed to
    one, trailing blank lines trimmed, final newline ensured).
    """
    print()
    print("Line statistics (before -> after):")
    total_before = 0
    total_after = 0
    for result in file_results:
        before = result["before"]
        total_before += before
        produced = outputs.get(result["source"], [])
        after = sum(count for _, count in produced)
        total_after += after
        if produced:
            where = " + ".join(f"{path} ({count})" for path, count in produced)
        else:
            where = "(skipped, no Fortran unit)"
        print(f"  {result['source'].name}: {before} -> {after} lines  [{where}]")
    print(f"  total: {total_before} -> {total_after} lines ({total_after - total_before:+d})")


def main():
    """Entry point: parse the arguments, validate and split the source
    files, back them up, scaffold the fpm project, then dispatch the
    units."""
    parser = argparse.ArgumentParser(
        description="Turn one or more Fortran (.f90) files, given in compilation order, "
                    "into an fpm project in the current directory."
    )
    parser.add_argument(
        "files",
        nargs="+",
        help="Fortran files in compilation order, e.g. procs.f90 m1.f90 m2.f90 main.f90",
    )
    args = parser.parse_args()

    sources = [Path(name) for name in args.files]
    for source in sources:
        if not source.is_file():
            die(f"file '{source}' does not exist in the current directory.")

    # Each input file keeps its own name in src/, so the base names must
    # be unique; check before touching anything on disk.
    seen_names = set()
    for source in sources:
        if source.name in seen_names:
            die(f"several input files are named '{source.name}': "
                "rename them so each gets its own file in src/.")
        seen_names.add(source.name)

    # Parse every file first: if any file cannot be split into units,
    # abort before touching anything on disk.
    file_results = []
    all_programs = []
    for source in sources:
        text = read_text(source)
        programs, lib_units, orphans = parse_units(text, source)
        if not programs and not lib_units and not orphans:
            print(f"Warning: no Fortran unit found in '{source}', skipping it.")
            continue
        file_results.append(
            {"source": source, "programs": programs, "lib_units": lib_units,
             "orphans": orphans, "before": len(text.splitlines())}
        )
        all_programs.extend(programs)
    if not file_results:
        die("no Fortran unit found in any of the given files: nothing to do.")

    backups = []
    for source in sources:
        backup = make_backup(source)
        backups.append((source, backup))
        print(f"Backed up '{source}' to '{backup}'.")

    # Remember which src/*.f90 files pre-date this run, to be able to tell
    # fpm's generated placeholder apart from the user's own files later.
    src_dir = Path("src")
    pre_existing_src = {path.name for path in src_dir.glob("*.f90")} if src_dir.is_dir() else set()

    run_fpm_new()
    project_name = fpm_project_name() or sanitize_name(sources[0].stem)
    print(f"fpm project: {project_name}.")

    # Free-standing procedures (outside any module) need implicit-external
    # so the main program can call them without Fortran interfaces.
    all_lib_units = [unit for result in file_results for unit in result["lib_units"]]
    if any(unit["kind"] in ("subroutine", "function") for unit in all_lib_units):
        add_implicit_external()

    outputs = {}
    write_app(all_programs, outputs)
    written = write_src(file_results, outputs)
    remove_fpm_placeholder(project_name, written, pre_existing_src)
    print_stats(file_results, outputs)

    print()
    print("Conversion done. Deleting the following is left up to you:")
    for source, backup in backups:
        print(f"  - the original Fortran file '{source}' (safety copy: {backup}),")
    print("  - any other pre-existing file in the project directory you do not want to keep.")
    print()
    print("To build and run the project: fpm run")


if __name__ == "__main__":
    main()
