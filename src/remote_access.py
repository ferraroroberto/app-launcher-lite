"""How a second device reaches this PC: its live address and its hostnames.

A hostname that resolves is not one that reaches this PC: a DNS record can stay
on an old VPN address. So each hostname is compared with the addresses of the
network adapters that are up now, and gets one of three verdicts:

- ``here``: it resolves to one of this PC's active addresses.
- ``stale``: it resolves only to addresses no active adapter has.
- ``unknown``: the lookup failed, or the adapters could not be read.

``here`` says where the name points, never that a phone can connect.

On Windows the lookup is a DNS-only query. The system resolver answers this
PC's own name from its adapters, which would hide a stale DNS record.

The verdicts and the fallback address are cached for :mod:`src.app_links`,
which reads them on request paths and must not resolve there.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import sys
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import psutil

from src import private_network

_log = logging.getLogger("launcher.remote_access")

HERE = "here"
STALE = "stale"
UNKNOWN = "unknown"

# Private ranges, plus the carrier-grade range Tailscale and some VPNs hand out.
_LAN_RANGES = private_network.PRIVATE_RANGES
_VPN_SHARED_RANGE = ipaddress.ip_network("100.64.0.0/10")

# DnsQuery_W options: skip the cache, the local-name and hosts-file answers and
# the LAN broadcast fallbacks, so the answer is what a DNS server says.
_DNS_ONLY = 0x8 | 0x20 | 0x40 | 0x80 | 0x100
_DNS_A = 1
_DNS_AAAA = 28

_lock = threading.Lock()
_verdicts: Dict[str, str] = {}
_address: Optional[str] = None


@dataclass(frozen=True)
class Hostname:
    name: str
    source: str
    verdict: str
    resolved: Tuple[str, ...] = ()


def interface_addresses() -> Optional[Tuple[str, ...]]:
    """Every address on an adapter that is up, or ``None`` when unreadable.

    Loopback and link-local addresses are left out: no other device uses them.
    """
    try:
        stats = psutil.net_if_stats()
        adapters = psutil.net_if_addrs()
    except (OSError, psutil.Error) as exc:
        _log.warning("⚠️ remote access: could not read the network adapters: %s", exc)
        return None
    found: List[str] = []
    for name, entries in adapters.items():
        state = stats.get(name)
        if state is None or not state.isup:
            continue
        for entry in entries:
            if entry.family not in (socket.AF_INET, socket.AF_INET6):
                continue
            address = str(entry.address).split("%")[0]
            ip = _parse(address)
            if ip is not None and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                found.append(str(ip))
    return tuple(dict.fromkeys(found))


def _parse(address: str):
    try:
        return ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return None


def device_addresses(local: Sequence[str]) -> Tuple[str, ...]:
    """The private and VPN IPv4 addresses among ``local``, LAN ranges first."""
    lan, shared = [], []
    for address in local:
        ip = _parse(address)
        if ip is None or ip.version != 4:
            continue
        if any(ip in net for net in _LAN_RANGES):
            lan.append(address)
        elif ip in _VPN_SHARED_RANGE:
            shared.append(address)
    return tuple(lan + shared)


def pick_address(local: Optional[Sequence[str]], routed: Optional[str]) -> Optional[str]:
    """The address a second device should use: the routed one while it is active.

    ``local`` of ``None`` (adapters unreadable) keeps ``routed``.
    """
    if local is None:
        return routed
    candidates = device_addresses(local)
    if routed in candidates:
        return routed
    return candidates[0] if candidates else None


def _dns_records(name: str, record_type: int) -> Tuple[str, ...]:
    """``name``'s addresses of one record type as a DNS server answers (Windows)."""
    import ctypes
    from ctypes import wintypes

    class Record(ctypes.Structure):
        pass

    Record._fields_ = [
        ("pNext", ctypes.POINTER(Record)), ("pName", wintypes.LPWSTR), ("wType", wintypes.WORD),
        ("wDataLength", wintypes.WORD), ("Flags", wintypes.DWORD), ("dwTtl", wintypes.DWORD),
        ("dwReserved", wintypes.DWORD), ("Data", ctypes.c_ubyte * 16),
    ]
    api = ctypes.WinDLL("dnsapi")
    api.DnsQuery_W.argtypes = [
        wintypes.LPCWSTR, wintypes.WORD, wintypes.DWORD, ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(Record)), ctypes.c_void_p,
    ]
    api.DnsQuery_W.restype = wintypes.LONG
    api.DnsRecordListFree.argtypes = [ctypes.c_void_p, ctypes.c_int]
    head = ctypes.POINTER(Record)()
    if api.DnsQuery_W(name, record_type, _DNS_ONLY, None, ctypes.byref(head), None) != 0:
        return ()
    family, size = (socket.AF_INET, 4) if record_type == _DNS_A else (socket.AF_INET6, 16)
    found = []
    try:
        node = head
        while node:
            record = node.contents
            if record.wType == record_type:
                found.append(socket.inet_ntop(family, bytes(record.Data[:size])))
            node = record.pNext
    finally:
        api.DnsRecordListFree(head, 1)
    return tuple(found)


