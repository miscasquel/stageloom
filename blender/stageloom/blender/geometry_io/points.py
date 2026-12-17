"""Point-cloud read/write: positions, radii and the native point colour."""

import numpy as np

from .. import validation
from . import common as _common
from .common import GeometryIOError, _active_color, _color_bytes


def write_color_attribute(owner, colors, section_name):
    """Resolve the shared colour writer dynamically so module-level patches of
    either this module or ``geometry_io.common`` take effect."""
    return _common.write_color_attribute(owner, colors, section_name)


# Blender's default point radius: absent ``pts.radii`` resets every point here.
POINT_RADIUS_DEFAULT = 0.01


def points_to_sections(cloud, prefix="", notes=None):
    """Read a point cloud into ``pts.*`` sections. ``prefix`` namespaces a
    definition's sections (§5.2). ``notes`` collects conversion losses."""
    n = len(cloud.points)
    if n == 0:
        return []
    name = prefix + "pts"
    positions = np.empty(n * 3, dtype=np.float32)
    cloud.points.foreach_get("co", positions)
    sections = [(name + ".positions", "f32", positions.reshape(-1, 3))]

    radii = np.empty(n, dtype=np.float32)
    cloud.points.foreach_get("radius", radii)
    # Emit radii even when every value is zero: presence distinguishes authored
    # zero radii from an absent legacy channel (which receives as 0.01).
    sections.append((name + ".radii", "f32", radii))

    colors = read_point_colors(cloud)
    if colors is not None:
        sections.append((name + ".colors", "u8", colors))
    return sections


def read_point_colors(cloud):
    """The active point-domain colour attribute as wire u8 N×4 sRGB, or None.

    The same colour-space mapping as ``read_colors``: BYTE_COLOR is direct,
    FLOAT_COLOR is linear and converted to sRGB before quantisation.
    """
    attr = _active_color(cloud)
    if attr is None or attr.domain != "POINT":
        return None
    return _color_bytes(attr, len(cloud.points))


def sections_to_points(cloud, sections, validated=False):
    """Rebuild a point cloud from ``pts.*`` sections, in place.

    Absent ``pts.radii`` means "no per-point radii": every radius is reset to
    Blender's default rather than keeping a previous response's values.
    """
    if validated:
        by_name = validation.index_sections(sections)
    else:
        by_name = validation.validate_sections(sections, vectorized=True)

    positions = by_name.get("pts.positions")
    if positions is None:
        if any(name.startswith("pts.") for name in by_name):
            raise GeometryIOError("point group is incomplete: pts.positions is missing")
        cloud.resize(0)
        return cloud
    # The shared validator checked dtype, xyz shape, radii and colour counts;
    # finish every conversion before touching the live cloud so an unexpected
    # conversion failure leaves it intact.
    positions = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
    n = len(positions)
    radii = by_name.get("pts.radii")
    if radii is None:
        radii_array = np.full(n, POINT_RADIUS_DEFAULT, dtype=np.float32)
    else:
        radii_array = np.asarray(radii, dtype=np.float32).reshape(-1)
    colors = by_name.get("pts.colors")
    colors_array = (
        None if colors is None
        else np.ascontiguousarray(colors, dtype=np.uint8).reshape(-1, 4)
    )

    cloud.resize(n)
    cloud.points.foreach_set("co", positions.reshape(-1))
    cloud.points.foreach_set("radius", radii_array)
    cloud.points.update()
    write_point_colors(cloud, colors_array)
    return cloud


def write_point_colors(cloud, colors):
    """Create or update the byte-colour attribute of a point cloud.

    ``None`` removes the native colour channel when the frame no longer
    carries ``pts.colors``.
    """
    write_color_attribute(cloud, colors, "pts.colors")
