#!/usr/bin/env python3
"""Centered 80% key blob + tangent join to the thumb circle."""

from __future__ import annotations

import io
import math

import cairo
import tkinter as tk

KEY_BALL_SCALE = 0.80
Pt = tuple[float, float]


def key_shape(hit_w: float, hit_h: float, hit_x: float, hit_y: float) -> tuple[float, float, float, float, float]:
    kw = max(12.0, hit_w * KEY_BALL_SCALE)
    kh = max(12.0, hit_h * KEY_BALL_SCALE)
    kx = hit_x + (hit_w - kw) * 0.5
    ky = hit_y + (hit_h - kh) * 0.5
    kr = min(kh * 0.30, kw * 0.30, 16.0)
    return kx, ky, kw, kh, kr


def capsule_anchor(x: float, y: float, w: float, h: float, fx: float, fy: float) -> tuple[float, float, float]:
    r = min(w, h) * 0.5
    if w >= h:
        return min(max(fx, x + r), x + w - r), y + h * 0.5, r
    return x + w * 0.5, min(max(fy, y + r), y + h - r), r


def _rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    return int(c[0:2], 16) / 255.0, int(c[2:4], 16) / 255.0, int(c[4:6], 16) / 255.0


def _rgb_to_hsl(r: float, g: float, b: float) -> tuple[float, float, float]:
    mx, mn = max(r, g, b), min(r, g, b)
    lite = (mx + mn) * 0.5
    if mx <= mn + 1e-6:
        return 0.0, 0.0, lite
    delta = mx - mn
    sat = delta / (1.0 - abs(2.0 * lite - 1.0) + 1e-6)
    if mx == r:
        hue = ((g - b) / delta) % 6.0
    elif mx == g:
        hue = (b - r) / delta + 2.0
    else:
        hue = (r - g) / delta + 4.0
    return hue * 60.0, max(0.0, min(1.0, sat)), lite


def _hsl_to_rgb(h: float, s: float, lite: float) -> tuple[float, float, float]:
    h = h % 360.0
    c = (1.0 - abs(2.0 * lite - 1.0)) * s
    x = c * (1.0 - abs((h / 60.0) % 2.0 - 1.0))
    m = lite - c * 0.5
    if h < 60.0:
        rp, gp, bp = c, x, 0.0
    elif h < 120.0:
        rp, gp, bp = x, c, 0.0
    elif h < 180.0:
        rp, gp, bp = 0.0, c, x
    elif h < 240.0:
        rp, gp, bp = 0.0, x, c
    elif h < 300.0:
        rp, gp, bp = x, 0.0, c
    else:
        rp, gp, bp = c, 0.0, x
    return rp + m, gp + m, bp + m


def _hex_from_rgb(r: float, g: float, b: float) -> str:
    return (
        f"#{int(max(0.0, min(1.0, r)) * 255.0 + 0.5):02x}"
        f"{int(max(0.0, min(1.0, g)) * 255.0 + 0.5):02x}"
        f"{int(max(0.0, min(1.0, b)) * 255.0 + 0.5):02x}"
    )


