# fpmize

`fpmize` is a small Python script that turns a standalone Fortran source
file into an [fpm](https://fpm.fortran-lang.org/) (Fortran Package Manager)
project, so you can build, test and run it with modern fpm tooling. It was
vibe-coded with Mistral AI Vibe. The code was reviewed but for security make
a copy of your directory before running it.

## What it does

Given a file such as `myproject.f90` in the current directory, running

```sh
./fpmize.py myproject.f90
```

performs the following steps:

1. **Safety backup** — the original file is copied to `myproject.f90.bak`
   (or `myproject.f90.bak.<timestamp>` if that backup already exists, so
   running the script twice never destroys an earlier backup).
2. **Project scaffolding** — it runs `fpm new . --backfill` in the current
   directory. `--backfill` (an undocumented fpm option) allows the
   directory to pre-exist: fpm only creates the subdirectories and files
   that are still missing (`fpm.toml`, `app/`, `src/`, `test/`,
   `example/`), leaving your existing files untouched.
3. **Source splitting** — the content of the original file is analyzed and
   dispatched where fpm expects it:
   - the main `program` replaces the boilerplate `app/main.f90` created by
     fpm (replacing is preferred over editing in place: the generated file
     only contains placeholder code);
   - all other units — `module`s, `submodule`s and free-standing
     `subroutine`s/functions — replace the placeholder
     `src/<project_name>.f90`. The project name is read from the generated
     `fpm.toml` (fpm derives it from the directory name, not from the
     source file); the file stem is used as a fallback.
4. **Final report** — the script prints what was done and reminds you that
   deleting the original `.f90` file (and any other pre-existing file you
   do not want to keep) is left up to you.

If the source file contains **several** programs, the first one becomes
`app/main.f90` and each additional one is written to `app/<program_name>.f90`,
which fpm builds as a separate executable.

## Requirements

- Python 3.6+
- [fpm](https://fpm.fortran-lang.org/) available in your `PATH`
  (the script only needs it for the scaffolding step; a Fortran compiler
  supported by fpm is required to actually build the project)

## Usage

```sh
# from the directory containing your Fortran file
./fpmize.py myproject.f90

# or, without the executable bit
python3 fpmize.py myproject.f90
```

Then build and run your new project:

```sh
fpm run      # build and run the main executable
fpm build    # build only
fpm test     # run the tests
```

### Example

Before:

```
myproject/
└── myproject.f90
```

After:

```
myproject/
├── fpm.toml
├── myproject.f90          # original file, left for you to delete
├── myproject.f90.bak      # safety backup
├── app/
│   └── main.f90           # your main program
├── example/
├── src/
│   └── <project_name>.f90 # your modules and procedures
└── test/
```

## Error handling

The script tries to fail early and cleanly:

- If the file does not exist, contains no Fortran unit, or a unit is never
  closed (missing `end`), it exits with an error **before modifying
  anything**.
- If `fpm` is not found in `PATH`, or `fpm new . --backfill` fails, it
  exits with an error (the backup has already been made at that point).
- Lines found outside any unit (typically preprocessor directives) are
  appended at the end of the `src/` file, with a warning.

## Limitations

- The unit parser is line-based and targets typical free-form Fortran
  (`.f90`): units are detected by `program`/`module`/`submodule`/
  `subroutine`/`function` keywords and closed by a matching `end`.
  Exotic legacy constructs (e.g. `BLOCK DATA` units) are not recognized.
- Only the first program is kept in `app/main.f90`; extra programs are
  placed in separate files as described above.

## License

This project is distributed under the [MIT License](LICENSE).
