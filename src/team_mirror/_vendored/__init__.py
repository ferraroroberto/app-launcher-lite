"""The scaffold's personal-data ratchet, carried in the tree as a runtime part of Lite.

The Publish privacy scan imports it from here, not from the gate's ``fleet_ratchets``
package: an update pulls and restarts without installing it, and a proxy can
block the package's download. Both modules are byte copies declared in ``.fleet.toml``
``[vendored]``, at the release ``requirements-gate.txt`` pins; never edit them here.
"""
