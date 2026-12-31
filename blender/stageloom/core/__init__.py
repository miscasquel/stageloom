"""Pure core of the Stageloom add-on. Must not import bpy.

Covers the protocol codec, hashing and request IDs. Everything here is testable
without Blender or Grasshopper.
"""

from .codec import PROTOCOL_VERSION as PROTOCOL_VERSION
from .compat import APP_VERSION as APP_VERSION

# Optional `caps` vocabulary (protocol §4.1/§4.3, §8). `blocks/2` means the peer
# reads multi-part definition entries (`definitions[i].parts > 1`) and their
# `idef.<i>.<part>.*` namespace. `handshake/1` means the peer sends `app` in
# hello and understands `welcome` and the `version_mismatch` refusal. They are
# negotiation flags, never hashed.
CAP_BLOCKS_2 = "blocks/2"
CAP_HANDSHAKE_1 = "handshake/1"
# `objects/1` means the peer reads the object/collection/material tables,
# placement-object rows and per-element material sections (protocol §5.3).
CAP_OBJECTS_1 = "objects/1"
