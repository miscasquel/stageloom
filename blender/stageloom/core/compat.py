"""Add-on/plugin version compatibility policy (protocol §8).

The wire protocol stays forward compatible: a newer peer is accepted because
protocol v1 grows additively and advertises semantic changes through `caps`.
An older peer is accepted down to two minor versions before the local version
in the same major line. Every accepted pair whose versions differ is warned
that behavior may change; only identical versions connect silently.

This module is pure Python: it reads the one version source (the add-on
manifest) and compares version strings. It has no bpy dependency.
"""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path

# Capability string advertised by a peer that sends `app` in hello and
# understands the `welcome` reply and `version_mismatch` refusal.
HANDSHAKE_CAPABILITY = "handshake/1"

# How many minor versions back the older side remains compatible.
BACKWARD_MINOR_WINDOW = 2

_MAX_COMPONENT = 2**31 - 1


def parse_version(text):
    """Return ``(major, minor, patch)`` for a strict MAJOR.MINOR.PATCH string.

    Only ASCII digits are accepted, with no leading zero unless the component
    is exactly ``0``, and every component fits a signed 32-bit integer. This is
    the grammar both the Python and C# policy implementations enforce.
    """
    if not isinstance(text, str) or not text:
        return None
    parts = text.split(".")
    if len(parts) != 3:
        return None
    numbers = []
    for part in parts:
        if not part or not part.isascii() or not part.isdigit():
            return None
        if len(part) > 1 and part[0] == "0":
            return None
        value = int(part)
        if value > _MAX_COMPONENT:
            return None
        numbers.append(value)
    return tuple(numbers)


def _text(version):
    return "%d.%d.%d" % version


def floor_version(local):
    """The oldest peer version the local version accepts backwards.

    The floor keeps the local major and moves the minor back at most
    ``BACKWARD_MINOR_WINDOW``, clamped at zero. Older majors are below it.
    """
    parsed = parse_version(local)
    if parsed is None:
        raise ValueError("invalid local version %r" % (local,))
    major, minor, _patch = parsed
    return _text((major, max(0, minor - BACKWARD_MINOR_WINDOW), 0))


VersionCompatibility = namedtuple(
    "VersionCompatibility", "outcome compatible warning floor"
)


def evaluate(local, peer):
    """Compare a peer's handshake version with the local version.

    ``outcome`` is one of ``same``, ``forward``, ``backward``, ``too_old`` or
    ``malformed``. ``compatible`` says whether the handshake may proceed;
    ``warning`` says a compatible connection should warn that behavior may
    differ. ``floor`` is the oldest accepted local-major version.
    """
    local_parts = parse_version(local)
    if local_parts is None:
        raise ValueError("invalid local version %r" % (local,))
    floor = floor_version(local)
    peer_parts = parse_version(peer)
    if peer_parts is None:
        return VersionCompatibility("malformed", False, False, floor)
    if peer_parts == local_parts:
        return VersionCompatibility("same", True, False, floor)
    if peer_parts > local_parts:
        # Forward compatibility: a newer peer speaks protocol v1 additively
        # and negotiates new semantics through capabilities.
        return VersionCompatibility("forward", True, True, floor)
    # Backwards: same major and at most the window behind, or an older major
    # is refused even when its minor number happens to be close.
    local_major, local_minor, _local_patch = local_parts
    peer_major, peer_minor, _peer_patch = peer_parts
    oldest_minor = max(0, local_minor - BACKWARD_MINOR_WINDOW)
    if peer_major == local_major and peer_minor >= oldest_minor:
        return VersionCompatibility("backward", True, True, floor)
    return VersionCompatibility("too_old", False, False, floor)


def _manifest_version():
    manifest = Path(__file__).resolve().parents[1] / "blender_manifest.toml"
    try:
        import tomllib

        with manifest.open("rb") as handle:
            data = tomllib.load(handle)
        version = data.get("version")
    except Exception:
        return None
    return version if parse_version(version) is not None else None


APP_VERSION = _manifest_version() or "0.0.0"