def _mix_hsl(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    h1, s1, l1 = _rgb_to_hsl(*_rgb(a))
    h2, s2, l2 = _rgb_to_hsl(*_rgb(b))
    dh = (h2 - h1 + 180.0) % 360.0 - 180.0
    hue = (h1 + dh * t) % 360.0
    sat = s1 + (s2 - s1) * t
    sat = max(sat, max(s1, s2) * 0.55)
    lite = l1 + (l2 - l1) * t
    return _hex_from_rgb(*_hsl_to_rgb(hue, sat, lite))


def lighten_hex(color: str, t: float) -> str:
    t = max(0.0, min(1.0, float(t)))
    r, g, b = _rgb(color)
    return _hex_from_rgb(r + (1.0 - r) * t, g + (1.0 - g) * t, b + (1.0 - b) * t)


def mix_hex(a: str, b: str, t: float, *, pivot: str | None = None) -> str:
    t = max(0.0, min(1.0, float(t)))
    if t <= 0.0:
        return a
    if t >= 1.0:
        return b
    if a.lower() == b.lower():
        return a
    _, s1, _ = _rgb_to_hsl(*_rgb(a))
    _, s2, _ = _rgb_to_hsl(*_rgb(b))
    if min(s1, s2) < 0.12:
        return lighten_hex(a, t) if s2 < s1 else _mix_hsl(a, b, t)
    h1, _, _ = _rgb_to_hsl(*_rgb(a))
    h2, _, _ = _rgb_to_hsl(*_rgb(b))
    dh = abs((h2 - h1 + 180.0) % 360.0 - 180.0)
    if pivot and dh > 70.0:
        if t < 0.5:
            return _mix_hsl(a, pivot, t * 2.0)
        return _mix_hsl(pivot, b, (t - 0.5) * 2.0)
    return _mix_hsl(a, b, t)


def _shade(color: str, press: float) -> str:
    r, g, b = _rgb(color)
    t = max(0.0, min(1.0, press)) * 0.28
    r, g, b = r * (1.0 - t), g * (1.0 - t), b * (1.0 - t)
    return f"#{int(r*255):02x}{int(g*255):02x}{int(b*255):02x}"


def _clamp_rr(w: float, h: float, r: float) -> float:
    return max(0.75, min(r, min(w, h) * 0.5 - 0.05))


def far_box_point(
    tx: float, ty: float, kx: float, ky: float, kw: float, kh: float,
) -> tuple[float, float]:
    """Box-edge hit opposite the thumb, along thumb → center."""
    cx, cy = kx + kw * 0.5, ky + kh * 0.5
    dx, dy = cx - tx, cy - ty
    if abs(dx) < 1e-5 and abs(dy) < 1e-5:
        return kx + kw, cy
    ts: list[float] = []
    if abs(dx) > 1e-8:
        ts.append((kx - tx) / dx)
        ts.append((kx + kw - tx) / dx)
    if abs(dy) > 1e-8:
        ts.append((ky - ty) / dy)
        ts.append((ky + kh - ty) / dy)
    far_t = 0.0
    for t in ts:
        if t <= 1e-4:
            continue
        px, py = tx + dx * t, ty + dy * t
        if kx - 0.6 <= px <= kx + kw + 0.6 and ky - 0.6 <= py <= ky + kh + 0.6:
            if t > far_t:
                far_t = t
    if far_t <= 1e-4:
        return kx + (kw if dx >= 0.0 else 0.0), ky + (kh if dy >= 0.0 else 0.0)
    return tx + dx * far_t, ty + dy * far_t


def ray_box_exit(
    ox: float, oy: float, dx: float, dy: float,
    kx: float, ky: float, kw: float, kh: float,
) -> tuple[float, float]:
    if abs(dx) < 1e-8 and abs(dy) < 1e-8:
        return ox, oy
    ts: list[float] = []
    if abs(dx) > 1e-8:
        ts.append((kx - ox) / dx)
        ts.append((kx + kw - ox) / dx)
    if abs(dy) > 1e-8:
        ts.append((ky - oy) / dy)
        ts.append((ky + kh - oy) / dy)
    far_t = 0.0
    for t in ts:
        if t <= 1e-4:
            continue
        px, py = ox + dx * t, oy + dy * t
        if kx - 0.6 <= px <= kx + kw + 0.6 and ky - 0.6 <= py <= ky + kh + 0.6:
            if t > far_t:
                far_t = t
    if far_t <= 1e-4:
        return ox + dx, oy + dy
    return ox + dx * far_t, oy + dy * far_t


def roundrect_sdf(px: float, py: float, kx: float, ky: float, kw: float, kh: float, r: float) -> float:
    cx, cy = kx + kw * 0.5, ky + kh * 0.5
    dx = abs(px - cx) - (kw * 0.5 - r)
    dy = abs(py - cy) - (kh * 0.5 - r)
    return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - r


def _roundrect_path(ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = _clamp_rr(w, h, r)
    ctx.new_path()
    _append_roundrect(ctx, x, y, w, h, r)


def _append_roundrect(ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = _clamp_rr(w, h, r)
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi * 0.5, 0.0)
    ctx.arc(x + w - r, y + h - r, r, 0.0, math.pi * 0.5)
    ctx.arc(x + r, y + h - r, r, math.pi * 0.5, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, math.pi * 1.5)
    ctx.close_path()


def _quad_area(pts: tuple[Pt, Pt, Pt, Pt]) -> float:
    a = 0.0
    for i in range(4):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % 4]
        a += x1 * y2 - x2 * y1
    return 0.5 * a


def _on_outer_quarter(ci: int, pt: Pt, cc: Pt) -> bool:
    dx, dy = pt[0] - cc[0], pt[1] - cc[1]
    pad = 0.55
    if ci == 0:
        return dx <= pad and dy <= pad
    if ci == 1:
        return dx >= -pad and dy <= pad
    if ci == 2:
        return dx >= -pad and dy >= -pad
    return dx <= pad and dy >= -pad


def _signed_dist(p: Pt, a: Pt, b: Pt) -> float:
    lx, ly = b[0] - a[0], b[1] - a[1]
    length = math.hypot(lx, ly) or 1.0
    return ((p[0] - a[0]) * ly - (p[1] - a[1]) * lx) / length


def _supports_roundrect(a: Pt, b: Pt, centers: tuple[Pt, ...], kr: float) -> bool:
    dists = [_signed_dist(c, a, b) for c in centers]
    slack = 0.65
    return all(d >= kr - slack for d in dists) or all(d <= -(kr - slack) for d in dists)


def _external_tangents(c1: Pt, r1: float, c2: Pt, r2: float) -> list[tuple[Pt, Pt]]:
    dx, dy = c2[0] - c1[0], c2[1] - c1[1]
    d = math.hypot(dx, dy)
    if d < 1e-6:
        return []
    diff = r1 - r2
    if d * d <= diff * diff + 1e-6:
        return []
    ux, uy = dx / d, dy / d
    phi = math.acos(max(-1.0, min(1.0, diff / d)))
    out: list[tuple[Pt, Pt]] = []
    for sign in (1.0, -1.0):
        c, s = math.cos(sign * phi), math.sin(sign * phi)
        nx, ny = ux * c - uy * s, ux * s + uy * c
        out.append((
            (c1[0] + r1 * nx, c1[1] + r1 * ny),
            (c2[0] + r2 * nx, c2[1] + r2 * ny),
        ))
    return out


def _corner_centers(kx: float, ky: float, kw: float, kh: float, kr: float) -> tuple[Pt, Pt, Pt, Pt]:
    return (
        (kx + kr, ky + kr),
        (kx + kw - kr, ky + kr),
        (kx + kw - kr, ky + kh - kr),
        (kx + kr, ky + kh - kr),
    )


def _arc_angle(ci: int, pt: Pt, cc: Pt) -> float:
    ang = math.atan2(pt[1] - cc[1], pt[0] - cc[0])
    if ci == 0 and ang < 0.0:
        ang += math.tau
    return ang


def _trace_roundrect_cw(
    ctx: cairo.Context,
    start_ci: int,
    start_pt: Pt,
    end_ci: int,
    end_pt: Pt,
    kx: float,
    ky: float,
    kw: float,
    kh: float,
    kr: float,
    centers: tuple[Pt, ...],
) -> None:
    """Clockwise roundrect outline from start contact to end, long way around."""
    arc_lo = (math.pi, -math.pi * 0.5, 0.0, math.pi * 0.5)
    arc_hi = (math.pi * 1.5, 0.0, math.pi * 0.5, math.pi)
    cw_next = (1, 2, 3, 0)

    ci = start_ci
    ctx.arc(
        centers[ci][0], centers[ci][1], kr,
        _arc_angle(ci, start_pt, centers[ci]), arc_hi[ci],
    )
    ci = cw_next[ci]
    for _ in range(4):
        if ci == end_ci:
            ctx.arc(
                centers[ci][0], centers[ci][1], kr,
                arc_lo[ci], _arc_angle(ci, end_pt, centers[ci]),
            )
            return
        ctx.arc(centers[ci][0], centers[ci][1], kr, arc_lo[ci], arc_hi[ci])
        ci = cw_next[ci]
    ctx.line_to(end_pt[0], end_pt[1])


def _hull_join(
    tx: float, ty: float, tr: float,
    kx: float, ky: float, kw: float, kh: float, kr: float,
) -> tuple[Pt, int, Pt, Pt, int, Pt] | None:
    centers = _corner_centers(kx, ky, kw, kh, kr)
    cands: list[tuple[float, int, Pt, Pt]] = []
    for i, cc in enumerate(centers):
        for p_th, p_co in _external_tangents((tx, ty), tr, cc, kr):
            if not _on_outer_quarter(i, p_co, cc):
                continue
            if not _supports_roundrect(p_th, p_co, centers, kr):
                continue
            ang = math.atan2(p_th[1] - ty, p_th[0] - tx)
            cands.append((ang, i, p_th, p_co))
    if len(cands) < 2:
        return None
    best_i, best_j, best_sep = 0, 1, -1.0
    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            sep = abs(math.atan2(
                math.sin(cands[j][0] - cands[i][0]),
                math.cos(cands[j][0] - cands[i][0]),
            ))
            if sep > best_sep:
                best_sep = sep
                best_i, best_j = i, j
    if best_sep < 0.7:
        return None
    a, b = cands[best_i], cands[best_j]
    quad = (a[2], a[3], b[3], b[2])
    if abs(_quad_area(quad)) < 120.0:
        return None
    # (th, co, co, th) clockwise on screen in Y-down.
    if _quad_area(quad) < 0.0:
        a, b = b, a
    return a[2], a[1], a[3], b[2], b[1], b[3]


def _paint_thumb_join(
    ctx: cairo.Context,
    tx: float, ty: float, tr: float,
    kx: float, ky: float, kw: float, kh: float, rr: float,
) -> None:
    inside = roundrect_sdf(tx, ty, kx, ky, kw, kh, rr) <= -tr + 0.75
    join = None if inside else _hull_join(tx, ty, tr, kx, ky, kw, kh, rr)
    if join is not None:
        th_a, ci_a, co_a, th_b, ci_b, co_b = join
        centers = _corner_centers(kx, ky, kw, kh, rr)
        ctx.new_path()
        ctx.move_to(th_a[0], th_a[1])
        ctx.line_to(co_a[0], co_a[1])
        _trace_roundrect_cw(ctx, ci_a, co_a, ci_b, co_b, kx, ky, kw, kh, rr, centers)
        ctx.line_to(th_b[0], th_b[1])
        ctx.arc(
            tx, ty, tr,
            math.atan2(th_b[1] - ty, th_b[0] - tx),
            math.atan2(th_a[1] - ty, th_a[0] - tx),
        )
        ctx.close_path()
        ctx.fill()
        return
    ctx.new_path()
    ctx.arc(tx, ty, tr, 0.0, math.tau)
    ctx.fill()


def _tangent_supports(a: Pt, b: Pt, disks: list[tuple[float, float, float]], slack: float = 0.85) -> bool:
    return all(_signed_dist((cx, cy), a, b) <= -cr + slack for cx, cy, cr in disks)


def _live_disks(disks: list[tuple[float, float, float]]) -> list[int]:
    live: list[int] = []
    for i, (cx, cy, cr) in enumerate(disks):
        inside = False
        for j, (ox, oy, orad) in enumerate(disks):
            if i == j:
                continue
            if math.hypot(cx - ox, cy - oy) + cr <= orad + 0.6:
                inside = True
                break
        if not inside:
            live.append(i)
    return live or [0]


def _wrap_disk_hull(
    disks: list[tuple[float, float, float]],
) -> list[tuple[int, Pt, int, Pt]] | None:
    live = _live_disks(disks)
    start = min(live, key=lambda i: (disks[i][0] - disks[i][2], disks[i][1]))
    steps: list[tuple[int, Pt, int, Pt]] = []
    cur = start
    in_ang = math.pi
    for _ in range(len(live) + 3):
        cx, cy, cr = disks[cur]
        best_turn = None
        best: tuple[int, Pt, Pt] | None = None
        for j in live:
            if j == cur:
                continue
            ox, oy, orad = disks[j]
            for p1, p2 in _external_tangents((cx, cy), cr, (ox, oy), orad):
                if not _tangent_supports(p1, p2, [disks[k] for k in live]):
                    continue
                leave_ang = math.atan2(p1[1] - cy, p1[0] - cx)
                turn = (leave_ang - in_ang) % math.tau
                if turn < 8e-4 or turn > math.tau - 8e-4:
                    continue
                if best_turn is None or turn < best_turn - 1e-6:
                    best_turn = turn
                    best = (j, p1, p2)
                elif best is not None and abs(turn - best_turn) <= 1e-6:
                    if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < math.hypot(
                        best[2][0] - best[1][0], best[2][1] - best[1][1],
                    ):
                        best = (j, p1, p2)
        if best is None:
            return None
        j, p1, p2 = best
        steps.append((cur, p1, j, p2))
        if j == start and steps:
            return steps
        cur = j
        in_ang = math.atan2(p2[1] - disks[j][1], p2[0] - disks[j][0])
    return None


def key_rects_close(
    a: tuple[float, float, float, float, float],
    b: tuple[float, float, float, float, float],
    tol: float = 10.0,
) -> bool:
    return (
        abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol
        and abs(a[2] - b[2]) <= tol and abs(a[3] - b[3]) <= tol
    )


def _paint_key_and_thumbs(
    ctx: cairo.Context,
    key: tuple[float, float, float, float, float],
    thumb_a: tuple[float, float, float],
    thumb_b: tuple[float, float, float] | None = None,
) -> None:
    kx, ky, kw, kh, kr = key
    if kw < 2.0 or kh < 2.0:
        return
    rr = _clamp_rr(kw, kh, kr)
    _roundrect_path(ctx, kx, ky, kw, kh, rr)
    ctx.fill()
    ax, ay, ar = thumb_a
    _paint_thumb_join(ctx, ax, ay, ar, kx, ky, kw, kh, rr)
    if thumb_b is not None:
        bx, by, br = thumb_b
        _paint_thumb_join(ctx, bx, by, br, kx, ky, kw, kh, rr)


def _fill_rubber_band(
    ctx: cairo.Context,
    thumbs: list[tuple[float, float, float]],
    keys: list[tuple[float, float, float, float, float]],
) -> bool:
    """Outer rubber-band hull of key corner disks + thumb circles."""
    disks: list[tuple[float, float, float]] = []
    corner_n = 0
    for kx, ky, kw, kh, kr in keys:
        if kw < 2.0 or kh < 2.0:
            continue
        rr = _clamp_rr(kw, kh, kr)
        disks.extend((c[0], c[1], rr) for c in _corner_centers(kx, ky, kw, kh, rr))
        corner_n += 4
    for tx, ty, tr in thumbs:
        if tr > 0.5:
            disks.append((tx, ty, tr))
    if corner_n < 4 or len(disks) < 5:
        return False
    hull = _wrap_disk_hull(disks)
    if hull is None or len(hull) < 3:
        return False
    used = {i for i, _p, j, _q in hull} | {j for _i, _p, j, _q in hull}
    if not any(idx < corner_n for idx in used):
        return False
    if not any(idx >= corner_n for idx in used) and len(thumbs) >= 2:
        # Both thumbs buried inside the key — still fill the key box.
        kx, ky, kw, kh, kr = keys[0]
        _roundrect_path(ctx, kx, ky, kw, kh, _clamp_rr(kw, kh, kr))
        ctx.fill()
        return True
    ctx.new_path()
    arrive = hull[-1][3]
    ctx.move_to(arrive[0], arrive[1])
    for i, p_leave, _j, p_arrive in hull:
        cx, cy, cr = disks[i]
        in_ang = math.atan2(arrive[1] - cy, arrive[0] - cx)
        leave_ang = math.atan2(p_leave[1] - cy, p_leave[0] - cx)
        ctx.arc(cx, cy, cr, in_ang, leave_ang)
        ctx.line_to(p_arrive[0], p_arrive[1])
        arrive = p_arrive
    ctx.close_path()
    ctx.fill()
    return True


def _png_image(surface: cairo.ImageSurface) -> tk.PhotoImage | None:
    buf = io.BytesIO()
    surface.write_to_png(buf)
    try:
        return tk.PhotoImage(data=buf.getvalue())
    except tk.TclError:
        return None


def render_aa_blob(
    x0: float,
    y0: float,
    width: float,
    height: float,
    thumb: tuple[float, float, float],
    key: tuple[float, float, float, float, float] | None,
    fill: str,
    press: float = 0.0,
    moving: bool = False,
    buried: bool = False,
    fill_to: str | None = None,
    grad_line: tuple[float, float, float, float] | None = None,
) -> tk.PhotoImage | None:
    fw = max(4, int(math.ceil(width)))
    fh = max(4, int(math.ceil(height)))
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, fw, fh)
    ctx = cairo.Context(surface)
    ctx.set_antialias(cairo.ANTIALIAS_GOOD)
    ctx.translate(-x0, -y0)

    tx, ty, tr = thumb
    tr *= 1.0 - 0.10 * max(0.0, min(1.0, press))
    c_from = _shade(fill, press)
    c_to = _shade(fill_to or lighten_hex(fill, 0.16), press)
    if key is not None:
        kx, ky, kw, kh, kr = key
        if grad_line is None:
            far_x, far_y = far_box_point(tx, ty, kx, ky, kw, kh)
            grad_line = (tx, ty, far_x, far_y)
        grad = cairo.LinearGradient(*grad_line)
        for stop, amt in ((0.0, 0.0), (0.28, 0.18), (0.55, 0.45), (0.78, 0.78), (1.0, 1.0)):
            rr, gg, bb = _rgb(mix_hex(c_from, c_to, amt))
            grad.add_color_stop_rgba(stop, rr, gg, bb, 1.0)
    else:
        grad = cairo.RadialGradient(tx, ty, tr * 0.08, tx, ty, tr)
        mid = _rgb(lighten_hex(c_from, 0.16))
        edge = _rgb(c_from)
        grad.add_color_stop_rgba(0.0, mid[0], mid[1], mid[2], 1.0)
        grad.add_color_stop_rgba(1.0, edge[0], edge[1], edge[2], 1.0)
    ctx.set_source(grad)

    if key is not None:
        kx, ky, kw, kh, kr = key
        rr = _clamp_rr(kw, kh, kr)
        _roundrect_path(ctx, kx, ky, kw, kh, rr)
        ctx.fill()
        _paint_thumb_join(ctx, tx, ty, tr, kx, ky, kw, kh, rr)
    else:
        ctx.new_path()
        ctx.arc(tx, ty, tr, 0.0, math.tau)
        ctx.fill()

    return _png_image(surface)


