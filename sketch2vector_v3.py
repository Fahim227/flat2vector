#!/usr/bin/env python3
"""
sketch2vector.py  (v2)  —  line-art image  ->  Illustrator-editable SVG

Turns a flat sketch / technical drawing (JPG or PNG) into real STROKED paths:

  * centre line of every drawn stroke (skeleton), sorted into weight layers
    Outlines / Seams / Fine_Lines by measured thickness
  * lines are joined straight through junctions and SNAPPED to the junction
    point, so seams meet outlines with no gaps or stubs
  * corners stay sharp: each stroke is split at its corners and every run
    between corners is fitted with least-squares cubic Beziers
    (few anchor points, close to the drawing)
  * dashed top-stitching is rebuilt as ONE dashed path per stitch row, with
    dash and gap lengths MEASURED from the image
  * small dense hardware (toggles, zips, buttons, logos) is kept as filled
    shapes on a "Details" layer instead of being scrambled into strokes
  * grey / coloured fills go on a "Fills" layer under the lines

Usage
    pip install opencv-python-headless scikit-image numpy
    python sketch2vector.py input.jpg                 # -> input_vector.svg
    python sketch2vector.py input.png -o out.svg --pdf
    python sketch2vector.py my_sketches/              # every image in a folder

Options
    --upscale N      Working resolution multiplier (default auto: 3x under 1600 px,
                     2x under 2600 px, else 1x). Higher separates dense lines.
    --threshold T    Ink threshold 0-255 (default: automatic, from the image).
    --accuracy A     Max distance (px, original image) a curve may drift from the
                     drawn line (default 0.6). Lower = closer, more anchor points.
    --corner D       Turn in degrees that counts as a sharp corner (default 30).
    --min-length L   Drop specks shorter than L px (default 2).
    --no-details     Trace hardware as strokes instead of filled shapes.
    --no-fills       Skip the grey-fill layer.
    --no-dashes      Don't rebuild dashed stitching.
    --keep-widths    Keep each line's measured width (default: one weight per layer).
    --report         Print an accuracy score (needs: pip install cairosvg).
    --pdf            Also write a PDF (needs: pip install cairosvg).
"""
import argparse
import math
import os
import re
import sys
from collections import defaultdict

import cv2
import numpy as np
from skimage.morphology import skeletonize

NB = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


# ==========================================================================
# 1. Image -> masks
# ==========================================================================
def load(path, upscale):
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        sys.exit(f"Could not read image: {path}")
    if upscale != 1:
        img = cv2.resize(img, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
    return img


def masks(gray, threshold, up):
    """Return (ink, core, paper, ink_level).
    ink  : everything clearly darker than paper (finds faint lines)
    core : the dark middle of each stroke (keeps close parallel lines apart,
           used for thickness and for measuring dashes)."""
    g = cv2.medianBlur(gray, 3)  # JPEG speckle, keeps edges sharp
    paper = float(np.percentile(g, 90))
    dark = float(np.percentile(g[g < paper - 40], 5)) if np.any(g < paper - 40) else 0.0
    mid = (paper + dark) / 2
    t = threshold if threshold is not None else paper - 0.35 * (paper - dark)
    ink = g < t
    core = g < mid
    # remove specks
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), 8)
    small = st[:, cv2.CC_STAT_AREA] < 4 * up
    small[0] = False
    ink[small[lab]] = False
    return ink, core, paper, dark


