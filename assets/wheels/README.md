# Vendored wheels

`fleet_helpers-<version>-py3-none-any.whl` is the pinned `fleet-helpers` release wheel, committed so that a
machine with no route to github.com can install Lite. `requirements.txt` installs it from this folder, and so
does `src/__init__.py` on a `.venv` that lacks it.

It is the release asset byte for byte, never rebuilt or edited: `tests/unit/launching/test_vendored_wheel.py` pins
its SHA-256. To move to a new release, replace the wheel, the `requirements.txt` line and that test's digest in
one change.