def render_shared_blob(
    x0: float,
    y0: float,
    width: float,
    height: float,
    thumb_a: tuple[float, float, float],
    color_a: str,
    thumb_b: tuple[float, float, float],
    color_b: str,
    key_a: tuple[float, float, float, float, float],
    key_b: tuple[float, float, float, float, float] | None = None,
    press_a: float = 0.0,
    press_b: float = 0.0,
    grad_line: tuple[float, float, float, float] | None = None,
) -> tk.PhotoImage | None:
    fw = max(4, int(math.ceil(width)))
    fh = max(4, int(math.ceil(height)))
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, fw, fh)
    ctx = cairo.Context(surface)
    ctx.set_antialias(cairo.ANTIALIAS_GOOD)
    ctx.translate(-x0, -y0)

    ax, ay, ar = thumb_a
    bx, by, br = thumb_b
    ar *= 1.0 - 0.10 * max(0.0, min(1.0, press_a))
    br *= 1.0 - 0.10 * max(0.0, min(1.0, press_b))
    rect_b = key_a if key_b is None else key_b
    ca = _shade(color_a, press_a)
    cb = _shade(color_b, press_b)
    if grad_line is None:
        grad_line = (ax, ay, bx, by)
    grad = cairo.LinearGradient(*grad_line)
    for stop, amt in (
        (0.00, 0.00), (0.10, 0.18), (0.28, 0.42),
        (0.50, 0.50), (0.72, 0.58), (0.90, 0.82), (1.00, 1.00),
    ):
        r, g, b = _rgb(mix_hex(ca, cb, amt, pivot="#cba6f7"))
        grad.add_color_stop_rgba(stop, r, g, b, 1.0)
    ctx.set_source(grad)
    ta, tb = (ax, ay, ar), (bx, by, br)
    keys = [key_a]
    if key_b is not None and not key_rects_close(key_a, rect_b):
        keys.append(rect_b)
    thumbs = [ta, tb]
    if not _fill_rubber_band(ctx, thumbs, keys):
        if len(keys) == 1:
            _paint_key_and_thumbs(ctx, keys[0], ta, tb)
        else:
            _paint_key_and_thumbs(ctx, keys[0], ta)
            _paint_key_and_thumbs(ctx, keys[1], tb)
    return _png_image(surface)
