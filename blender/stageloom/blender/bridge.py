"""Queues and connection-session ownership between the server and the engine.

The socket thread never touches bpy. It decodes frames and puts them here; while
the engine is active, the main thread drains them from a timer (5 ms while
waiting or hot, 20 ms otherwise). A file with no stages has no timer at all.
Outgoing frames go the other way. `state` is written by the socket thread and
read by the UI; the values are simple enough that no lock is needed.

Each accepted socket is one connection session. The registry below owns its
document, capability list, claimed stage keys and timestamp; a stage key has at
most one live owner, and incoming frames carry the session id that sent them.
The legacy `state` keys stay coherent for the UI and the direct tests: one
session looks exactly like the old global values, while several sessions derive
deterministic values.
"""

import queue
import threading
import time

INCOMING = queue.Queue()  # (header dict, sections dict[, session_id])

state = {
    "listening": False,
    "connected": False,
    # Live client sockets. `connected` says a `hello` has been seen; this says how
    # many sockets would actually receive a frame, which is what decides whether a
    # request can be sent at all.
    "clients": 0,
    "doc": "",
    "connected_at": 0.0,
    # The `caps` list from the peer's last `hello` (protocol §8). Absent means
    # no capabilities, never the newest; the sender falls back to one
    # single-part definition per part rather than emitting a multi-part frame
    # an old peer cannot read.
    "caps": [],
    "error": "",
    "notice": "",
}

_LOCK = threading.RLock()
_SESSIONS = {}  # session id -> _Session, open sockets only
_OWNERS = {}  # stage key -> owning session id
_CLOSED = set()  # session ids that were closed; never reopened or reused
_RELEASED = set()  # stage keys whose owner went away since the last engine pass
# What this module last wrote to the legacy state fields playback snapshots.
# A direct test mutation differs from this snapshot and stays visible to the
# legacy token without making ordinary multi-session traffic look like one.
_PUBLISHED = {
    "doc": state["doc"],
    "connected_at": state["connected_at"],
    "clients": state["clients"],
}


class _Session(object):
    __slots__ = ("sid", "doc", "caps", "claims", "accepted", "connected_at", "open")

    def __init__(self, sid):
        self.sid = sid
        self.doc = ""
        self.caps = []
        self.claims = frozenset()
        self.accepted = False
        self.connected_at = 0.0
        self.open = True


def _publish_locked():
    for key in _PUBLISHED:
        _PUBLISHED[key] = state.get(key)


def _refresh_state_locked():
    """Derive the legacy UI state from the live sessions deterministically."""
    sessions = [session for session in _SESSIONS.values() if session.open]
    state["clients"] = len(sessions)
    accepted = [session for session in sessions if session.accepted]
    if accepted:
        state["connected"] = True
        docs = []
        for session in accepted:
            if session.doc and session.doc not in docs:
                docs.append(session.doc)
        state["doc"] = ", ".join(docs)
        if len(accepted) == 1:
            state["caps"] = list(accepted[0].caps)
        else:
            state["caps"] = sorted(
                {cap for session in accepted for cap in session.caps}
            )
        state["connected_at"] = max(
            session.connected_at for session in accepted
        )
    else:
        state["connected"] = False
        state["doc"] = ""
        state["caps"] = []
    _publish_locked()


def _hello_fields(header):
    """``(doc, caps, claimed keys)`` from one hello, ignoring malformed parts."""
    if not isinstance(header, dict):
        header = {}
    doc = header.get("doc") or ""
    raw_caps = header.get("caps")
    caps = (
        [cap for cap in raw_caps if isinstance(cap, str)]
        if isinstance(raw_caps, list)
        else []
    )
    keys = []
    seen = set()
    for entry in header.get("stages") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("key")
        if isinstance(key, str) and key and key not in seen:
            seen.add(key)
            keys.append(key)
    return doc, caps, keys


def post_incoming(header, sections, session_id=None):
    """Queue one decoded frame for the main thread.

    ``session_id`` is None for direct/legacy callers; a server frame carries
    the connection session that sent it.
    """
    if session_id is None:
        INCOMING.put((header, sections))
    else:
        INCOMING.put((header, sections, session_id))


