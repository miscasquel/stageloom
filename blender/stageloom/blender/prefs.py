"""Preferences: port, timeouts, data root, log level."""

import os

import bpy
from bpy.props import EnumProperty, FloatProperty, IntProperty, StringProperty

from .registration import safe_unregister

FALLBACK_DATA_ROOT = "~/.local/share/stageloom"
# Legacy defaults, migrated once on register.
OLD_DATA_ROOT = "~/.local/share/gh-stack"
# 9130 is BlenderKit's; do not use it for the Stageloom endpoint.
DEFAULT_PORT = 59130
OLD_DEFAULT_PORT = 9130
# Test-only hook: the headless runner picks a free port for each Blender
# process and exports it here before any test enables the add-on. Registration
# replaces only the default port; a changed/saved preference still wins, and
# production (no variable) keeps DEFAULT_PORT.
TEST_PORT_ENV = "STAGELOOM_TEST_PORT"


def _default_data_root():
    """The extension's per-user data directory, or the dev fallback.

    ``bpy.utils.extension_path_user`` expects the add-on package
    (``bl_ext.<repo>.<id>``); the development install's package is just
    ``stageloom`` and has no extension repository, so it uses the conventional
    per-user path instead.
    """
    package = __package__.rsplit(".", 1)[0] if "." in __package__ else __package__
    try:
        root = bpy.utils.extension_path_user(package, path="data", create=True)
    except (AttributeError, RuntimeError, ValueError):
        root = ""
    return root or os.path.expanduser(FALLBACK_DATA_ROOT)


DEFAULT_DATA_ROOT = _default_data_root()


# A plain snapshot of `log_level`, refreshed on the main thread (register and
# every change), so any thread can call `log()` without touching bpy — the
# socket thread prints disconnects and decode failures.
_log_info = True


def _log_level_changed(self, context):
    refresh_log_level()


def refresh_log_level():
    global _log_info
    _log_info = _pref("log_level", "info") != "quiet"


def log(*args, **kwargs):
    """A gated `print` for the `[stageloom]` diagnostics: `quiet` silences them,
    `info` (the default) prints. Errors still surface in the panel state either
    way; this only controls the system console.

    Never raises. This is the last statement of the engine timer's failure path,
    and a console that is already gone (Blender quitting, closed stdout, EPIPE)
    would otherwise turn a diagnostics line into a timer exception — and Blender
    unregisters a timer that raises, which is exactly the silence the engine
    spends the rest of its code preventing.
    """
    if _log_info:
        try:
            print(*args, **kwargs)
        except Exception:
            pass


class StageloomPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__.rsplit(".", 1)[0] if "." in __package__ else __package__

    port: IntProperty(
        name="Server port",
        description=(
            "Loopback port the add-on listens on; the endpoint is "
            "ws://127.0.0.1:<port>/ and Grasshopper must use the same port"
        ),
        default=DEFAULT_PORT,
        min=1024,
        max=65535,
    )
    timeout: FloatProperty(
        name="Request timeout (s)",
        description="A request with no response in this many seconds goes to error",
        default=30.0,
        min=1.0,
    )
    playback_timeout: FloatProperty(
        name="Sync wait limit (s)",
        description=(
            "Play Every Frame and stage bakes wait this long for one stage per "
            "frame before keeping the last output; 0 waits until the answer or "
            "a disconnect"
        ),
        default=0.0,
        min=0.0,
        max=3600.0,
    )
    data_root: StringProperty(
        name="Data root",
        description="Where the add-on's logs live",
        subtype="DIR_PATH",
        default=DEFAULT_DATA_ROOT,
    )
    log_level: EnumProperty(
        name="Log level",
        description="How much the add-on prints to the system console",
        items=[
            ("quiet", "Quiet", "Print nothing; stage states stay visible in the panel"),
            ("info", "Info", "Print the add-on's [stageloom] diagnostics"),
        ],
        default="info",
        update=_log_level_changed,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "port")
        layout.prop(self, "timeout")
        layout.prop(self, "playback_timeout")
        layout.prop(self, "data_root")
        layout.prop(self, "log_level")


def _pref(name, fallback):
    """One preference value, or the fallback when the add-on is not registered
    (headless tools, tests that import the engine directly)."""
    try:
        prefs = bpy.context.preferences.addons[__package__.rsplit(".", 1)[0]].preferences
        return getattr(prefs, name)
    except (KeyError, AttributeError):
        return fallback


def data_root():
    """The data root as an absolute path; ``~`` is resolved."""
    root = _pref("data_root", DEFAULT_DATA_ROOT) or DEFAULT_DATA_ROOT
    root = os.path.expanduser(root)
    if not os.path.isabs(root):
        root = os.path.abspath(bpy.path.abspath(root))
    return root


def _migrate_old_data_root():
    """Move a saved preference still on the legacy default to the extension dir."""
    try:
        settings = bpy.context.preferences.addons[__package__.rsplit(".", 1)[0]].preferences
    except (KeyError, AttributeError):
        return
    old = os.path.expanduser(OLD_DATA_ROOT)
    if os.path.expanduser(settings.data_root) == old:
        settings.data_root = DEFAULT_DATA_ROOT
        log(
            "[stageloom] data root moved from %s to %s" % (old, DEFAULT_DATA_ROOT),
            flush=True,
        )


def _migrate_old_port():
    """Move a saved preference still on the legacy default to the new one."""
    try:
        settings = bpy.context.preferences.addons[__package__.rsplit(".", 1)[0]].preferences
    except (KeyError, AttributeError):
        return
    if settings.port == OLD_DEFAULT_PORT:
        settings.port = DEFAULT_PORT
        log(
            "[stageloom] port preference 9130 (the old default, BlenderKit's) moved to %d; "
            "change it in Preferences > Add-ons if you need 9130" % DEFAULT_PORT,
            flush=True,
        )


def _test_port():
    """The port requested by the headless test runner, or None outside tests."""
    raw = os.environ.get(TEST_PORT_ENV)
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        return None
    if not 1024 <= port <= 65535 or port == DEFAULT_PORT:
        return None
    return port


def _apply_test_port():
    """Isolate an unmodified default port during headless test registration.

    Only a preference still at the production default is replaced. A saved
    non-default port (or a later preference change) is left alone, so saved
    port behavior and re-enables are unchanged.
    """
    port = _test_port()
    if port is None:
        return
    try:
        settings = bpy.context.preferences.addons[__package__.rsplit(".", 1)[0]].preferences
    except (KeyError, AttributeError):
        return
    if settings.port == DEFAULT_PORT:
        settings.port = port


def register():
    bpy.utils.register_class(StageloomPreferences)
    refresh_log_level()
    _migrate_old_port()
    _migrate_old_data_root()
    _apply_test_port()


def unregister():
    safe_unregister(StageloomPreferences)
