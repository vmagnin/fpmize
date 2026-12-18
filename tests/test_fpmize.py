"""Tests for fpmize.py.

Unit tests cover the Fortran unit parser; end-to-end tests run the whole
script against a small mock of `fpm new . --backfill`, so neither fpm
nor a Fortran compiler is needed.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import fpmize  # noqa: E402

FPMIZE = REPO_ROOT / "fpmize.py"

MOCK_FPM = """#!/usr/bin/env python3
import re
from pathlib import Path

name = re.sub(r"[^a-z0-9_-]+", "-", Path.cwd().name.lower()).strip("-") or "project"
if not Path("fpm.toml").exists():
    Path("fpm.toml").write_text('name = "' + name + '"\\n')
for subdir in ("app", "src", "test", "example"):
    Path(subdir).mkdir(exist_ok=True)
main_f90 = Path("app/main.f90")
if not main_f90.exists():
    main_f90.write_text(
        "program main\\n"
        "  use " + name + ", only: say_hello\\n"
        "  implicit none\\n"
        "\\n"
        "  call say_hello()\\n"
        "end program main\\n"
    )
lib = Path("src/" + name + ".f90")
if not lib.exists():
    lib.write_text("module " + name + "\\n  implicit none\\nend module " + name + "\\n")
"""


class ParseUnitsTests(unittest.TestCase):
    def test_headers_and_inter_unit_comments_are_kept(self):
        text = (
            "! Copyright 2026, someone\n"
            "! SPDX-Identifier: MIT\n"
            "\n"
            "module utils\n"
            "  implicit none\n"
            "end module utils\n"
            "\n"
            "! Math helpers\n"
            "module math\n"
            "  integer :: x\n"
            "end module math\n"
        )
        programs, lib_units, orphans = fpmize.parse_units(text, "x.f90")
        self.assertEqual(programs, [])
        self.assertEqual(orphans, [])
        self.assertEqual([unit["name"] for unit in lib_units], ["utils", "math"])
        self.assertIn("Copyright 2026", "\n".join(lib_units[0]["leading"]))
        self.assertIn("Math helpers", "\n".join(lib_units[1]["leading"]))

    def test_program_is_separated_from_modules(self):
        text = (
            "! Header\n"
            "module m\n"
            "end module m\n"
            "\n"
            "program my_app\n"
            "  use m\n"
            "end program my_app\n"
        )
        programs, lib_units, orphans = fpmize.parse_units(text, "x.f90")
        self.assertEqual(len(programs), 1)
        self.assertEqual(programs[0]["name"], "my_app")
        self.assertEqual([unit["name"] for unit in lib_units], ["m"])
        self.assertIn("Header", "\n".join(lib_units[0]["leading"]))

    def test_nested_ends_do_not_close_a_module(self):
        text = (
            "module m\n"
            "contains\n"
            "  subroutine s()\n"
            "    integer :: i\n"
            "    do i = 1, 2\n"
            "      print *, i\n"
            "    end do\n"
            "  end subroutine s\n"
            "end module m\n"
        )
        programs, lib_units, orphans = fpmize.parse_units(text, "x.f90")
        self.assertEqual(programs, [])
        self.assertEqual([unit["name"] for unit in lib_units], ["m"])


class EndToEndTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fpmize-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        mock = bindir / "fpm"
        mock.write_text(MOCK_FPM)
        mock.chmod(0o755)
        self.workdir = self.tmp / "proj"
        self.workdir.mkdir()
        self.env = os.environ.copy()
        self.env["PATH"] = f"{bindir}{os.pathsep}{self.env['PATH']}"

    def write(self, name, content):
        path = self.workdir / name
        path.write_text(content)
        return path

    def run_fpmize(self, *args):
        return subprocess.run(
            [sys.executable, str(FPMIZE), *args],
            cwd=self.workdir,
            env=self.env,
            capture_output=True,
            text=True,
        )


class MultiFileTests(EndToEndTestCase):
    def test_files_stay_individual_and_headers_are_preserved(self):
        self.write(
            "procs.f90",
            "! Free procedures\n"
            "! License: MIT\n"
            "\n"
            "subroutine greet(name)\n"
            "  character(len=*), intent(in) :: name\n"
            "  print *, 'Hello, ', name\n"
            "end subroutine greet\n",
        )
        self.write(
            "m1.f90",
            "! Utility module\n"
            "\n"
            "module utils\n"
            "  implicit none\n"
            "contains\n"
            "  subroutine helper()\n"
            "    print *, 'helper'\n"
            "  end subroutine helper\n"
            "end module utils\n",
        )
        self.write(
            "main.f90",
            "! Demo program\n"
            "program my_app\n"
            "  use utils\n"
            "  implicit none\n"
            "  call greet('world')\n"
            "  call helper()\n"
            "end program my_app\n",
        )
        proc = self.run_fpmize("procs.f90", "m1.f90", "main.f90")
        self.assertEqual(proc.returncode, 0, proc.stderr)

        src = self.workdir / "src"
        procs = (src / "procs.f90").read_text()
        m1 = (src / "m1.f90").read_text()
        main = (self.workdir / "app" / "main.f90").read_text()

        self.assertTrue(procs.startswith("! Free procedures"), procs)
        self.assertIn("subroutine greet", procs)
        self.assertTrue(m1.startswith("! Utility module"), m1)
        self.assertIn("module utils", m1)
        self.assertTrue(main.startswith("! Demo program"), main)
        self.assertIn("program my_app", main)

        self.assertFalse((src / f"{self.workdir.name}.f90").exists())
        self.assertIn("implicit-external = true", (self.workdir / "fpm.toml").read_text())
        self.assertTrue((self.workdir / "procs.f90.bak").exists())
        self.assertTrue((self.workdir / "main.f90.bak").exists())
        self.assertIn("Line statistics (before -> after):", proc.stdout)
        self.assertIn("total: 23 -> 23 lines (+0)", proc.stdout)


class SingleFileTests(EndToEndTestCase):
    def test_program_only_keeps_fpm_placeholder(self):
        self.write("solo.f90", "! Just a program\nprogram solo\nend program solo\n")
        proc = self.run_fpmize("solo.f90")
        self.assertEqual(proc.returncode, 0, proc.stderr)

        main = (self.workdir / "app" / "main.f90").read_text()
        self.assertTrue(main.startswith("! Just a program"), main)
        self.assertIn("program solo", main)

        self.assertTrue((self.workdir / "src" / f"{self.workdir.name}.f90").exists())
        self.assertFalse((self.workdir / "src" / "solo.f90").exists())
        self.assertNotIn("implicit-external", (self.workdir / "fpm.toml").read_text())

    def test_single_file_with_modules_and_program(self):
        self.write(
            "myproject.f90",
            "! My project, MIT licensed\n"
            "module m\n"
            "  integer :: x\n"
            "end module m\n"
            "\n"
            "program my_app\n"
            "  use m\n"
            "end program my_app\n",
        )
        proc = self.run_fpmize("myproject.f90")
        self.assertEqual(proc.returncode, 0, proc.stderr)

        src_file = self.workdir / "src" / "myproject.f90"
        self.assertTrue(src_file.exists())
        content = src_file.read_text()
        self.assertTrue(content.startswith("! My project, MIT licensed"), content)
        self.assertIn("module m", content)
        self.assertIn("program my_app", (self.workdir / "app" / "main.f90").read_text())
        self.assertFalse((self.workdir / "src" / f"{self.workdir.name}.f90").exists())
        self.assertIn("Line statistics (before -> after):", proc.stdout)


if __name__ == "__main__":
    unittest.main()