def fill_regions(img, ink, min_area):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    tone = ((gray > 150) & (gray < 242)) | ((hsv[..., 1] > 60) & (gray > 60))
    tone &= ~cv2.dilate(ink.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    tone = cv2.morphologyEx(tone.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(tone, 8)
    fills = []
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < min_area:
            continue
        m = cv2.dilate((lab == i).astype(np.uint8), np.ones((5, 5), np.uint8))
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cnts:
            continue
        c = cv2.approxPolyDP(max(cnts, key=cv2.contourArea), 1.5, True)[:, 0, :].astype(float)
        col = np.median(img[lab == i], axis=0)
        fills.append((c, "#%02X%02X%02X" % (int(col[2]), int(col[1]), int(col[0]))))
    return fills


# ==========================================================================
# 2. Skeleton -> graph -> polylines
# ==========================================================================
def trace_skeleton(skel):
    pts = set(zip(*np.nonzero(skel)))

    def nbrs(p):
        y, x = p
        return [(y + dy, x + dx) for dy, dx in NB if (y + dy, x + dx) in pts]

    deg = {p: len(nbrs(p)) for p in pts}
    junction = {p for p, d in deg.items() if d >= 3}

    node_of, nodes = {}, []
    for p in junction:
        if p in node_of:
            continue
        stack, members = [p], []
        node_of[p] = len(nodes)
        while stack:
            q = stack.pop()
            members.append(q)
            for r in nbrs(q):
                if r in junction and r not in node_of:
                    node_of[r] = len(nodes)
                    stack.append(r)
        m = np.mean(members, axis=0)
        nodes.append((float(m[1]), float(m[0])))  # (x, y)

    visited = set()
    paths = []

    def walk(start, nxt):
        line = [start, nxt]
        prev, cur = start, nxt
        while not (cur in junction or deg[cur] == 1):
            cand = [r for r in nbrs(cur) if r != prev and (min(cur, r), max(cur, r)) not in visited]
            if not cand:
                break
            # prefer 4-neighbours to avoid diagonal shortcuts doubling back
            cand.sort(key=lambda r: abs(r[0] - cur[0]) + abs(r[1] - cur[1]))
            r = cand[0]
            visited.add((min(cur, r), max(cur, r)))
            prev, cur = cur, r
            line.append(cur)
            if cur == start:
                break
        return line

    for s in [p for p in pts if deg[p] == 1] + list(junction):
        for n in nbrs(s):
            e = (min(s, n), max(s, n))
            if e in visited:
                continue
            visited.add(e)
            if s in junction and n in junction:
                continue
            line = walk(s, n)
            paths.append({"pts": line, "a": node_of.get(line[0]), "b": node_of.get(line[-1])})

    used = set(q for p in paths for q in p["pts"])
    rest = pts - used
    while rest:
        s = next(iter(rest))
        nb = [r for r in nbrs(s) if r in rest]
        if not nb:
            rest.discard(s)
            continue
        line = walk(s, nb[0])
        rest -= set(line)
        paths.append({"pts": line, "a": None, "b": None, "closed": line[0] == line[-1] or len(line) > 8})
    for p in paths:
        p["pts"] = [(float(x), float(y)) for y, x in p["pts"]]
    return paths, nodes


def poly_len(pts):
    a = np.asarray(pts, float)
    return float(np.sum(np.linalg.norm(np.diff(a, axis=0), axis=1))) if len(a) > 1 else 0.0


def end_dir(pts, at_start, k):
    a = np.asarray(pts if at_start else pts[::-1], float)
    k = min(k, len(a) - 1)
    if k < 1:
        return None
    v = a[k] - a[0]
    n = np.linalg.norm(v)
    return v / n if n else None


def prune_spurs(paths, max_len):
    """Remove tiny dead-end twigs the skeleton grows at corners and junctions."""
    out = []
    for p in paths:
        free_end = (p["a"] is None) != (p["b"] is None)
        if free_end and poly_len(p["pts"]) < max_len:
            continue
        out.append(p)
    return out


def drop_covered(items, shape, min_len):
    """Remove small fragments that lie inside the stroke of a longer line
    (skeleton leftovers at corners and junctions)."""
    cover = np.zeros(shape, np.uint8)
    for it in items:
        if it["L"] >= min_len:
            p = np.round(np.asarray(it["pts"])).astype(np.int32).reshape(-1, 1, 2)
            cv2.polylines(cover, [p], False, 255, thickness=max(1, int(round(it["w"]))))
    out = []
    H, W = shape
    for it in items:
        if it["L"] < min_len:
            a = np.round(np.asarray(it["pts"])).astype(int)
            inside = cover[np.clip(a[:, 1], 0, H - 1), np.clip(a[:, 0], 0, W - 1)] > 0
            if inside.mean() > 0.6:
                continue
        out.append(it)
    return out


def join_through_junctions(paths, k, max_angle=40):
    cos_lim = -math.cos(math.radians(max_angle))
    changed = True
    while changed:
        changed = False
        ends = defaultdict(list)
        for i, p in enumerate(paths):
            if p is None:
                continue
            if p["a"] is not None:
                ends[p["a"]].append((i, True))
            if p["b"] is not None:
                ends[p["b"]].append((i, False))
        for node, lst in ends.items():
            best = None
            for ia in range(len(lst)):
                for ib in range(ia + 1, len(lst)):
                    (i, si), (j, sj) = lst[ia], lst[ib]
                    if i == j or paths[i] is None or paths[j] is None:
                        continue
                    da = end_dir(paths[i]["pts"], si, k)
                    db = end_dir(paths[j]["pts"], sj, k)
                    if da is None or db is None:
                        continue
                    c = float(da @ db)
                    if c < cos_lim and (best is None or c < best[0]):
                        best = (c, i, si, j, sj)
            if best:
                _, i, si, j, sj = best
                A = paths[i]["pts"] if not si else paths[i]["pts"][::-1]
                B = paths[j]["pts"] if sj else paths[j]["pts"][::-1]
                a_node = paths[i]["b"] if si else paths[i]["a"]
                b_node = paths[j]["b"] if sj else paths[j]["a"]
                paths[i] = {"pts": A + B, "a": a_node, "b": b_node, "via": paths[i].get("via", 0) + 1}
                paths[j] = None
                changed = True
                break
    return [p for p in paths if p is not None]


def snap_to_nodes(paths, nodes):
    """Extend each end that stops at a junction to the junction's centre,
    so crossing / T-joining lines really meet."""
    for p in paths:
        if p["a"] is not None:
            p["pts"] = [nodes[p["a"]]] + p["pts"]
        if p["b"] is not None:
            p["pts"] = p["pts"] + [nodes[p["b"]]]
    return paths


# ==========================================================================
# 3. Curve fitting: corners + least-squares cubic Beziers (Schneider)
# ==========================================================================
def _bez(ctrl, t):
    p0, p1, p2, p3 = ctrl
    mt = 1 - t
    return (mt ** 3)[:, None] * p0 + (3 * mt * mt * t)[:, None] * p1 + (3 * mt * t * t)[:, None] * p2 + (t ** 3)[:, None] * p3


def _bez_d1(ctrl, t):
    p0, p1, p2, p3 = ctrl
    mt = 1 - t
    return (3 * mt * mt)[:, None] * (p1 - p0) + (6 * mt * t)[:, None] * (p2 - p1) + (3 * t * t)[:, None] * (p3 - p2)


def _bez_d2(ctrl, t):
    p0, p1, p2, p3 = ctrl
    return (6 * (1 - t))[:, None] * (p2 - 2 * p1 + p0) + (6 * t)[:, None] * (p3 - 2 * p2 + p1)


def _chord_u(p):
    d = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
    return d / d[-1] if d[-1] > 0 else np.linspace(0, 1, len(p))


def _gen_bezier(p, u, t1, t2):
    p0, p3 = p[0], p[-1]
    A1 = t1[None, :] * (3 * (1 - u) ** 2 * u)[:, None]
    A2 = t2[None, :] * (3 * (1 - u) * u ** 2)[:, None]
    C = np.array([[np.sum(A1 * A1), np.sum(A1 * A2)], [np.sum(A1 * A2), np.sum(A2 * A2)]])
    tmp = p - _bez((p0, p0, p3, p3), u)
    X = np.array([np.sum(A1 * tmp), np.sum(A2 * tmp)])
    det = C[0, 0] * C[1, 1] - C[0, 1] * C[1, 0]
    seg = np.linalg.norm(p3 - p0)
    if abs(det) > 1e-12:
        a1 = (X[0] * C[1, 1] - X[1] * C[0, 1]) / det
        a2 = (C[0, 0] * X[1] - C[1, 0] * X[0]) / det
    else:
        a1 = a2 = seg / 3
    eps = 1e-6 * seg
    if a1 < eps or a2 < eps:
        a1 = a2 = seg / 3
    return (p0, p0 + t1 * a1, p3 + t2 * a2, p3)


def _reparam(ctrl, p, u):
    d = _bez(ctrl, u) - p
    d1, d2 = _bez_d1(ctrl, u), _bez_d2(ctrl, u)
    num = np.sum(d * d1, axis=1)
    den = np.sum(d1 * d1, axis=1) + np.sum(d * d2, axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        nu = np.where(np.abs(den) > 1e-12, u - num / den, u)
    return np.clip(nu, 0, 1)


def _fit(p, t1, t2, err, depth=0):
    if len(p) == 2 or depth > 30:
        d = np.linalg.norm(p[-1] - p[0]) / 3
        return [(p[0], p[0] + t1 * d, p[-1] + t2 * d, p[-1])]
    u = _chord_u(p)
    ctrl = _gen_bezier(p, u, t1, t2)
    dist = np.linalg.norm(_bez(ctrl, u) - p, axis=1)
    if dist.max() <= err:
        return [ctrl]
    if dist.max() <= err * 4:
        for _ in range(12):
            u = _reparam(ctrl, p, u)
            ctrl = _gen_bezier(p, u, t1, t2)
            dist = np.linalg.norm(_bez(ctrl, u) - p, axis=1)
            if dist.max() <= err:
                return [ctrl]
    split = int(np.clip(np.argmax(dist), 1, len(p) - 2))
    tc = p[split - 1] - p[split + 1]
    n = np.linalg.norm(tc)
    tc = tc / n if n else t1
    return _fit(p[: split + 1], t1, tc, err, depth + 1) + _fit(p[split:], -tc, t2, err, depth + 1)


def _unit(v):
    n = np.linalg.norm(v)
    return v / n if n else v


def smooth(pts, win):
    a = np.asarray(pts, float)
    if win < 1 or len(a) < 2 * win + 3:
        return a
    k = np.ones(2 * win + 1) / (2 * win + 1)
    xs = np.convolve(np.pad(a[:, 0], win, mode="edge"), k, mode="valid")
    ys = np.convolve(np.pad(a[:, 1], win, mode="edge"), k, mode="valid")
    out = np.stack([xs, ys], 1)
    out[0], out[-1] = a[0], a[-1]
    return out


def find_corners(a, k, corner_deg):
    """Indices where the line turns sharply, measured over +-k points."""
    n = len(a)
    if n < 2 * k + 1:
        return []
    ang = np.zeros(n)
    for i in range(k, n - k):
        v1 = a[i] - a[i - k]
        v2 = a[i + k] - a[i]
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 and n2:
            ang[i] = math.degrees(math.acos(np.clip(v1 @ v2 / (n1 * n2), -1, 1)))
    out = []
    i = k
    while i < n - k:
        if ang[i] > corner_deg:
            j = i
            while j + 1 < n - k and ang[j + 1] > corner_deg:
                j += 1
            out.append(int(np.argmax(ang[i: j + 1]) + i))
            i = j + 1
        else:
            i += 1
    return out


def _line_fit(p):
    c = p.mean(0)
    _, _, vt = np.linalg.svd(p - c, full_matrices=False)
    return c, vt[0]


def sharpen_corner(raw, c, k, reach):
    """Rebuild a corner the skeleton rounded off: fit a straight line to each
    side and return where they meet (None if the sides are not straight
    enough or the meeting point is too far away)."""
    a0, a1 = max(0, c - 4 * k), c - k
    b0, b1 = c + k, min(len(raw), c + 4 * k + 1)
    if a1 - a0 < 3 or b1 - b0 < 3:
        return None
    pa, da = _line_fit(raw[a0:a1])
    pb, db = _line_fit(raw[b0:b1])
    # both sides must really be straight
    for p, (q, d) in ((raw[a0:a1], (pa, da)), (raw[b0:b1], (pb, db))):
        nrm = np.array([-d[1], d[0]])
        if np.abs((p - q) @ nrm).max() > 0.35 * k + 0.5:
            return None
    cross = da[0] * db[1] - da[1] * db[0]
    if abs(cross) < math.sin(math.radians(12)):
        return None
    t = ((pb - pa)[0] * db[1] - (pb - pa)[1] * db[0]) / cross
    x = pa + t * da
    if np.linalg.norm(x - raw[c]) > reach:
        return None
    return x


def fit_path(pts, err, k, corner_deg, closed=False, reach=None, sharpen=True):
    """Polyline (raw skeleton points) -> SVG path data with Beziers;
    sharp corners rebuilt and kept as corner anchors."""
    raw = np.asarray(pts, float)
    keep = np.concatenate([[True], np.linalg.norm(np.diff(raw, axis=0), axis=1) > 1e-6])
    raw = raw[keep]
    if len(raw) < 2:
        return ""
    reach = reach if reach is not None else 3 * k
    corners = find_corners(raw, k, corner_deg)
    # merge corners closer than 2k (one rounded corner can read as two)
    merged = []
    for c in corners:
        if merged and c - merged[-1] < 2 * k:
            continue
        merged.append(c)
    sharp = []
    for c in merged:
        x = sharpen_corner(raw, c, k, reach) if sharpen else None
        sharp.append((c, x))
    # build runs between corners; a sharpened corner replaces the rounded points
    runs = []
    starts = [0] + [c for c, _ in sharp]
    ends = [c for c, _ in sharp] + [len(raw) - 1]
    for i, (s0, e0) in enumerate(zip(starts, ends)):
        lo = s0 if i == 0 or sharp[i - 1][1] is None else s0 + k
        hi = e0 if i == len(sharp) or sharp[i][1] is None else e0 - k
        seg = raw[lo: hi + 1] if hi >= lo else raw[0:0]
        head = [sharp[i - 1][1]] if i > 0 and sharp[i - 1][1] is not None else []
        tail = [sharp[i][1]] if i < len(sharp) and sharp[i][1] is not None else []
        parts = [np.asarray(head, float).reshape(-1, 2), seg, np.asarray(tail, float).reshape(-1, 2)]
        run = np.concatenate([p for p in parts if len(p)])
        if len(run) >= 2:
            runs.append(run)
    f = lambda q: f"{q[0]:.2f},{q[1]:.2f}"
    d = []
    for run in runs:
        if not d:
            d.append(f"M{f(run[0])}")
        sm = smooth(run, max(1, k // 3))
        sm[0], sm[-1] = run[0], run[-1]
        if len(sm) <= 3 or poly_len(sm) < 2 * k:
            d.append(f"L{f(sm[-1])}")
            continue
        t1 = _unit(sm[min(k, len(sm) - 1)] - sm[0])
        t2 = _unit(sm[max(0, len(sm) - 1 - k)] - sm[-1])
        for c in _fit(sm, t1, t2, err):
            chord = c[3] - c[0]
            cl = np.linalg.norm(chord)
            if cl > 0:
                nrm = np.array([-chord[1], chord[0]]) / cl
                if abs((c[1] - c[0]) @ nrm) < err * 0.5 and abs((c[2] - c[0]) @ nrm) < err * 0.5:
                    d.append(f"L{f(c[3])}")
                    continue
            d.append(f"C{f(c[1])} {f(c[2])} {f(c[3])}")
    if closed and d:
        d.append("Z")
    return " ".join(d)


# ==========================================================================
# 4. Dashed stitching
# ==========================================================================
def chain_dashes(dashes, step_max):
    """Link short pieces that line up into stitch rows.
    Each piece links to its nearest neighbour ahead and behind, inside a
    narrow cone along its own direction (so parallel rows and rib hatching
    never mix). Links must be mutual. Returns (chains, leftovers)."""
    n = len(dashes)
    if n < 2:
        return [], dashes
    C = np.array([np.mean(np.asarray(d["pts"]), axis=0) for d in dashes])
    D = []
    for d in dashes:
        a = np.asarray(d["pts"], float)
        if len(a) >= 3:
            c = a - a.mean(0)
            _, _, vt = np.linalg.svd(c, full_matrices=False)
            D.append(vt[0] if np.ptp(a, axis=0).max() >= 2 else None)
        else:
            D.append(None)
    # orientation for tiny pieces: from nearest pieces
    for i in range(n):
        if D[i] is None:
            dd = np.linalg.norm(C - C[i], axis=1)
            dd[i] = np.inf
            j = int(np.argmin(dd))
            if dd[j] < step_max:
                D[i] = _unit(C[j] - C[i])
    cos_cone = math.cos(math.radians(22))
    link = {}
    for i in range(n):
        if D[i] is None:
            continue
        v = C - C[i]
        dist = np.linalg.norm(v, axis=1)
        dist[i] = np.inf
        ok = dist < step_max
        with np.errstate(invalid="ignore", divide="ignore"):
            cosv = (v @ D[i]) / dist
        for sign in (1, -1):
            cand = np.where(ok & (sign * cosv > cos_cone))[0]
            if len(cand):
                j = int(cand[np.argmin(dist[cand])])
                if D[j] is not None and abs(D[j] @ D[i]) < math.cos(math.radians(30)):
                    continue
                link[(i, sign)] = j
    adj = defaultdict(set)
    for (i, _), j in link.items():
        if i in [link.get((j, 1)), link.get((j, -1))]:  # mutual
            adj[i].add(j)
            adj[j].add(i)
    seen, chains = set(), []
    for s in range(n):
        if s in seen or len(adj[s]) == 0:
            continue
        if len(adj[s]) > 1:
            continue  # start chains at ends
        chain, prev, cur = [s], None, s
        seen.add(s)
        while True:
            nxt = [j for j in adj[cur] if j != prev and j not in seen]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            seen.add(cur)
            chain.append(cur)
        if len(chain) >= 2:
            chains.append(chain)
    # closed stitch loops (every node degree 2)
    for s in range(n):
        if s in seen or len(adj[s]) != 2:
            continue
        chain, prev, cur = [s], None, s
        seen.add(s)
        while True:
            nxt = [j for j in adj[cur] if j != prev and j not in seen]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            seen.add(cur)
            chain.append(cur)
        if len(chain) >= 2:
            chains.append(chain)
    used = {i for c in chains for i in c}
    out = []
    for c in chains:
        pts = []
        for idx, j in enumerate(c):
            seg = np.asarray(dashes[j]["pts"], float)
            fwd = (C[c[idx + 1]] - C[j]) if idx + 1 < len(c) else (C[j] - C[c[idx - 1]])
            if len(seg) > 1 and (seg[-1] - seg[0]) @ fwd < 0:
                seg = seg[::-1]
            pts.extend(seg.tolist())
        out.append({"pts": pts, "w": float(np.median([dashes[j]["w"] for j in c])), "n": len(c)})
    return out, [dashes[i] for i in range(n) if i not in used]


def _ends(p):
    a = np.asarray(p, float)
    k = min(len(a) - 1, 6)
    d0 = _unit(a[0] - a[k]) if k else np.zeros(2)
    d1 = _unit(a[-1] - a[-1 - k]) if k else np.zeros(2)
    return a[0], d0, a[-1], d1


def merge_rows(rows, singles, reach, up):
    """Join stitch rows whose ends face each other (a dash hidden at a
    crossing, a gap in the image) and attach lone dashes to row ends."""
    cos_ok = math.cos(math.radians(28))
    changed = True
    while changed:
        changed = False
        best = None
        for i in range(len(rows)):
            for j in range(len(rows)):
                if i == j:
                    continue
                for ei in (0, 1):
                    pi = _ends(rows[i]["pts"])
                    P, D = (pi[2], pi[3]) if ei else (pi[0], pi[1])
                    pj = _ends(rows[j]["pts"])
                    for ej in (0, 1):
                        Q, E = (pj[2], pj[3]) if ej else (pj[0], pj[1])
                        v = Q - P
                        dist = np.linalg.norm(v)
                        if dist < 0.5 or dist > reach:
                            continue
                        u = v / dist
                        # leaving i along D, arriving at j against E, in a line
                        if u @ D < cos_ok or -(u @ E) < cos_ok:
                            continue
                        # rows on parallel tracks are not one row: lateral offset small
                        lat = abs(v[0] * D[1] - v[1] * D[0])
                        if lat > 1.5 * up:
                            continue
                        if best is None or dist < best[0]:
                            best = (dist, i, ei, j, ej)
        if best:
            _, i, ei, j, ej = best
            A = rows[i]["pts"] if ei else rows[i]["pts"][::-1]
            B = rows[j]["pts"] if not ej else rows[j]["pts"][::-1]
            dd = [r["dash"] for r in (rows[i], rows[j]) if r.get("dash")]
            gg = [r["gap"] for r in (rows[i], rows[j]) if r.get("gap")]
            new = {"pts": list(A) + list(B), "w": (rows[i]["w"] + rows[j]["w"]) / 2,
                   "dash": float(np.mean(dd)) if dd else None, "gap": float(np.mean(gg)) if gg else None}
            rows = [r for k2, r in enumerate(rows) if k2 not in (i, j)] + [new]
            changed = True
    # rows that meet at a corner (patch / pocket outlines): join through the corner
    def ray_hit(P, D, Q, E):
        A = np.array([[D[0], -E[0]], [D[1], -E[1]]])
        if abs(np.linalg.det(A)) < 1e-6:
            return None
        t, s2 = np.linalg.solve(A, Q - P)
        return t, s2, P + D * t
    changed = True
    while changed:
        changed = False
        best = None
        for i in range(len(rows)):
            for j in range(i, len(rows)):
                ei_list = (0, 1)
                for ei in ei_list:
                    pi = _ends(rows[i]["pts"])
                    P, D = (pi[2], pi[3]) if ei else (pi[0], pi[1])
                    for ej in (0, 1):
                        if i == j and ei == ej:
                            continue
                        pj = _ends(rows[j]["pts"])
                        Q, E = (pj[2], pj[3]) if ej else (pj[0], pj[1])
                        if np.linalg.norm(Q - P) > 10 * up:
                            continue
                        ang = math.degrees(math.acos(np.clip(D @ -E, -1, 1)))
                        if not (35 <= ang <= 150):
                            continue
                        h = ray_hit(P, D, Q, E)
                        if h is None:
                            continue
                        t, s2, X = h
                        if -1.5 * up <= t <= 8 * up and -1.5 * up <= s2 <= 8 * up:
                            score = t + s2
                            if best is None or score < best[0]:
                                best = (score, i, ei, j, ej, X)
        if best:
            _, i, ei, j, ej, X = best
            if i == j:  # a row closing on itself: a stitch loop all around
                rows[i]["pts"] = list(rows[i]["pts"]) + [tuple(X)] + [rows[i]["pts"][0]]
                rows[i]["closed_loop"] = True
                continue
            A = rows[i]["pts"] if ei else rows[i]["pts"][::-1]
            B = rows[j]["pts"] if not ej else rows[j]["pts"][::-1]
            dd = [r["dash"] for r in (rows[i], rows[j]) if r.get("dash")]
            gg = [r["gap"] for r in (rows[i], rows[j]) if r.get("gap")]
            new = {"pts": list(A) + [tuple(X)] + list(B), "w": (rows[i]["w"] + rows[j]["w"]) / 2,
                   "dash": float(np.mean(dd)) if dd else None, "gap": float(np.mean(gg)) if gg else None}
            rows = [r for k2, r in enumerate(rows) if k2 not in (i, j)] + [new]
            changed = True
    # lone dashes next to a row end
    left = []
    for sgl in singles:
        c = np.mean(np.asarray(sgl["pts"], float), axis=0)
        attached = False
        for r in rows:
            e = _ends(r["pts"])
            for P, D, at_end in ((e[2], e[3], True), (e[0], e[1], False)):
                v = c - P
                dist = np.linalg.norm(v)
                if 0.5 < dist < 12 * up and (v / dist) @ D > 0.85 and abs(v[0] * D[1] - v[1] * D[0]) < 1.5 * up:
                    seg = list(sgl["pts"])
                    if at_end:
                        if np.linalg.norm(np.asarray(seg[0]) - P) > np.linalg.norm(np.asarray(seg[-1]) - P):
                            seg = seg[::-1]
                        r["pts"] = list(r["pts"]) + seg
                    else:
                        if np.linalg.norm(np.asarray(seg[-1]) - P) > np.linalg.norm(np.asarray(seg[0]) - P):
                            seg = seg[::-1]
                        r["pts"] = seg + list(r["pts"])
                    attached = True
                    break
            if attached:
                break
        if not attached:
            left.append(sgl)
    return rows, left


def _sample(pts, step):
    a = np.asarray(pts, float)
    out = []
    for p, q in zip(a[:-1], a[1:]):
        l = np.linalg.norm(q - p)
        k = max(1, int(l / step))
        out.extend(p + (q - p) * (np.arange(k) / k)[:, None])
    out.append(a[-1])
    return np.asarray(out)


def dash_runs(pts, core, step=0.5):
    """Walk along a line on the ink-core mask.
    Returns (on_runs, off_runs) in px; off runs exclude the two ends."""
    s = _sample(pts, step)
    H, W = core.shape
    xi = np.clip(np.round(s[:, 0]).astype(int), 0, W - 1)
    yi = np.clip(np.round(s[:, 1]).astype(int), 0, H - 1)
    hit = core[yi, xi]
    runs, cur, val = [], 0, hit[0]
    for h in hit:
        if h == val:
            cur += 1
        else:
            runs.append((bool(val), cur * step))
            val, cur = h, 1
    runs.append((bool(val), cur * step))
    on = [r for v, r in runs if v]
    off = [r for v, r in runs[1:-1] if not v]
    return on, off


def looks_dashed(pts, core, up):
    """True when a 'solid' line is really dashes that touched in the image:
    regular ink/gap rhythm along its length."""
    on, off = dash_runs(pts, core)
    off = [o for o in off if o >= 0.5 * up]
    if len(off) < 2 or len(on) < 3:
        return None
    total = sum(on) + sum(off)
    frac = sum(off) / total if total else 0
    if not (0.12 < frac < 0.7):
        return None
    on_m, off_m = float(np.median(on)), float(np.median(off))
    if on_m > 8 * up:  # long solid stretches: not a stitch
        return None
    return on_m, off_m


def measure_dashes(pts, core):
    on, off = dash_runs(pts, core)
    if not on or not off:
        return None
    return float(np.median(on)), float(np.median(off))



# --------------------------------------------------------------------------
# Exact stitch placement
# --------------------------------------------------------------------------
def sample_path(d, step=0.5):
    """Dense points along an SVG path made of M / L / C / Z commands."""
    toks = re.findall(r"[MLCZ]|-?\d+\.?\d*", d)
    pts, i, cur, start = [], 0, None, None
    def num():
        nonlocal i
        v = float(toks[i]); i += 1
        return v
    while i < len(toks):
        t = toks[i]; i += 1
        if t == "M":
            cur = np.array([num(), num()]); start = cur.copy()
            if pts:
                pts.append(None)
            pts.append(cur.copy())
        elif t == "L":
            q = np.array([num(), num()])
            n = max(1, int(np.linalg.norm(q - cur) / step))
            for k in range(1, n + 1):
                pts.append(cur + (q - cur) * k / n)
            cur = q
        elif t == "C":
            c1 = np.array([num(), num()]); c2 = np.array([num(), num()]); q = np.array([num(), num()])
            ln = np.linalg.norm(c1 - cur) + np.linalg.norm(c2 - c1) + np.linalg.norm(q - c2)
            n = max(2, int(ln / step))
            tt = np.linspace(0, 1, n + 1)[1:]
            for p_ in _bez((cur, c1, c2, q), tt):
                pts.append(p_)
            cur = q
        elif t == "Z" and start is not None:
            n = max(1, int(np.linalg.norm(start - cur) / step))
            for k in range(1, n + 1):
                pts.append(cur + (start - cur) * k / n)
            cur = start
    return np.asarray([p for p in pts if p is not None])


def arclen(poly):
    return np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(poly, axis=0), axis=1))])


def cut_poly(poly, s, a, b):
    """Part of a polyline between arc positions a and b (exact end points)."""
    a, b = max(a, 0), min(b, s[-1])
    ia, ib = np.searchsorted(s, a), np.searchsorted(s, b)
    def at(v):
        j = int(np.clip(np.searchsorted(s, v), 1, len(s) - 1))
        f = (v - s[j - 1]) / max(s[j] - s[j - 1], 1e-9)
        return poly[j - 1] + (poly[j] - poly[j - 1]) * f
    mid = poly[ia:ib]
    return np.vstack([at(a), mid, at(b)])


def ink_runs(poly, s, inkm):
    """Arc-position runs where the line is on ink: [(start, end), ...]."""
    H, W = inkm.shape
    xi = np.clip(np.round(poly[:, 0]).astype(int), 0, W - 1)
    yi = np.clip(np.round(poly[:, 1]).astype(int), 0, H - 1)
    hit = inkm[yi, xi]
    runs, j = [], 0
    while j < len(hit):
        if hit[j]:
            k = j
            while k + 1 < len(hit) and hit[k + 1]:
                k += 1
            runs.append((s[j], s[k]))
            j = k + 1
        else:
            j += 1
    return runs


def place_stitch_row(poly, inkm, up, min_dash):
    """Cut a row into stretches with an even dash rhythm, each one starting on
    its first real dash and ending on its last. Returns [(polyline, dash, gap)]."""
    s = arclen(poly)
    r = [(a, b) for a, b in ink_runs(poly, s, inkm) if b - a >= min_dash]
    if len(r) < 2:
        return []
    lens = np.array([b - a for a, b in r])
    dl = float(np.median(lens))
    r = [x for x, l in zip(r, lens) if l <= 2.2 * dl + up]
    if len(r) < 2:
        return []
    c = np.array([(a + b) / 2 for a, b in r])
    ln = np.array([b - a for a, b in r])
    dif = np.diff(c)
    p0 = float(np.median(dif[dif < 2.5 * np.median(dif)]))
    if p0 <= dl * 0.9:
        return []
    tol = max(0.5 * up, 0.14 * p0)

    def fit(i, j):
        cc = c[i:j]
        k = np.round((cc - cc[0]) / p0)
        if len(np.unique(k)) < len(k):
            return None
        if len(cc) == 1:
            return cc[0], p0, k, 0.0
        A = np.vstack([np.ones_like(k), k]).T
        (a0, p), *_ = np.linalg.lstsq(A, cc, rcond=None)
        return a0, p, k, float(np.abs(cc - (a0 + p * k)).max())

    out, i = [], 0
    while i < len(c):
        j = i + 1
        best = fit(i, j)
        while j < len(c):
            f = fit(i, j + 1)
            if f is None or f[3] > tol:
                break
            best, j = f, j + 1
        a0, p, k, _ = best
        dash = float(np.median(ln[i:j]))
        # the stretch starts at the real start of its first dash and stops at
        # the real end of its last one; the pitch is set so both line up
        first, last = r[i][0], r[j - 1][1]
        if j - i >= 2:
            p = (last - first - dash) / max(k.max() - k.min(), 1)
        if j - i >= 2 and p - dash > max(0.3 * up, 0.5 * (p0 - dl)):
            out.append((cut_poly(poly, s, first, last), dash, p - dash))
        else:  # a lone dash between two stretches
            out.append((cut_poly(poly, s, first, last), None, None))
        i = j
    return out


def extend_stretch(cut, dash, gap, inkm, occ, up, max_steps=8, faint=None):
    """Grow a stitch stretch dash by dash past its ends while the image keeps
    showing the same rhythm straight ahead (end dashes the centre line missed).
    Returns (stretch, extra_stretches)."""
    H, W = inkm.shape
    fm = inkm if faint is None else (inkm | faint)
    def frac(a, b, m):
        n = max(2, int(np.linalg.norm(b - a) / 0.5))
        p = a + (b - a) * np.linspace(0.15, 0.85, n)[:, None]
        xi = np.clip(np.round(p[:, 0]).astype(int), 0, W - 1)
        yi = np.clip(np.round(p[:, 1]).astype(int), 0, H - 1)
        return m[yi, xi].mean()
    pitch = dash + gap
    for side in (0, 1):
        pts = cut if side == 1 else cut[::-1]
        s = arclen(pts)
        if s[-1] < 1.5 * pitch:
            continue
        j = np.searchsorted(s, s[-1] - 1.5 * pitch)
        d = _unit(pts[-1] - pts[j])
        add, end = [], pts[-1].copy()
        for _ in range(max_steps):
            a = end + d * gap
            b = a + d * dash
            if frac(a, b, fm) < 0.75 or frac(end, a, fm) > 0.5 or frac(a, b, occ > 0) > 0.3:
                break
            add.append(b); end = b
        if add:
            pts = np.vstack([pts, np.asarray(add)])
        cut = pts if side == 1 else pts[::-1]
    return cut, []


# ==========================================================================
# 5. Hardware: toggles, buttons, buckles -> precise filled outlines;
#    zippers -> rebuilt as a clean vector zipper
# ==========================================================================
def hardware_seeds(gray1, thr):
    """Small enclosed white holes (screw holes, rings, gaps between zip teeth):
    a reliable sign of hardware. Returns list of (x, y) in original px."""
    ink = (gray1 < thr).astype(np.uint8)
    n, lab, st, cen = cv2.connectedComponentsWithStats(1 - ink, 4)
    H, W = gray1.shape
    out = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:
            continue
        if a <= 60 and max(w, h) <= 12 and max(w, h) / max(1, min(w, h)) < 3.5:
            out.append(cen[i])
    return np.asarray(out).reshape(-1, 2)


def hardware_clusters(seeds, shape1):
    """Group seeds; drop line-like groups made by rib hatching."""
    if not len(seeds):
        return []
    m = np.zeros(shape1, np.uint8)
    for x, y in seeds:
        cv2.circle(m, (int(round(x)), int(round(y))), 10, 255, -1)
    n, lab = cv2.connectedComponents(m, 8)
    groups = defaultdict(list)
    for x, y in seeds:
        groups[lab[int(round(y)), int(round(x))]].append((x, y))
    out = []
    for k, pts in groups.items():
        p = np.asarray(pts)
        if len(p) < 3:
            continue
        ev = np.sort(np.linalg.eigvalsh(np.cov(p.T) + 1e-6 * np.eye(2)))
        aniso = ev[1] / ev[0]
        if aniso > 25 and len(p) < 25:  # a row of rib gaps, not hardware
            continue
        out.append(p)
    return out


def _local_period(profile, lo, hi):
    pr = profile - profile.mean()
    if np.allclose(pr, 0):
        return None, 0.0
    ac = np.correlate(pr, pr, mode="full")[len(pr) - 1:]
    ac = ac / ac[0]
    hi = min(hi, len(ac) - 1)
    if hi <= lo:
        return None, 0.0
    lag = int(np.argmax(ac[lo:hi + 1]) + lo)
    return lag, float(ac[lag])


def detect_zipper(gray1, comp_mask1):
    """A zipper = long narrow band whose ink repeats every 2-8 px along it."""
    ys, xs = np.nonzero(comp_mask1)
    if len(xs) < 40:
        return None
    (cx, cy), (w, h), ang = cv2.minAreaRect(np.column_stack([xs, ys]).astype(np.float32))
    if w < h:
        w, h, ang = h, w, ang + 90
    if w < 35 or w / max(h, 1) < 3.5:
        return None
    u = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
    v = np.array([-u[1], u[0]])
    c = np.array([cx, cy])
    # darkness map in the band's own frame (1/4 px along, 1/2 px across)
    ts = np.arange(-w / 2, w / 2, 0.25)
    ss = np.arange(-h / 2, h / 2 + 0.01, 0.5)
    P = c[None, None, :] + ts[:, None, None] * u + ss[None, :, None] * v
    dark = 255.0 - cv2.remap(gray1.astype(np.float32), P[..., 0].astype(np.float32),
                             P[..., 1].astype(np.float32), cv2.INTER_LINEAR)
    across = dark.mean(axis=0)
    core = across > 0.5 * across.max()
    if core.sum() < 2:
        return None
    band = ss[core]
    s0, s1 = band.min(), band.max()
    prof = dark[:, core].mean(axis=1)
    lag, strength = _local_period(prof, int(2 / 0.25), int(8 / 0.25))
    if lag is None or strength < 0.25:
        return None
    pitch = lag * 0.25

    # where do teeth run? local periodic strength in windows
    win = int(6 * pitch / 0.25)
    st = []
    for i in range(0, len(prof), max(1, win // 3)):
        seg = prof[i:i + win]
        _, sgt = _local_period(seg, max(2, lag - 2), lag + 2) if len(seg) > lag + 3 else (None, 0)
        st.append((ts[i], sgt))
    st = np.asarray(st)
    good = st[:, 1] > 0.35 * strength
    if good.sum() < 2:
        return None
    t_start, t_end = st[good, 0].min(), st[good, 0].max() + 6 * pitch
    t_end = min(t_end, w / 2)
    # slider end: the end whose tone differs most from the teeth (a light pull
    # tab, a solid slider body); the other end only has a small stop
    allp = dark[:, core].mean(axis=1)
    n_end = max(4, int(0.18 * len(allp)))
    mid_tone = np.median(allp[n_end:-n_end]) if len(allp) > 3 * n_end else np.median(allp)
    dev_lo = np.abs(allp[:n_end] - mid_tone).mean() + 0.5 * allp[:n_end].std()
    dev_hi = np.abs(allp[-n_end:] - mid_tone).mean() + 0.5 * allp[-n_end:].std()
    slider_at = -1 if dev_lo >= dev_hi else 1
    t_start, t_end = -w / 2, w / 2
    return {"c": c, "u": u, "v": v, "half_len": w / 2, "half_w": h / 2,
            "teeth": (t_start, t_end), "band": (s0, s1), "pitch": pitch, "slider": slider_at}


def zipper_from_cluster(gray1, pts, ink_thr):
    """Seeds in a long straight row -> the strip they sit in -> zipper test."""
    p = np.asarray(pts, np.float32)
    if len(p) < 10:
        return None, None
    (cx, cy), (w, h), ang = cv2.minAreaRect(p)
    if w < h:
        w, h, ang = h, w, ang + 90
    if w < 30 or w / max(h, 1) < 4:
        return None, None
    u = np.array([math.cos(math.radians(ang)), math.sin(math.radians(ang))])
    v = np.array([-u[1], u[0]])
    c = np.array([cx, cy])
    hw_ = max(h / 2 + 2.5, 4.0)
    H, W = gray1.shape
    # grow along the axis while the strip still holds dark ink (slider, top stop)
    dark = gray1 < ink_thr
    def has_ink(t):
        cnt = 0
        for sv in np.linspace(-hw_ + 1, hw_ - 1, 7):
            q = c + u * t + v * sv
            xi, yi = int(round(q[0])), int(round(q[1]))
            if 0 <= xi < W and 0 <= yi < H and dark[yi, xi]:
                cnt += 1
        return 2 <= cnt <= 5  # 6-7 of 7 dark = a seam crossing the strip: stop
    lo, hi = -w / 2, w / 2
    while lo > -w and has_ink(lo - 1):
        lo -= 1
    while hi < w and has_ink(hi + 1):
        hi += 1
    c2 = c + u * (lo + hi) / 2
    L = hi - lo
    box = cv2.boxPoints(((float(c2[0]), float(c2[1])), (float(L), float(2 * hw_)), float(ang))).astype(np.int32)
    strip = np.zeros(gray1.shape, np.uint8)
    cv2.fillPoly(strip, [box], 1)
    z = detect_zipper(gray1, (strip > 0) & dark)
    if not z:
        return None, None
    # clear only the teeth band (keep the tape lines and stitching beside it)
    s0, s1 = z["band"]
    m_ = (s0 + s1) / 2
    cb = z["c"] + z["v"] * m_
    ang_b = math.degrees(math.atan2(z["u"][1], z["u"][0]))
    box2 = cv2.boxPoints(((float(cb[0]), float(cb[1])), (float(2 * z["half_len"] + 2), float(0.7 * (s1 - s0))), ang_b)).astype(np.int32)
    band = np.zeros(gray1.shape, np.uint8)
    cv2.fillPoly(band, [box2], 1)
    return z, band > 0


def draw_zipper(z):
    """Clean zipper paths (original px): teeth, centre line, slider, pull tab."""
    c, u, v = z["c"], z["u"], z["v"]
    s0, s1 = z["band"]
    mid = (s0 + s1) / 2
    wt = max(s1 - s0, 2.0)
    pitch = max(z["pitch"], 1.5)
    t0, t1 = z["teeth"]
    hl = z["half_len"]
    P = lambda t, s: c + u * t + v * s
    f = lambda q: f"{q[0]:.2f},{q[1]:.2f}"
    # slider occupies the slider end: body over the first teeth, pull tab
    # lying back along the closed zipper, all inside the zipper's length
    L = 2 * hl
    slider_len = float(np.clip(0.24 * L, 2.6 * wt, 4.5 * wt))
    slider_len = min(slider_len, 0.45 * L)
    if z["slider"] < 0:
        end, sdir = -hl, 1        # sdir: from zipper end towards the teeth
    else:
        end, sdir = hl, -1
    pull_len = 0.55 * slider_len
    body_len = slider_len - pull_len
    p_end = end + sdir * 0.05 * wt               # tip of the pull, just inside the end
    p_base = p_end + sdir * pull_len
    body_narrow = p_base
    body_wide = body_narrow + sdir * body_len
    # teeth from under the slider body to the far end
    far = -end
    tt0, tt1 = sorted([body_wide - sdir * 0.5 * body_len, far - sdir * 0.6 * pitch])
    teeth, side, t = [], 0, tt0
    tw, tl = 0.55 * pitch, 0.42 * wt
    while t <= tt1:
        so = mid + (-1 if side % 2 == 0 else 1) * 0.21 * wt
        corners = [P(t - tw / 2, so - tl / 2), P(t + tw / 2, so - tl / 2), P(t + tw / 2, so + tl / 2), P(t - tw / 2, so + tl / 2)]
        teeth.append("M" + " L".join(f(q) for q in corners) + " Z")
        t += pitch / 2
        side += 1
    centre = f"M{f(P(tt0, mid))} L{f(P(tt1, mid))}"
    edges = f"M{f(P(tt0, mid - 0.5 * wt))} L{f(P(tt1, mid - 0.5 * wt))} M{f(P(tt0, mid + 0.5 * wt))} L{f(P(tt1, mid + 0.5 * wt))}"
    # slider body: wide over the teeth, narrowing to the pull
    bw, nw = 0.62 * wt, 0.36 * wt
    r = 0.15 * wt
    body = [P(body_wide, mid - bw + r), P(body_wide, mid + bw - r), P(body_narrow, mid + nw), P(body_narrow, mid - nw)]
    slider = "M" + " L".join(f(q) for q in body) + " Z"
    # pull tab: rounded rectangle, slot inside
    pw = 0.3 * wt
    q0, q1 = body_narrow, p_end
    rr = min(pw, 0.4 * abs(q1 - q0))
    pull = (f"M{f(P(q0, mid - pw))} L{f(P(q1 + sdir * rr, mid - pw))} "
            f"Q{f(P(q1, mid - pw))} {f(P(q1, mid))} Q{f(P(q1, mid + pw))} {f(P(q1 + sdir * rr, mid + pw))} "
            f"L{f(P(q0, mid + pw))} Z")
    slot = f"M{f(P(q0 - sdir * 0.3 * pull_len, mid))} L{f(P(q1 + sdir * 0.25 * pull_len, mid))}"
    stop = P(far - sdir * 0.3 * pitch, mid)
    return {"teeth": " ".join(teeth), "centre": centre, "edges": edges,
            "slider": slider, "pull": pull, "slot": slot, "wt": wt}


def trace_hardware(gray1, mask1, accuracy, corner):
    """Precise filled outlines of hardware drawn in the image: traced at 8x
    with smooth curves, holes kept (even-odd)."""
    shapes = []
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask1.astype(np.uint8), 8)
    paper = float(np.percentile(gray1, 90))
    dark = float(np.percentile(gray1[gray1 < paper - 40], 5)) if np.any(gray1 < paper - 40) else 0
    mid = (paper + dark) / 2
    K = 8
    for i in range(1, n):
        x, y, w, h, _ = st[i]
        m = 3
        x0, y0 = max(0, x - m), max(0, y - m)
        x1, y1 = min(gray1.shape[1], x + w + m), min(gray1.shape[0], y + h + m)
        crop = gray1[y0:y1, x0:x1]
        reg = (lab[y0:y1, x0:x1] == i).astype(np.uint8)
        big = cv2.resize(crop, None, fx=K, fy=K, interpolation=cv2.INTER_LANCZOS4)
        regb = cv2.resize(reg, None, fx=K, fy=K, interpolation=cv2.INTER_NEAREST)
        regb = cv2.dilate(regb, np.ones((K, K), np.uint8))
        # adaptive: dark compared with its own neighbourhood, so lines 1 px apart
        # stay apart (a single global cut merges them into blobs)
        bs = 5 * K + 1
        at = cv2.adaptiveThreshold(big, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, bs, 18)
        inkb = ((at == 0) & (big < 0.8 * paper) & (regb > 0)).astype(np.uint8)
        inkb = cv2.morphologyEx(inkb, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        cnts, hier = cv2.findContours(inkb, cv2.RETR_TREE, cv2.CHAIN_APPROX_NONE)
        if hier is None:
            continue
        ds = []
        for cc in cnts:
            if abs(cv2.contourArea(cc)) < K * K * 0.6:
                continue
            pts = cc[:, 0, :].astype(float)
            pts = np.vstack([pts, pts[:1]])
            d = fit_path(pts, accuracy * K, max(3, K // 2), corner, closed=True, sharpen=False)
            d = _scale_path(d, 1.0 / K)
            d = re.sub(r"-?\d+\.?\d*,-?\d+\.?\d*", lambda mm: "{:.2f},{:.2f}".format(
                float(mm.group().split(",")[0]) + x0, float(mm.group().split(",")[1]) + y0), d)
            ds.append(d)
        if ds:
            shapes.append(" ".join(ds))
    return shapes


# ==========================================================================
# 6. Main
# ==========================================================================
def split_by_mask(items, mask, min_len):
    """Cut each line where it enters a hardware area; keep the outside pieces."""
    H, W = mask.shape
    out = []
    for it in items:
        a = np.asarray(it["pts"], float)
        xi = np.clip(np.round(a[:, 0]).astype(int), 0, W - 1)
        yi = np.clip(np.round(a[:, 1]).astype(int), 0, H - 1)
        ins = mask[yi, xi]
        if not ins.any():
            out.append(it)
            continue
        run = []
        for p, flag in zip(a, ins):
            if flag:
                if len(run) > 1 and poly_len(run) >= min_len:
                    out.append({**it, "pts": [tuple(q) for q in run], "L": poly_len(run), "closed": False})
                run = []
            else:
                run.append(p)
        if len(run) > 1 and poly_len(run) >= min_len:
            out.append({**it, "pts": [tuple(q) for q in run], "L": poly_len(run), "closed": False})
    return out


def classify_weights(widths, lengths):
    w = np.asarray(widths, float)
    L = np.asarray(lengths, float)
    if len(w) < 3:
        return (np.inf, np.inf)
    lw = np.log(w)
    centers = np.log(np.percentile(w, [10, 50, 95]))
    for _ in range(50):
        lab = np.argmin(np.abs(lw[:, None] - centers[None]), axis=1)
        for k in range(3):
            m = lab == k
            if m.any():
                centers[k] = np.average(lw[m], weights=L[m])
    c = np.sort(np.exp(centers))
    if c[2] / c[0] < 1.35:
        return (np.inf, np.inf)
    return ((c[0] + c[1]) / 2, (c[1] + c[2]) / 2)


def wmedian(v, w):
    v, w = np.asarray(v, float), np.asarray(w, float)
    o = np.argsort(v)
    c = np.cumsum(w[o])
    return float(v[o][np.searchsorted(c, c[-1] / 2)])


def convert(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input")
    ap.add_argument("-o", "--output")
    ap.add_argument("--upscale", type=float, default=0)
    ap.add_argument("--threshold", type=int, default=None)
    ap.add_argument("--accuracy", type=float, default=0.6)
    ap.add_argument("--corner", type=float, default=30)
    ap.add_argument("--min-length", type=float, default=2)
    ap.add_argument("--no-details", action="store_true")
    ap.add_argument("--no-fills", action="store_true")
    ap.add_argument("--no-dashes", action="store_true")
    ap.add_argument("--keep-widths", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--pdf", action="store_true")
    args = ap.parse_args(argv)

    out = args.output or os.path.splitext(args.input)[0] + "_vector.svg"
    raw = cv2.imread(args.input, cv2.IMREAD_COLOR)
    if raw is None:
        sys.exit(f"Could not read image: {args.input}")
    H0, W0 = raw.shape[:2]
    big = max(H0, W0)
    up = args.upscale or (3 if big < 1600 else 2 if big < 2600 else 1)
    img = load(args.input, up)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    s = 1.0 / up

    print(f"[1/6] Ink        ({W0}x{H0}, working at x{up:g})")
    ink, core, paper, dark = masks(gray, args.threshold, up)
    dist = cv2.distanceTransform(core.astype(np.uint8), cv2.DIST_L2, 5)

    print("[2/6] Centre lines")
    skel = skeletonize(ink)
    paths, nodes = trace_skeleton(skel)
    paths = prune_spurs(paths, max_len=3 * up)
    paths = join_through_junctions(paths, k=int(6 * up))
    paths = snap_to_nodes(paths, nodes)

    items = []
    for p in paths:
        pts = p["pts"]
        L = poly_len(pts)
        ws = [dist[int(y), int(x)] * 2 - 1 for x, y in pts]
        ws = [v for v in ws if v > 0] or [1.0]
        items.append({"pts": pts, "w": max(float(np.median(ws)), 1.0), "L": L,
                      "closed": p.get("closed", False)})

    items = drop_covered(items, ink.shape, min_len=12 * up)

    print("[3/6] Weights, stitching, details")
    big_items = [it for it in items if it["L"] > 15 * up]
    t1, t2 = classify_weights([it["w"] for it in big_items], [it["L"] for it in big_items])

    thin = lambda it: it["w"] < t2 or t2 == np.inf
    short = [it for it in items if it["L"] < 12 * up and thin(it)]
    lines = [it for it in items if it not in short]
    stitch = []
    if args.no_dashes:
        lines += short
        short = []
    else:
        # (a) "solid" thin lines that are really touching dashes -> stitch rows
        rows = []
        keep = []
        for it in lines:
            m = looks_dashed(it["pts"], core, up) if thin(it) and it["w"] < 3 * up else None
            if m:
                rows.append({"pts": list(it["pts"]), "w": it["w"], "dash": m[0], "gap": m[1]})
            else:
                keep.append(it)
        lines = keep
        # (b) separate dashes -> rows
        chains, short = chain_dashes(short, step_max=9 * up)
        for c in chains:
            m = measure_dashes(c["pts"], core)
            c["dash"], c["gap"] = (m if m else (None, None))
            rows.append(c)
        # (c) join rows end to end across missing dashes and crossings,
        #     and pull leftover single dashes into the nearest row
        rows, short = merge_rows(rows, short, reach=30 * up, up=up)
        pat_d = [r["dash"] for r in rows if r.get("dash")]
        pat_g = [r["gap"] for r in rows if r.get("gap")]
        d0 = float(np.median(pat_d)) if pat_d else 3.0 * up
        g0 = float(np.median(pat_g)) if pat_g else 2.0 * up
        for r in rows:
            r["dash"] = r.get("dash") or d0
            r["gap"] = r.get("gap") or g0
            stitch.append(r)

    details, zippers = [], []
    if not args.no_details:
        gray1 = cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY)
        g1m = cv2.medianBlur(gray1, 3)
        thr1 = float(np.percentile(g1m, 90))
        thr1 = thr1 - 0.45 * (thr1 - float(np.percentile(g1m[g1m < thr1 - 40], 5) if np.any(g1m < thr1 - 40) else 0))
        clusters = hardware_clusters(hardware_seeds(gray1, thr1), gray1.shape)
        zip_mask1 = np.zeros(gray1.shape, bool)
        zip_info = []
        other = []
        for p in clusters:
            z, strip = zipper_from_cluster(gray1, p, thr1)
            if z:
                zippers.append(draw_zipper(z))
                zip_info.append(z)
                zip_mask1 |= strip
            else:
                other.append(p)
        clusters = other
        def frac_in(pts, m):
            a2 = np.round(np.asarray(pts)).astype(int)
            return m[np.clip(a2[:, 1], 0, m.shape[0] - 1), np.clip(a2[:, 0], 0, m.shape[1] - 1)].mean()
        zip_up = cv2.resize(zip_mask1.astype(np.uint8), (ink.shape[1], ink.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        hw = zip_up.copy()
        trace_mask = np.zeros(gray1.shape, bool)
        if clusters:
            seedmask = np.zeros(gray1.shape, np.uint8)
            for p in clusters:
                for x, y in p:
                    cv2.circle(seedmask, (int(round(x)), int(round(y))), 7, 255, -1)
            seed_up = cv2.resize(seedmask, (ink.shape[1], ink.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
            # lines that wander into the hardware are cut at its edge first
            zone = cv2.dilate(seed_up.astype(np.uint8), cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (int(6 * up) | 1, int(6 * up) | 1))) > 0
            lines = split_by_mask(lines, zone, 8 * up)
            cover = np.zeros(ink.shape, np.uint8)
            for it in lines:
                if it["L"] >= 30 * up and frac_in(it["pts"], seed_up) < 0.25:
                    p = np.round(np.asarray(it["pts"])).astype(np.int32).reshape(-1, 1, 2)
                    cv2.polylines(cover, [p], False, 255, thickness=int(round(it["w"] + 2 * up)))
            for c in stitch:
                if frac_in(c["pts"], seed_up) < 0.25:
                    p = np.round(np.asarray(c["pts"])).astype(np.int32).reshape(-1, 1, 2)
                    cv2.polylines(cover, [p], False, 255, thickness=int(round(c["w"] + 2 * up)))
            hw_ink = (ink & (cover == 0) & ~zip_up).astype(np.uint8)
            n2, lab2 = cv2.connectedComponents(hw_ink, 8)
            hit = np.unique(lab2[seed_up & (hw_ink > 0)])
            hwc = np.isin(lab2, hit[hit > 0])
            hwc = cv2.dilate(hwc.astype(np.uint8), np.ones((int(2 * up) | 1,) * 2, np.uint8)) > 0
            hw |= hwc
            trace_mask = cv2.resize(hwc.astype(np.uint8), (W0, H0), interpolation=cv2.INTER_AREA) > 0
        details = trace_hardware(gray1, trace_mask, accuracy=0.35, corner=args.corner) if trace_mask.any() else []
        inside = lambda it: frac_in(it["pts"], hw) > 0.6
        def in_teeth(it):
            """Mostly within the middle of a zipper's teeth band (old traced junk)."""
            a2 = np.asarray(it["pts"], float) / up
            for z in zip_info:
                s0, s1 = z["band"]
                sv = (a2 - z["c"]) @ z["v"]
                tv = (a2 - z["c"]) @ z["u"]
                m_ = (s0 + s1) / 2
                ok = (np.abs(sv - m_) < 0.42 * (s1 - s0)) & (np.abs(tv) <= z["half_len"] + 1)
                if ok.mean() > 0.6:
                    return True
            return False
        def near_teeth_bit(it):
            """Short fragments hugging a zipper's teeth (leftovers of the old trace)."""
            a2 = np.asarray(it["pts"], float) / up
            if poly_len(a2) > 6:
                return False
            cm = a2.mean(0)
            for z in zip_info:
                s0, s1 = z["band"]
                sv = (cm - z["c"]) @ z["v"]
                tv = (cm - z["c"]) @ z["u"]
                if abs(sv - (s0 + s1) / 2) < 0.95 * (s1 - s0) and abs(tv) <= z["half_len"] + 2:
                    return True
            return False
        lines = [it for it in lines if not inside(it) and not in_teeth(it) and not near_teeth_bit(it)]
        hw_noz = hw & ~zip_up
        if hw_noz.any():
            lines = split_by_mask(lines, hw_noz, 6 * up)
        short = [it for it in short if not inside(it) and not in_teeth(it) and not near_teeth_bit(it)]
        stitch = [c for c in stitch if not inside(c) and not in_teeth(c)]
    # a lone dash that joined nothing is still a stitch, never a solid line
    for it in short:
        if it["L"] < args.min_length * up:
            continue
        if args.no_dashes:
            lines.append(it)
        else:
            stitch.append({"pts": it["pts"], "w": it["w"], "dash": None, "gap": None, "single": True})

    fills = [] if args.no_fills else fill_regions(img, ink, min_area=400 * up * up)

    print("[4/6] Curves")
    k = max(3, int(3 * up))
    # ---- outer lines: one closed, white-filled shape per garment view -------
    outl = [it for it in lines if t1 == np.inf or it["w"] >= t2]
    ow = wmedian([it["w"] for it in outl], [it["L"] for it in outl]) if outl else 2.0 * up
    garments = []          # [{"d": path, "mask": filled area (working res)}]
    H1, W1 = ink.shape
    solid = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (int(2 * up) | 1,) * 2))
    cnts, _ = cv2.findContours(solid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cnts = [c for c in cnts if cv2.contourArea(c) > 0.02 * H1 * W1]
    cnts.sort(key=lambda c: cv2.boundingRect(c)[0])
    band = np.zeros((H1, W1), np.uint8)
    for c in cnts:
        full = np.zeros((H1, W1), np.uint8)
        cv2.drawContours(full, [c], -1, 1, -1)
        # the stroke's centre line: shrink the filled shape by half the outline weight
        r = max(1, int(round(ow / 2)))
        mid = cv2.erode(full, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1,) * 2))
        cc, _ = cv2.findContours(mid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cc:
            continue
        cc = max(cc, key=cv2.contourArea)
        pts = cc[:, 0, :].astype(float)
        d = fit_path(pts, args.accuracy * up, k, args.corner, closed=True)
        if not d:
            continue
        garments.append({"d": _scale_path(d, s), "mask": cv2.dilate(full, np.ones((int(ow) | 1,) * 2, np.uint8)) > 0})
        cv2.drawContours(band, [cc], -1, 1, max(3, int(round(ow + up))))
    if garments:
        keep = [it for it in lines if not (t1 == np.inf or it["w"] >= t2)]
        lines = keep + split_by_mask(outl, band > 0, 4 * up)

    def garment_of(pts):
        a2 = np.asarray(pts, float)
        if not len(a2):
            return -1
        xi = np.clip(np.round(a2[:, 0]).astype(int), 0, W1 - 1)
        yi = np.clip(np.round(a2[:, 1]).astype(int), 0, H1 - 1)
        best, bv = -1, 0.0
        for gi, g in enumerate(garments):
            v = g["mask"][yi, xi].mean()
            if v > bv:
                best, bv = gi, v
        return best if bv >= 0.5 else -1

    groups = {"Outlines": [], "Seams": [], "Fine_Lines": []}
    for it in lines:
        cls = "Outlines" if it["w"] >= t2 else ("Seams" if it["w"] >= t1 else "Fine_Lines")
        if t1 == np.inf:
            cls = "Outlines"
        d = _scale_path(fit_path(np.asarray(it["pts"]), args.accuracy * up, k, args.corner, it["closed"],
                                 reach=1.5 * it["w"] + k), s)
        if d:
            groups[cls].append((d, it["w"] * s, it["L"], garment_of(it["pts"])))

    stitch_out = []
    inkm = cv2.dilate(core.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    faint = ink > 0   # lighter dashes, only used to finish rows off at their ends
    # longest rows first; a later row is cut where it repeats one already placed
    occ = np.zeros(ink.shape, np.uint8)
    rows_sorted = sorted([c for c in stitch if not c.get("single")], key=lambda c: -poly_len(c["pts"]))
    placed = []
    for c in rows_sorted:
        pts = np.asarray(c["pts"], float)
        if len(pts) < 2:
            continue
        ext = c["w"] / 2 + up
        pts[0] = pts[0] + _unit(pts[0] - pts[min(len(pts) - 1, 4)]) * ext
        pts[-1] = pts[-1] + _unit(pts[-1] - pts[max(0, len(pts) - 5)]) * ext
        d0 = fit_path(pts, args.accuracy * up, k, args.corner)
        if not d0:
            continue
        poly = sample_path(d0, 0.5)
        if len(poly) < 2:
            continue
        # drop the parts that duplicate an already placed row
        H_, W_ = occ.shape
        xi = np.clip(np.round(poly[:, 0]).astype(int), 0, W_ - 1)
        yi = np.clip(np.round(poly[:, 1]).astype(int), 0, H_ - 1)
        dup = occ[yi, xi] > 0
        pieces, cur = [], []
        for p_, f_ in zip(poly, dup):
            if f_:
                if len(cur) > 1:
                    pieces.append(np.asarray(cur))
                cur = []
            else:
                cur.append(p_)
        if len(cur) > 1:
            pieces.append(np.asarray(cur))
        for pc in pieces:
            if poly_len(pc) < 3 * up:
                continue
            parts = place_stitch_row(pc, inkm, up, min_dash=0.8 * up)
            for pi, (cut, dash, gap) in enumerate(parts):
                if dash is not None:
                    blk = occ.copy()
                    for pj, (c2, _, _) in enumerate(parts):
                        if pj != pi:
                            cv2.polylines(blk, [np.round(c2).astype(np.int32).reshape(-1, 1, 2)], False, 255,
                                          thickness=max(5, int(round(2 * up))))
                    cut, extras = extend_stretch(cut, dash, gap, inkm, blk, up, faint=faint)
                    for ec, ed, eg in extras:
                        placed.append((ec, c["w"], ed, eg))
                        cv2.polylines(occ, [np.round(ec).astype(np.int32).reshape(-1, 1, 2)], False, 255,
                                      thickness=max(5, int(round(2 * up))))
                elif (occ[np.clip(np.round(cut[:, 1]).astype(int), 0, occ.shape[0] - 1),
                          np.clip(np.round(cut[:, 0]).astype(int), 0, occ.shape[1] - 1)] > 0).mean() > 0.2:
                    continue
                placed.append((cut, c["w"], dash, gap))
                cv2.polylines(occ, [np.round(cut).astype(np.int32).reshape(-1, 1, 2)], False, 255,
                              thickness=max(5, int(round(2 * up))))
    for cut, w, dash, gap in placed:
        d = fit_path(cut, 0.15 * up, max(2, k // 2), args.corner, sharpen=True)
        if not d:
            continue
        gid = garment_of(cut)
        if dash is None:
            stitch_out.append((_scale_path(d, s), w * s, None, None, gid))
            continue
        f = poly_len(sample_path(d, 0.25)) / max(poly_len(cut), 1e-6)
        stitch_out.append((_scale_path(d, s), w * s, dash * f * s, gap * f * s, gid))
    # single dashes: keep those not already part of a placed row
    for c in stitch:
        if not c.get("single"):
            continue
        a2 = np.round(np.asarray(c["pts"])).astype(int)
        if (occ[np.clip(a2[:, 1], 0, occ.shape[0] - 1), np.clip(a2[:, 0], 0, occ.shape[1] - 1)] > 0).mean() > 0.2:
            continue
        d = _scale_path(fit_path(np.asarray(c["pts"], float), args.accuracy * up, k, args.corner), s)
        if d:
            stitch_out.append((d, c["w"] * s, None, None, garment_of(c["pts"])))

    if not args.keep_widths:
        for name, lst in groups.items():
            if lst:
                m = wmedian([w for _, w, _, _ in lst], [L for _, _, L, _ in lst])
                groups[name] = [(d, m, L, g) for d, _, L, g in lst]
        if stitch_out:
            m = float(np.median([x[1] for x in stitch_out]))
            stitch_out = [(d, m, da, ga, g) for d, _, da, ga, g in stitch_out]

    print("[5/6] Writing SVG")
    sw = lambda w: max(0.25, round(w * 4) / 4)
    o = ['<?xml version="1.0" encoding="UTF-8"?>',
         f'<svg xmlns="http://www.w3.org/2000/svg" width="{W0}" height="{H0}" viewBox="0 0 {W0} {H0}">',
         f'<rect id="Background" width="{W0}" height="{H0}" fill="#FFFFFF"/>']
    ow_out = sw(ow * s)
    stems = {"Fine_Lines": "Fine_Line", "Seams": "Seam", "Outlines": "Outline"}
    cnt = defaultdict(int)

    def write_lines(gid, prefix):
        fl = [(c, col) for c, col in fills if garment_of(c) == gid]
        if fl:   # colour areas sit on the white outer line, under the lines
            o.append(f'<g id="{prefix}Fills" stroke="none">')
            for c, col in fl:
                cnt["fill"] += 1
                d = "M" + " L".join(f"{x*s:.2f},{y*s:.2f}" for x, y in c) + " Z"
                o.append(f'<path id="Fill_{cnt["fill"]}" d="{d}" fill="{col}"/>')
            o.append("</g>")
        for name in ("Fine_Lines", "Seams", "Outlines"):
            items = [x for x in groups[name] if x[3] == gid]
            if not items:
                continue
            o.append(f'<g id="{prefix}{name}" fill="none" stroke="#000000" stroke-linecap="round" stroke-linejoin="round">')
            for d, w, _, _ in items:
                cnt[name] += 1
                o.append(f'<path id="{prefix}{stems[name]}_{cnt[name]}" d="{d}" stroke-width="{sw(w)}"/>')
            o.append("</g>")
        rows = [x for x in stitch_out if x[4] == gid]
        if rows:
            o.append(f'<g id="{prefix}Stitching" fill="none" stroke="#000000" stroke-linecap="butt">')
            for d, w, dash, gap, _ in rows:
                cnt["st"] += 1
                pattern = f' stroke-dasharray="{dash:.2f} {gap:.2f}"' if dash else ""
                o.append(f'<path id="Stitch_{cnt["st"]}" d="{d}" stroke-width="{max(sw(w), 0.5)}"{pattern}/>')
            o.append("</g>")

    # each garment view: white-filled outer line underneath its seams and stitching
    for gi, g in enumerate(garments):
        p = f"Garment_{gi+1}_"
        o.append(f'<g id="Garment_{gi+1}">')
        o.append(f'<path id="{p}Outer_Line" d="{g["d"]}" fill="#FFFFFF" stroke="#000000" '
                 f'stroke-width="{ow_out}" stroke-linejoin="round"/>')
        write_lines(gi, p)
        o.append("</g>")
    if (any(x[3] == -1 for v in groups.values() for x in v) or any(x[4] == -1 for x in stitch_out)
            or any(garment_of(c) == -1 for c, _ in fills)):
        o.append('<g id="Other_Lines">')
        write_lines(-1, "Other_")
        o.append("</g>")

    if zippers:
        o.append('<g id="Zippers">')
    for i, z in enumerate(zippers):
        lw = max(0.4, round(z["wt"] * 0.08, 2))
        o.append(f'<g id="Zipper_{i+1}">')
        o.append(f'<path id="Zipper_{i+1}_Teeth" d="{z["teeth"]}" fill="#000000" stroke="none"/>')
        o.append(f'<path id="Zipper_{i+1}_Chain_Edges" d="{z["edges"]}" fill="none" stroke="#000000" stroke-width="{lw}"/>')
        o.append(f'<path id="Zipper_{i+1}_Centre" d="{z["centre"]}" fill="none" stroke="#FFFFFF" stroke-width="{lw}"/>')
        o.append(f'<path id="Zipper_{i+1}_Slider" d="{z["slider"]}" fill="#FFFFFF" stroke="#000000" stroke-width="{lw * 1.6:.2f}" stroke-linejoin="round"/>')
        o.append(f'<path id="Zipper_{i+1}_Pull" d="{z["pull"]}" fill="#FFFFFF" stroke="#000000" stroke-width="{lw * 1.6:.2f}" stroke-linejoin="round"/>')
        o.append(f'<path id="Zipper_{i+1}_Pull_Slot" d="{z["slot"]}" fill="none" stroke="#000000" stroke-width="{lw * 1.4:.2f}" stroke-linecap="round"/>')
        o.append("</g>")
    if zippers:
        o.append("</g>")

    if details:
        # one sub-group per button / toggle: traced pieces that touch each other
        boxes = []
        for d in details:
            v = np.array([float(x) for x in re.findall(r"-?\d+\.?\d*", d)]).reshape(-1, 2)
            boxes.append([*v.min(0), *v.max(0)])
        boxes = np.array(boxes)
        par = list(range(len(details)))
        def root(i):
            while par[i] != i:
                par[i] = par[par[i]]; i = par[i]
            return i
        pad = 3.0
        for i in range(len(details)):
            for j in range(i + 1, len(details)):
                bi, bj = boxes[i], boxes[j]
                if bi[0] - pad <= bj[2] and bj[0] - pad <= bi[2] and bi[1] - pad <= bj[3] and bj[1] - pad <= bi[3]:
                    par[root(i)] = root(j)
        clusters = defaultdict(list)
        for i in range(len(details)):
            clusters[root(i)].append(i)
        order = sorted(clusters.values(), key=lambda c: (boxes[c, 1].min(), boxes[c, 0].min()))
        o.append('<g id="Buttons" fill="#000000" fill-rule="evenodd" stroke="none">')
        for bi_, c in enumerate(order):
            o.append(f'<g id="Button_{bi_+1}">')
            for pj, i in enumerate(c):
                o.append(f'<path id="Button_{bi_+1}_Part_{pj+1}" d="{details[i]}"/>')
            o.append("</g>")
        o.append("</g>")
    o.append("</svg>")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(o))

    n = {k2: len(v) for k2, v in groups.items()}
    print(f"[6/6] Done -> {out}")
    print(f"  Outlines: {n['Outlines']}  Seams: {n['Seams']}  Fine lines: {n['Fine_Lines']}  "
          f"Stitch rows: {len(stitch_out)}  Hardware: {len(details)}  Zippers: {len(zippers)}  Fills: {len(fills)}")
    print(f"  Garment outer lines: {len(garments)}")

    if args.report or args.pdf:
        try:
            import cairosvg
        except ImportError:
            print("  (report/PDF skipped: pip install cairosvg)")
            return
        if args.pdf:
            pdf = os.path.splitext(out)[0] + ".pdf"
            cairosvg.svg2pdf(url=out, write_to=pdf)
            print(f"  PDF -> {pdf}")
        if args.report:
            png = cairosvg.svg2png(url=out, output_width=W0, output_height=H0)
            ren = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
            print("  " + accuracy_report(cv2.cvtColor(raw, cv2.COLOR_BGR2GRAY), ren))


def _scale_path(d, s):
    if not d or s == 1:
        return d
    return re.sub(r"-?\d+\.?\d*", lambda m: f"{float(m.group()) * s:.2f}", d)


def accuracy_report(orig, ren, tol=1.5):
    """Share of drawn ink reproduced, and share of vector ink that is real,
    each within `tol` px."""
    a = orig < 160
    b = ren < 160
    r = int(math.ceil(tol))
    ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    ad = cv2.dilate(a.astype(np.uint8), ker).astype(bool)
    bd = cv2.dilate(b.astype(np.uint8), ker).astype(bool)
    recall = (a & bd).sum() / max(a.sum(), 1)
    precision = (b & ad).sum() / max(b.sum(), 1)
    f1 = 2 * recall * precision / max(recall + precision, 1e-9)
    return f"Accuracy (within {tol}px): drawing covered {recall:.1%}, vector on-line {precision:.1%}, F1 {f1:.1%}"


def main():
    files = [a for a in sys.argv[1:] if not a.startswith("-")]
    if files and os.path.isdir(files[0]):
        folder = files[0]
        rest = [a for a in sys.argv[1:] if a != folder]
        for f in sorted(os.listdir(folder)):
            if f.lower().endswith(IMG_EXT) and "_vector" not in f:
                print(f"\n=== {f}")
                convert([os.path.join(folder, f)] + [a for a in rest if a != "-o"])
        return
    convert()


if __name__ == "__main__":
    main()
