# Contributing

There is nothing to install. Python 3.11 or newer is enough:

```sh
python3 -I -B -m unittest discover -s tests
```

- **New range operator:** add one version inside the range and one just outside it.
- **New source of evidence:** add cases where that source is missing or ambiguous. The answer there should be `UNKNOWN`, not a guess.
- **Finding tools:** never run a package manager, a project script or any file from the project being checked. If you find a way to make the doctor do that, please report it as a bug even if it needs an unusual setup.

Keep test inputs synthetic: no real project names, paths or logs.
