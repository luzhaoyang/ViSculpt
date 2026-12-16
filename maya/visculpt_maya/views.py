"""Local orthographic review of world-space centimetre meshes. No Maya/GL calls.

Columns look from +Z, +X, -Z and -X toward the selection, world +Y up.
The mask uses the dominant barycentric vertex of the nearest surface sample.
Its pixel counts are visibility hints, not proof that a particular ID is visible.
"""

import math
from pathlib import Path
import struct
import zlib

from .geometry import validate_mesh


# name, horizontal axis, depth axis, horizontal sign, depth sign
_EYES = (("+Z", 0, 2, 1, 1), ("+X", 2, 0, -1, 1),
         ("-Z", 0, 2, -1, -1), ("-X", 2, 0, 1, -1))
_ROWS = ("MASK", "BEFORE", "AFTER", "DELTA")
_BG = bytes((23, 31, 43))
_INK = bytes((224, 232, 245))
_MASK = (bytes((65, 76, 91)), bytes((60, 197, 181)),
         bytes((255, 186, 65)), bytes((222, 125, 214)))


def _ramp(stops):
    colors = []
    for value in range(256):
        t = value * (len(stops) - 1) / 255
        k = min(int(t), len(stops) - 2)
        colors.append(bytes(round(a + (b - a) * (t - k))
                            for a, b in zip(stops[k], stops[k + 1])))
    return colors


_HEAT = _ramp(((52, 64, 81), (46, 117, 207), (51, 205, 192),
               (253, 224, 93), (250, 98, 54)))
_CLAY = _ramp(((45, 55, 73), (151, 165, 180), (247, 241, 228)))


def _normals(points, triangles):
    sums = [[0., 0., 0.] for _ in points]
    for a, b, c in triangles:
        x, y, z = points[a]
        u, v, w = points[b]
        p, q, r = points[c]
        u, v, w = u - x, v - y, w - z
        p, q, r = p - x, q - y, r - z
        nx, ny, nz = v * r - w * q, w * p - u * r, u * q - v * p
        for i in (a, b, c):
            sums[i][0] += nx
            sums[i][1] += ny
            sums[i][2] += nz
    result = []
    for xyz in sums:
        n = math.hypot(*xyz) or 1.
        result.append(tuple(d / n for d in xyz))
    return result


def _raster(points, normals, triangles, eye, center, scale, size, field, mask):
    """Return clay plus a mask or heat map using the same depth test."""
    _, h, d, sx, sz = eye
    mid = (size - 1) / 2
    projected = []
    for p, n, value in zip(points, normals, field):
        light = .72 * sz * n[d] + .53 * n[1] - .43 * sx * n[h]
        if sz * n[d] < 0:
            light = -light
        lum = 197 * max(0., light) + 55 * abs(n[d])
        projected.append((mid + sx * scale * (p[h] - center[h]),
                          mid - scale * (p[1] - center[1]), sz * p[d], lum, value))
    depth = [-math.inf] * (size * size)
    clay = [_BG] * len(depth)
    colors = [_BG] * len(depth)
    for a, b, c in triangles:
        x, y, z, l, r = projected[a]
        ux, uy, uz, ul, ur = projected[b]
        vx, vy, vz, vl, vr = projected[c]
        x0, x1 = max(0, math.ceil(min(x, ux, vx))), min(size-1, math.floor(max(x, ux, vx)))
        if x0 > x1:
            continue
        y0, y1 = max(0, math.ceil(min(y, uy, vy))), min(size-1, math.floor(max(y, uy, vy)))
        if y0 > y1:
            continue
        ux, uy, vx, vy = ux - x, uy - y, vx - x, vy - y
        det = ux * vy - uy * vx
        if abs(det) < 1e-10:
            continue
        du, dv = vy / det, -uy / det
        for row in range(y0, y1 + 1):
            bu = -vx * (row - y) / det
            bv = ux * (row - y) / det
            for col in range(x0, x1 + 1):
                u, v = du * (col - x) + bu, dv * (col - x) + bv
                w = 1 - u - v
                if u < -1e-9 or v < -1e-9 or w < -1e-9:
                    continue
                i = row * size + col
                t = z*w + uz*u + vz*v
                if t <= depth[i]:
                    continue
                depth[i] = t
                clay[i] = _CLAY[round(l*w + ul*u + vl*v)]
                if mask:
                    k = r if w >= u and w >= v else (ur if u >= v else vr)
                    colors[i] = _MASK[k]
                else:
                    colors[i] = _HEAT[round(r*w + ur*u + vr*v)]
    counts = {}
    if mask:
        for key, value in zip(("other", "allow", "seed", "lock"), _MASK):
            counts[key] = colors.count(value)
    return b"".join(clay), b"".join(colors), counts