def drain_incoming():
    """All queued (header, sections[, session_id]) items, oldest first."""
    items = []
    while True:
        try:
            items.append(INCOMING.get_nowait())
        except queue.Empty:
            break
    return items


def clear_incoming():
    """Discard every queued frame.

    A file load or a fresh registration starts a new session: a decoded frame
    from the previous document must not be applied to the new one, even when a
    stage key happens to coincide. Returns how many frames were dropped.
    """
    return len(drain_incoming())


# ------------------------------------------------------------ session registry

def session_open(session_id):
    """Open a socket session, or return False for an already-closed id."""
    with _LOCK:
        existing = _SESSIONS.get(session_id)
        if existing is not None and existing.open:
            return True
        if session_id in _CLOSED:
            return False
        _SESSIONS[session_id] = _Session(session_id)
        _refresh_state_locked()
        return True


def session_hello(session_id, header, touch=True):
    """Atomically validate and register one hello's claims and metadata.

    Returns ``(True, None)`` when accepted. If any claimed key belongs to
    another live session, returns ``(False, key)`` and mutates nothing: the
    active owner, document, capabilities and timestamp stay as they were.
    """
    doc, caps, keys = _hello_fields(header)
    with _LOCK:
        session = _SESSIONS.get(session_id)
        if session is None or not session.open:
            return False, None
        new_claims = frozenset(keys)
        same = (
            session.accepted
            and session.doc == doc
            and session.caps == caps
            and session.claims == new_claims
        )
        if same and not touch:
            return True, None
        for key in keys:
            owner = _OWNERS.get(key)
            if owner is not None and owner != session_id:
                other = _SESSIONS.get(owner)
                if other is not None and other.open:
                    return False, key
                _OWNERS.pop(key, None)
                _RELEASED.add(key)
        for key in set(session.claims) - new_claims:
            if _OWNERS.get(key) == session_id:
                _OWNERS.pop(key, None)
                _RELEASED.add(key)
        for key in new_claims:
            _OWNERS[key] = session_id
            _RELEASED.discard(key)
        session.doc = doc
        session.caps = list(caps)
        session.claims = new_claims
        session.accepted = True
        if touch or not same:
            session.connected_at = time.time()
        state["error"] = ""
        _refresh_state_locked()
        return True, None


def session_close(session_id):
    """Close one session and release only the claims and state it owned."""
    with _LOCK:
        session = _SESSIONS.pop(session_id, None)
        if session is None:
            return False
        _CLOSED.add(session_id)
        for key, owner in list(_OWNERS.items()):
            if owner == session_id:
                _OWNERS.pop(key, None)
                _RELEASED.add(key)
        _refresh_state_locked()
        return True


def close_all_sessions():
    """Close every live session (server stop/restart)."""
    with _LOCK:
        for session_id in _SESSIONS:
            _CLOSED.add(session_id)
        _SESSIONS.clear()
        for key in _OWNERS:
            _RELEASED.add(key)
        _OWNERS.clear()
        _refresh_state_locked()


def take_released_stage_keys():
    """Stage keys that lost their owner since the previous engine pass."""
    with _LOCK:
        if not _RELEASED:
            return ()
        keys = frozenset(_RELEASED)
        _RELEASED.clear()
        return keys


def has_sessions():
    with _LOCK:
        return bool(_SESSIONS)


def session_is_open(session_id):
    with _LOCK:
        session = _SESSIONS.get(session_id)
        return bool(session is not None and session.open)


def session_is_accepted(session_id):
    with _LOCK:
        session = _SESSIONS.get(session_id)
        return bool(session is not None and session.open and session.accepted)


def accepted_session_count():
    with _LOCK:
        return sum(
            1
            for session in _SESSIONS.values()
            if session.open and session.accepted
        )


def session_owns(session_id, stage_key):
    with _LOCK:
        session = _SESSIONS.get(session_id)
        if session is None or not session.open or not session.accepted:
            return False
        return _OWNERS.get(stage_key) == session_id