def resolve(name: str) -> Optional[Tuple[str, ...]]:
    """What ``name`` resolves to, or ``None`` when the lookup gave no address.

    Blocking. An IP address is its own answer.
    """
    ip = _parse(name)
    if ip is not None:
        return (str(ip),)
    try:
        if sys.platform == "win32":
            found = _dns_records(name, _DNS_A) + _dns_records(name, _DNS_AAAA)
        else:
            found = tuple(str(info[4][0]) for info in socket.getaddrinfo(name, None))
    except (OSError, UnicodeError) as exc:
        _log.info("ℹ️ remote access: lookup of %s failed: %s", name, exc)
        return None
    addresses = tuple(dict.fromkeys(str(ip) for ip in map(_parse, found) if ip is not None))
    return addresses or None


def check_hostname(name: str, source: str, local: Optional[Sequence[str]]) -> Hostname:
    """``name``'s verdict against this PC's active addresses."""
    resolved = resolve(name)
    if resolved is None or local is None:
        return Hostname(name, source, UNKNOWN, resolved or ())
    verdict = HERE if set(resolved) & set(local) else STALE
    return Hostname(name, source, verdict, resolved)


def configured_hostnames(tailnet_host: str, rp_id: str, own_name: str) -> List[Tuple[str, str]]:
    """``(name, source)`` of every hostname this install knows, without repeats.

    ``own_name`` counts only with a domain: a phone cannot look up a bare one.
    """
    listed = (
        (tailnet_host, "tailnet_host in config.json"),
        (rp_id, "passkey hostname"),
        (own_name if "." in own_name else "", "this PC's name"),
    )
    found: Dict[str, Tuple[str, str]] = {}
    for name, source in listed:
        name = (name or "").strip().rstrip(".")
        if name and name.lower() != "localhost":
            found.setdefault(name.lower(), (name, source))
    return list(found.values())


@dataclass(frozen=True)
class Snapshot:
    address: Optional[str]
    others: Tuple[str, ...]
    adapters_read: bool
    hostnames: Tuple[Hostname, ...]


def refresh(tailnet_host: str, rp_id: str = "") -> Snapshot:
    """Read the address and check every hostname now, and cache both. Blocking."""
    global _address
    private_network.refresh()
    local = interface_addresses()
    address = pick_address(local, private_network.current())
    hostnames = tuple(
        check_hostname(name, source, local)
        for name, source in configured_hostnames(tailnet_host, rp_id, socket.getfqdn())
    )
    with _lock:
        _address = address
        for host in hostnames:
            if _verdicts.get(host.name.lower()) != host.verdict:
                _log.info("ℹ️ remote access: hostname %s (%s): %s", host.name, host.source, host.verdict)
            _verdicts[host.name.lower()] = host.verdict
    others = tuple(a for a in device_addresses(local or ()) if a != address)
    return Snapshot(address, others, local is not None, hostnames)


def is_stale(name: str) -> bool:
    """True once a check found ``name`` pointing away from this PC."""
    with _lock:
        return _verdicts.get((name or "").strip().rstrip(".").lower()) == STALE


def current_address() -> Optional[str]:
    """The address the last check picked; ``None`` before one."""
    with _lock:
        return _address


def reset() -> None:
    """Forget every verdict and the address (tests)."""
    global _address
    with _lock:
        _verdicts.clear()
        _address = None