# Five octal rows of three pixels per glyph, to avoid a font dependency.
_FONT = dict(zip("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+-. ",
                 ("75557 26227 71747 71717 55711 74717 74757 71222 75757 75717 "
                  "25755 65656 74447 65556 74647 74644 74557 55755 72227 11152 "
                  "55655 44447 57755 57555 25552 75744 25573 75655 74717 72222 "
                  "55557 55552 55775 55255 55222 71247 02720 00700 00002 00000").split()))


def _png(path, width, height, rgb):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    stride = width * 3
    rows = b"".join(b"\0" + rgb[i:i+stride] for i in range(0, len(rgb), stride))
    data = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    with Path(path).open("xb") as out:
        out.write(b"\x89PNG\r\n\x1a\n" + data)


def render(path, points, faces, after, allow, locked, seeds, max_mm, size=224):
    """Write a new contact sheet and return JSON metadata. IDs are zero-based."""
    if type(size) is not int or not 48 <= size <= 768:
        raise ValueError("Tile size must be 48..768 pixels")
    if type(max_mm) not in (float, int) or not 0 < max_mm <= 10:
        raise ValueError("Invalid heat scale in millimetres")
    if len(points) != len(after) or not faces:
        raise ValueError("Expected a single shared, nonempty topology")
    validate_mesh(points, faces)
    validate_mesh(after, faces)
    if any(type(i) is not int or not 0 <= i < len(points)
           for ids in (allow, locked, seeds) for i in ids):
        raise ValueError("Bad vertex ID")
    allow, locked, seeds = set(allow), set(locked), set(seeds)
    if not allow or not seeds <= allow - locked:
        raise ValueError("Check crop and seeds")
    triangles = [(f[0], f[j], f[j+1]) for f in faces for j in range(1, len(f)-1)]
    labels = [3 if i in locked else 2 if i in seeds else 1 if i in allow else 0
              for i in range(len(points))]
    distance = [10 * math.dist(p, q) for p, q in zip(points, after)]
    heat = [min(255., d * 255 / max_mm) for d in distance]
    normals = _normals(points, triangles)
    changed_normals = _normals(after, triangles)
    # Fit one shared crop to both meshes. Render every face, including occluders.
    bounds = [[pos[i][k] for pos in (points, after) for i in allow] for k in range(3)]
    center = [(min(a) + max(a)) / 2 for a in bounds]
    span_cm = max(1., max_mm, 1.32 * max(max(a) - min(a) for a in bounds))
    scale = (size-1) / span_cm
    font = 2 if size >= 120 else 1
    gap = 6
    left, top = 30 * font, 14 * font
    width = left + 4 * (size + gap)
    bottom = top + 4 * (size + gap)
    height = bottom + 25 * font
    pixels = bytearray(bytes((11, 17, 26)) * width * height)

    def label(x, y, value, color=_INK):
        for ch in value:
            for j, row in enumerate(_FONT[ch]):
                for k in range(3):
                    if int(row) & (4 >> k):
                        for line in range(font):
                            offset = 3 * ((y + j * font + line) * width + x + k * font)
                            pixels[offset:offset+3*font] = color * font
            x += font * 4

    label(4 * font, 5 * font, "Y UP")
    for i, title in enumerate(_ROWS):
        label(4 * font, top + i * (size + gap) + size//2 - 2*font, title)
    visible = {}
    for col, eye in enumerate(_EYES):
        x = left + col * (size + gap)
        label(x + size//2 - 4*font, 5 * font, eye[0])
        args = triangles, eye, center, scale, size
        pre, mask, visible[eye[0]] = _raster(points, normals, *args, labels, True)
        post, delta, _ = _raster(after, changed_normals, *args, heat, False)
        for row, tile in enumerate((mask, pre, post, delta)):
            y = top + row * (size + gap)
            for k in range(size):
                offset = 3 * (width * (y + k) + x)
                pixels[offset:offset+3*size] = tile[k*3*size:(k+1)*3*size]

    for i, name in enumerate(("ALLOW", "SEED", "LOCK")):
        label(left + i*25*font, bottom + 3*font, name, _MASK[i+1])
    label(left + 3*size - 12*font, bottom + 3*font, "WIDTH %.4G MM" % (span_cm * 10))
    label(left, bottom + 14*font, "0")
    bar = b"".join(_HEAT[round(i*255/(size-1))] for i in range(size))
    for line in range(5*font):
        offset = 3 * ((bottom + 14*font + line) * width + left + 6*font)
        pixels[offset:offset+len(bar)] = bar
    label(left + size + 10*font, bottom + 14*font, "%.4G MM" % max_mm)
    label(left + 3*size - 12*font, bottom + 14*font, "PEAK %.4G MM" % max(distance))
    _png(path, width, height, pixels)
    return {
        "width": width, "height": height, "tile_px": size, "columns": [e[0] for e in _EYES],
        "rows": list(_ROWS), "up": "+Y", "center_cm": center, "view_width_mm": span_cm * 10,
        "peak_mm": max(distance), "heat_cap_mm": max_mm, "mask_pixels": visible,
        "mask_method": "Visible surface samples, dominant vertex. Zero can mean occluded or subpixel.",
    }