def stage_owner(stage_key):
    with _LOCK:
        owner = _OWNERS.get(stage_key)
        if owner is None:
            return None
        session = _SESSIONS.get(owner)
        if session is None or not session.open or not session.accepted:
            return None
        return owner


def session_token(session_id):
    """Stable identity token for one accepted session, or None if gone."""
    with _LOCK:
        session = _SESSIONS.get(session_id)
        if session is None or not session.open or not session.accepted:
            return None
        return (
            session.sid,
            session.connected_at,
            session.doc,
            tuple(session.caps),
            tuple(sorted(session.claims)),
        )


def legacy_state_overrides():
    """Legacy state fields mutated outside this module since its last write.

    Direct tests change ``bridge.state`` by hand (for example a document
    change). Keeping those overrides in the playback token preserves that
    legacy behavior without folding ordinary multi-session updates into the
    token of an unrelated stage.
    """
    with _LOCK:
        return (
            state.get("doc")
            if state.get("doc") != _PUBLISHED.get("doc")
            else None,
            state.get("connected_at")
            if state.get("connected_at") != _PUBLISHED.get("connected_at")
            else None,
            state.get("clients")
            if state.get("clients") != _PUBLISHED.get("clients")
            else None,
        )


def session_frame_allowed(session_id, header):
    """Whether one session may submit this frame now.

    Closed sessions can never submit anything. Schema, response and error
    frames that name a stage key are accepted only from the live owner of that
    key; a hello is handled by the hello path itself.
    """
    with _LOCK:
        session = _SESSIONS.get(session_id)
        if session is None or not session.open:
            return False
        if not isinstance(header, dict):
            return False
        mtype = header.get("type")
        if mtype == "hello":
            return True
        if mtype not in ("schema", "response", "error"):
            return True
        if "stage" not in header:
            return True
        stage_key = header.get("stage")
        if not isinstance(stage_key, str):
            return False
        return session.accepted and _OWNERS.get(stage_key) == session_id


def stage_connected(stage_key):
    """Whether the stage's owning session is live/accepted.

    With no real session registry (direct unit tests that set ``state`` by
    hand) this falls back to the legacy global connection flag.
    """
    with _LOCK:
        if not _SESSIONS:
            return bool(state.get("connected"))
        owner = _OWNERS.get(stage_key)
        if owner is None:
            return False
        session = _SESSIONS.get(owner)
        return bool(session is not None and session.open and session.accepted)


def stage_has_socket(stage_key):
    """Whether the stage has a live owner socket (legacy fallback: clients)."""
    with _LOCK:
        if not _SESSIONS:
            return bool(state.get("clients"))
        owner = _OWNERS.get(stage_key)
        if owner is None:
            return False
        session = _SESSIONS.get(owner)
        return bool(session is not None and session.open and session.accepted)


def stage_caps(stage_key):
    """The owning session's advertised capabilities (legacy: global caps)."""
    with _LOCK:
        if not _SESSIONS:
            return state.get("caps")
        owner = _OWNERS.get(stage_key)
        if owner is None:
            return []
        session = _SESSIONS.get(owner)
        if session is None or not session.open or not session.accepted:
            return []
        return list(session.caps)


# ------------------------------------------------------------ legacy state API

def set_connected(doc):
    with _LOCK:
        state["connected"] = True
        state["doc"] = doc or ""
        state["connected_at"] = time.time()
        state["error"] = ""
        _publish_locked()


def set_disconnected(reason=""):
    with _LOCK:
        state["connected"] = False
        state["doc"] = ""
        # The next peer negotiates its own capabilities; keeping this client's
        # would let a later send claim a capability nobody advertised.
        state["caps"] = []
        if reason:
            state["error"] = reason
        _publish_locked()


def set_listening(listening):
    with _LOCK:
        state["listening"] = bool(listening)


def set_clients(count):
    """How many client sockets the server is holding. A frame can only be
    delivered to a non-zero number of them."""
    with _LOCK:
        state["clients"] = int(count)
        _publish_locked()
