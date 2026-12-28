"""The fleet's release reader and merge rule, carried in the tree as a runtime part of Lite.

The Packages card imports ``merge_decision`` and ``fetch_release`` from here, not from the gate's
``fleet_ratchets`` package: installing and running the app needs no route to github.com, and an
update does not install the gate's packages. ``bump.py`` is a byte copy declared in ``.fleet.toml``
``[vendored]``, at the release ``requirements-gate.txt`` pins; never edit it here.
"""
