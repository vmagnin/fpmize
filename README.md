# fpmize

[![CI](https://github.com/vmagnin/fpmize/actions/workflows/ci.yml/badge.svg)](https://github.com/vmagnin/fpmize/actions/workflows/ci.yml)

`fpmize` is a small Python script that turns standalone Fortran source
files into an [fpm](https://fpm.fortran-lang.org/) (Fortran Package
Manager) project, so you can build, test and run it with modern fpm
tooling. It was vibe-coded with Mistral AI Vibe. The code was reviewed
but for security make a copy of your directory before running it.

## What it does

Given one or more `.f90` files in the current directory, running

```sh
./fpmize.py myproject.f90
```

performs the following steps:

1. **Safety backups** — each original file is copied to `<name>.f90.bak`
   (or `<name>.f90.bak.<timestamp>` if that backup already exists, so
   running the script twice never destroys an earlier backup).
2. **Project scaffolding** — it runs `fpm new . --backfill` in the current
   directory. `--backfill` (an undocumented fpm option) allows the
   directory to pre-exist: fpm only creates the subdirectories and files
   that are still missing (`fpm.toml`, `app/`, `src/`, `test/`,
   `example/`), leaving your existing files untouched.
3. **Source splitting** — the content of the files is analyzed and
   dispatched where fpm expects it:
   - the main `program` replaces the boilerplate `app/main.f90` created by
     fpm (replacing is preferred over editing in place: the generated file
     only contains placeholder code);
   - every other file — `module`s, `submodule`s, free-standing
     `subroutine`s/functions — is written to `src/` **under its own name**,
     as an individual file (no concatenation). fpm analyzes the module
     dependencies itself and compiles the files in the correct order.
     The fpm placeholder `src/<project_name>.f90` is removed unless an
     input file overwrote it.
   - comment headers at the top of each file (purpose, license...) and
     the comments between units are preserved and re-emitted with their
     unit.
4. **Final report** — the script prints line statistics (each input file
   before the conversion vs. the files derived from it: the counts should
   match, small differences come from blank-line normalization), and
   reminds you that deleting the original `.f90` files (and any other
   pre-existing file you do not want to keep) is left up to you.

### Several source files

Like `gfortran`, the script accepts several files given in **compilation
order**:

```sh
# equivalent to: gfortran procs.f90 m1.f90 m2.f90 main.f90
./fpmize.py procs.f90 m1.f90 m2.f90 main.f90
```

Here `procs.f90` may contain procedures outside any module, `m1.f90` and
`m2.f90` modules, and `main.f90` the main program (any file names work).
Each file is kept **individual** in `src/` under its own name —
`src/procs.f90`, `src/m1.f90`, `src/m2.f90` — which is more convenient
for you, and lets fpm determine the compilation order itself from the
module dependencies. A file that also contains a program keeps its
library part in `src/` while the program goes to `app/`.

When free-standing procedures (outside any module) are found, the script
adds the following two lines to `fpm.toml`, so the main program can call
them without providing Fortran interfaces (mirroring the plain
`gfortran` link step):

```toml
[fortran]
implicit-external = true
```

### Several main programs

If the sources contain several `program` units, the first one becomes
`app/main.f90` and each additional one is written to
`app/<program_name>.f90`, which fpm builds as a separate executable —
handy for source lists that each compile to their own program.

## Requirements

- Python 3.6+
- [fpm](https://fpm.fortran-lang.org/) available in your `PATH`
  (the script only needs it for the scaffolding step; a Fortran compiler
  supported by fpm is required to actually build the project)

## Usage

```sh
# from the directory containing your Fortran file(s)
./fpmize.py myproject.f90
./fpmize.py procs.f90 m1.f90 m2.f90 main.f90

# or, without the executable bit
python3 fpmize.py myproject.f90
```

Then build and run your new project:

```sh
fpm run          # build and run the main executable
fpm run --name second   # run another executable, if any
fpm build        # build only
fpm test         # run the tests
```

### Example

Before:

```
myproject/
├── procs.f90
├── m1.f90
├── m2.f90
└── main.f90
```

After:

```
myproject/
├── fpm.toml               # with [fortran] implicit-external if needed
├── procs.f90              # original files, left for you to delete
├── m1.f90
├── m2.f90
├── main.f90
├── procs.f90.bak          # safety backups
├── m1.f90.bak
├── m2.f90.bak
├── main.f90.bak
├── app/
│   ├── main.f90           # your main program
│   └── second.f90         # extra programs, if any (separate executables)
├── example/
├── src/
│   ├── procs.f90          # your files, kept individually under
│   ├── m1.f90             # their own names
│   └── m2.f90
└── test/
```

## Error handling

The script tries to fail early and cleanly:

- If any file does not exist, or a unit is never closed (missing `end`),
  it exits with an error **before modifying anything**.
- A file containing no Fortran unit (e.g. only comments) is skipped with a
  warning; if no file contains any unit, the script exits with an error.
- If `fpm` is not found in `PATH`, or `fpm new . --backfill` fails, it
  exits with an error (the backups have already been made at that point).
- Lines found outside any unit (typically preprocessor directives) are
  appended at the end of their file in `src/`, with a warning.

## Limitations

- The unit parser is line-based and targets typical free-form Fortran
  (`.f90`): units are detected by `program`/`module`/`submodule`/
  `subroutine`/`function` keywords and closed by a matching `end`.
  Exotic legacy constructs (e.g. `BLOCK DATA` units) are not recognized.
- Only the first program is kept in `app/main.f90`; extra programs are
  placed in separate files as described above, and must have distinct
  names.
- Input files keep their own names in `src/`, so they must have distinct
  base names; name clashes between units of the different input files
  are left to the Fortran compiler to report.

## Testing

The test suite runs automatically on every push and every pull request
through GitHub Actions (see `.github/workflows/ci.yml`, badge at the top
of this file). To run it locally:

```sh
python -m unittest discover -s tests -v
```

The end-to-end tests use a small mock of `fpm new . --backfill`, so
neither fpm nor a Fortran compiler is needed to run them.

## License

This project is distributed under the [MIT License](LICENSE).
