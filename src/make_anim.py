#!/usr/bin/env python3
"""Generate the animated GIFs for the report from results/data/*.json.

Renders frame by frame with Pillow.  No display needed.
Output: results/figures/*.gif

Usage:  nix-shell -p python3Packages.pillow dejavu_fonts --run "python3 src/make_anim.py"
        (dejavu_fonts gives a real TrueType monospace; without it the text falls back
         to Pillow's scalable default font, which is still readable.)

Every number drawn comes from results/data (written by src/extract.py); nothing is typed in.
"""
from __future__ import annotations
import datetime as dt
import json, math, os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIGDIR = os.path.join(HERE, "results", "figures")
DATADIR = os.path.join(HERE, "results", "data")
os.makedirs(FIGDIR, exist_ok=True)

# ─── palette (3Blue1Brown / Manim) ──────
BG      = (13, 17, 23)
FAINT   = (34, 42, 53)
GREY    = (99, 110, 123)
TEXT    = (201, 212, 224)
BLUE    = (88, 196, 221)     # #58c4dd  cluster mempool
ORANGE  = (240, 172, 95)     # #f0ac5f  ancestor-set builder
GREEN   = (131, 193, 103)    # #83c167
RED     = (252, 98, 85)      # #fc6255
PURPLE  = (166, 127, 214)    # #a67fd6
YELLOW  = (245, 213, 71)     # #f5d547  the mined position

W, H = 1200, 700
FPS = 10
PACE = 1.6


def sec(seconds):
    return int(round(FPS * seconds * PACE))
SS = 3  # supersampling factor for sharp text and smooth edges

LEG_BUILDERS = [(ORANGE, "ancestor-set builder (v30 and earlier)", "line"),
                (BLUE, "cluster mempool (v31 and later)", "line")]


def lerp(a, b, t):
    return a + (b - a) * t


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def mix(c1, c2, t):
    return tuple(int(round(lerp(x, y, t))) for x, y in zip(c1, c2))


def fmt(n):
    return f"{n:,.0f}"


def day(s):
    return dt.date.fromisoformat(s)


def short_day(s):
    d = day(s)
    return f"{d.strftime('%b')} {d.day}"


def circle(draw, x, y, r, color, outline=None, width=1):
    x, y, r = x*SS, y*SS, r*SS
    draw.ellipse([x-r, y-r, x+r, y+r], fill=color, outline=outline, width=width*SS)


def ring(draw, x, y, r, color, width=3):
    x, y, r = x*SS, y*SS, r*SS
    draw.ellipse([x-r, y-r, x+r, y+r], outline=color, width=width*SS)


def line(draw, a, b, color, width=1):
    draw.line([a[0]*SS, a[1]*SS, b[0]*SS, b[1]*SS], fill=color, width=max(1, width*SS))


def dashed(draw, a, b, color, width=1, dash=8, gap=6):
    length = math.hypot(b[0]-a[0], b[1]-a[1])
    if length == 0:
        return
    ux, uy = (b[0]-a[0]) / length, (b[1]-a[1]) / length
    s = 0.0
    while s < length:
        e = min(s + dash, length)
        line(draw, (a[0]+ux*s, a[1]+uy*s), (a[0]+ux*e, a[1]+uy*e), color, width)
        s += dash + gap


def rect(draw, x0, y0, x1, y1, color, outline=None):
    draw.rectangle([x0*SS, y0*SS, x1*SS, y1*SS], fill=color, outline=outline)


def diamond(draw, x, y, r, color):
    x, y, r = x*SS, y*SS, r*SS
    draw.polygon([(x, y-r), (x+r, y), (x, y+r), (x-r, y)], fill=color, outline=BG)


_font_cache = {}
_font_paths = None
def _find_fonts():
    """Locate a real TrueType monospace; NixOS has no /usr/share/fonts."""
    global _font_paths
    if _font_paths is None:
        import glob
        pats = ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                "/run/current-system/sw/share/X11/fonts/DejaVuSansMono.ttf"]
        for base in ("/nix/store/*dejavu*", "/nix/store/*/share/fonts"):
            pats += glob.glob(base + "/**/DejaVuSansMono.ttf", recursive=True)
            pats += glob.glob(base + "/**/DejaVuSans.ttf", recursive=True)
        _font_paths = pats
    return _font_paths

def text(draw, x, y, s, color=TEXT, anchor="mm", size=26, box=False):
    key = size * SS
    if key not in _font_cache:
        font = None
        for p in _find_fonts():
            try:
                font = ImageFont.truetype(p, key); break
            except OSError:
                continue
        if font is None:                       # Pillow >=10.1 scales the default font
            try:
                font = ImageFont.load_default(size=key)
            except TypeError:
                font = ImageFont.load_default()
        _font_cache[key] = font
    if box:
        l, t, r, b = draw.textbbox((x*SS, y*SS), s, font=_font_cache[key], anchor=anchor)
        draw.rectangle([l - 4*SS, t - 3*SS, r + 4*SS, b + 3*SS], fill=BG)
    draw.text((x*SS, y*SS), s, fill=color, font=_font_cache[key], anchor=anchor)


def nice_step(span, target=6):
    raw = span / target
    mag = 10 ** math.floor(math.log10(raw))
    return next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw)


def caption(draw, s, color, size=18):
    """Bottom caption: one line, or a list of (text, color) lines."""
    lines = s if isinstance(s, list) else [(s, color)]
    for k, (t, c) in enumerate(lines):
        text(draw, W//2, H - 30 - 26 * (len(lines) - 1 - k), t, c, size=size)


def legend(draw, items, x=28, y=68):
    """Small key in the top-left: items are (color, label, 'node'|'line')."""
    for color, label, kind in items:
        if kind == "line":
            line(draw, (x, y), (x+24, y), color, 3)
        else:
            circle(draw, x+12, y, 5, color)
        text(draw, x+34, y, label, TEXT, anchor="lm", size=15)
        y += 22


def _new_frame():
    """Create a supersampled frame."""
    return Image.new("RGB", (W*SS, H*SS), BG)


def _finish_frame(img):
    """Downscale supersampled frame to final size (anti-aliased)."""
    return img.resize((W, H), Image.LANCZOS)


_palette = None
def _shared_palette():
    """One palette for every frame: each named colour blended into the background in steps,
    so anti-aliased edges quantize the same way in every frame and colours don't drift."""
    global _palette
    if _palette is None:
        colors = [FAINT, GREY, TEXT, BLUE, ORANGE, GREEN, RED, PURPLE, YELLOW]
        strip = Image.new("RGB", (len(colors) * 28, 1))
        for i, c in enumerate(colors):
            for k in range(28):
                strip.putpixel((i * 28 + k, 0), mix(BG, c, k / 27))
        _palette = strip.quantize(colors=256, method=Image.Quantize.MEDIANCUT)
    return _palette


def save_gif(frames, path, duration_ms=1000 // FPS):
    """Save list of PIL Images as an animated GIF."""
    pal = _shared_palette()
    frames = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=duration_ms, loop=0, optimize=False)
    print(f"  [gif] {os.path.basename(path)}  ({len(frames)} frames, {len(frames)*duration_ms/1000:.1f}s)")


def load(name):
    with open(os.path.join(DATADIR, name)) as f:
        return json.load(f)


def cluster_numbers(ex):
    """Both builders' scores for an example cluster, each in its own arithmetic.

    The v30 ancestor-set builder divides by whole vB (weight / 4 rounded up, sigops-adjusted);
    cluster mempool divides by weight / 4 (sigops-adjusted), keeping fractions."""
    T = {t["pos"]: t for t in ex["txs"]}
    cl = ex["meta"]["cluster"]
    parent, kids = cl[0], cl[1:]
    anc = {k: (T[parent]["fee"] + T[k]["fee"]) / (T[parent]["vsize"] + T[k]["vsize"]) for k in kids}
    best = max(kids, key=lambda k: anc[k])
    ties = [k for k in kids if k != best and anc[k] == anc[best]]
    fee = sum(T[p]["fee"] for p in cl)
    wu = sum(T[p]["adj_weight"] for p in cl)
    return {"T": T, "cluster": cl, "parent": parent, "kids": kids, "best": best, "ties": ties,
            "anc": anc[best], "chunk": fee / (wu / 4), "fee": fee, "wu": wu}


# ═══════════════════════════════════════════════════════════════
# 1. TWO SCORES: one real cluster, scored by each builder
# ═══════════════════════════════════════════════════════════════
def make_two_scores():
    ex = next(e for e in load("examples.json") if e["meta"]["height"] == 980003)
    c = cluster_numbers(ex)
    T, P, kids = c["T"], c["parent"], c["kids"]
    names = {P: "P", kids[0]: "A", kids[1]: "B", kids[2]: "C"}
    rate = lambda p: T[p]["fee"] / (T[p]["adj_weight"] / 4)
    pos = {P: (380, 265), kids[0]: (170, 480), kids[1]: (380, 480), kids[2]: (590, 480)}
    rad = {p: 10 + 34 * math.sqrt(T[p]["adj_weight"] / T[P]["adj_weight"]) for p in c["cluster"]}
    AX, AT, AB, AMAX = 930, 150, 590, 10.0
    ay = lambda v: AB - (AB - AT) * v / AMAX
    dot_x = {P: AX, kids[0]: AX, kids[1]: AX, kids[2]: AX + 16}
    dot_lab = {P: "P", kids[0]: "A", kids[2]: "B, C"}

    def scene(draw, title, title_col, ringcol, marks, status, status_col, sub=None):
        text(draw, W//2, 36, title, title_col, size=22)
        text(draw, W - 28, 36, "heuristic 1: scores", GREY, anchor="rm", size=14)
        legend(draw, LEG_BUILDERS)
        for k in kids:
            line(draw, pos[P], pos[k], GREY, 2)
        for p in c["cluster"]:
            x, y = pos[p]
            circle(draw, x, y, rad[p], FAINT)
            if p in ringcol:
                ring(draw, x, y, rad[p] + 5, ringcol[p], 4)
            text(draw, x, y, names[p], TEXT, size=24)
            ly = y + rad[p] + 22 if p != P else y - rad[p] - 46
            text(draw, x, ly, f"{fmt(T[p]['fee'])} sat, {fmt(T[p]['adj_weight'])} WU", GREY, size=17)
            text(draw, x, ly + 24, f"{rate(p):.3f} sat/vB", TEXT, size=17)
        line(draw, (AX, AT), (AX, AB), GREY, 2)
        for v in range(0, 11, 2):
            line(draw, (AX - 6, ay(v)), (AX, ay(v)), GREY, 2)
            text(draw, AX - 14, ay(v), str(v), GREY, anchor="rm", size=17)
        text(draw, AX, AT - 22, "sat/vB", GREY, size=17)
        for p in c["cluster"]:
            circle(draw, dot_x[p], ay(rate(p)), 6, GREY)
            if p in dot_lab:
                text(draw, dot_x[p] + 12, ay(rate(p)), dot_lab[p], GREY, anchor="lm", size=16)
        for value, col, label in marks:
            line(draw, (AX - 40, ay(value)), (AX + 40, ay(value)), col, 4)
            text(draw, AX + 50, ay(value), label, col, anchor="lm", size=17)
        caption(draw, ([(sub, GREY)] if sub else []) + [(status, status_col)], status_col)

    frames = []
    best, ties = c["best"], c["ties"]
    tie_note = f"; P + {', '.join(names[k] for k in ties)} ties" if ties else ""
    anc_lab, chunk_lab = f"ancestor-set {c['anc']:.3f}", f"chunk {c['chunk']:.3f}"
    for fi in range(sec(4)):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        scene(draw, f"One cluster from block {fmt(ex['meta']['height'])}", TEXT, {}, [],
              f"a parent paying {rate(P):.3f} sat/vB, and three children that spend it", TEXT)
        frames.append(_finish_frame(img))
    for fi in range(sec(6)):
        t = ease(fi / sec(2))
        v = lerp(rate(best), c["anc"], t)
        img = _new_frame(); draw = ImageDraw.Draw(img)
        scene(draw, "ACT 1: the ancestor-set builder scores P with its best child", ORANGE,
              {P: ORANGE, best: ORANGE}, [(v, ORANGE, anc_lab if t >= 1 else "")],
              f"({fmt(T[P]['fee'])} + {fmt(T[best]['fee'])}) sat / ({fmt(T[P]['vsize'])} + {fmt(T[best]['vsize'])}) vB = {c['anc']:.3f} sat/vB",
              ORANGE, f"whole vB: weight / 4 rounded up{tie_note}")
        frames.append(_finish_frame(img))
    for fi in range(sec(6)):
        t = ease(fi / sec(2))
        v = lerp(rate(kids[0]), c["chunk"], t)
        img = _new_frame(); draw = ImageDraw.Draw(img)
        scene(draw, "ACT 2: cluster mempool scores the cluster as one chunk", BLUE,
              {p: BLUE for p in c["cluster"]}, [(c["anc"], ORANGE, anc_lab), (v, BLUE, chunk_lab if t >= 1 else "")],
              f"{fmt(c['fee'])} sat / ({fmt(c['wu'])} WU / 4) = {c['chunk']:.3f} sat/vB", BLUE,
              "the best chunk of the linearized cluster is all four transactions")
        frames.append(_finish_frame(img))
    for fi in range(sec(6)):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        scene(draw, "RESULT: same transactions, two scores", GREEN, {}, [(c["anc"], ORANGE, anc_lab), (c["chunk"], BLUE, chunk_lab)],
              "where the miner put the cluster suggests which score it used", YELLOW)
        frames.append(_finish_frame(img))
    save_gif(frames, os.path.join(FIGDIR, "two_scores.gif"))


# ═══════════════════════════════════════════════════════════════
# 2. PLACEMENT: where two real blocks put such a cluster
# ═══════════════════════════════════════════════════════════════
def _placement_act(frames, ex, act):
    meta, txs = ex["meta"], ex["txs"]
    c = cluster_numbers(ex)
    T, cl = c["T"], c["cluster"]
    is_v31 = meta["label"].startswith("cluster_v31")
    size = (lambda t: t["adj_weight"] / 4) if is_v31 else (lambda t: t["vsize"])
    unit = "fee / (weight / 4), cluster mempool's unit" if is_v31 else "fee / whole vB, the ancestor-set builder's unit"
    has_child = {p for t in txs for p in t["parents"]}
    single = {t["pos"]: t["fee"] / size(t) for t in txs if not t["parents"] and t["pos"] not in has_child}
    lo, hi, n = cl[0], cl[-1], len(txs)
    pred31 = min(T[p]["rank_v31"] for p in cl) + 1
    pred30 = min(T[p]["rank_v30"] for p in cl) + 1
    own, other = (c["chunk"], c["anc"]) if is_v31 else (c["anc"], c["chunk"])
    other_pred = pred30 if is_v31 else pred31

    def wrong_side(rank):
        r0 = T[lo][rank]
        return sum(1 for t in txs if (t["pos"] < lo and t[rank] > r0) or (t["pos"] > hi and t[rank] < r0))
    w31, w30 = wrong_side("rank_v31"), wrong_side("rank_v30")

    above = sorted(p for p in single if p < lo)[-2:]
    below = sorted(p for p in single if p > hi)[:2]
    rows, last = [], None
    for p in above:
        if last is not None and p - last > 1:
            rows.append(("gap", last + 1, p - 1))
        rows.append(("tx", p, single[p])); last = p
    if lo - last > 1:
        rows.append(("gap", last + 1, lo - 1))
    rows.append(("cluster", lo, hi))
    last = hi
    for p in below:
        if p - last > 1:
            rows.append(("gap", last + 1, p - 1))
        rows.append(("tx", p, single[p])); last = p
    prev_rate, next_rate = single[above[-1]], single[below[0]]

    LX0, LX1, RH, CH = 200, 640, 44, 116
    top = 120 + (440 - sum(CH if r[0] == "cluster" else RH for r in rows)) / 2
    MX, MT, MB = 900, 120, 560
    my = lambda pos: MT + (MB - MT) * pos / n
    head = f"ACT {act}: block {fmt(meta['height'])} ({meta['pool']})"

    def frame(reveal, tags=0.0, check=0.0, other_check=0.0, done=False, title=head, title_col=TEXT, status="", status_col=TEXT):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        text(draw, W//2, 36, title, title_col, size=22)
        text(draw, W - 28, 36, "heuristic 2: positioning", GREY, anchor="rm", size=14)
        y = top
        for k, row in enumerate(rows):
            a = ease(min(1.0, max(0.0, reveal * (len(rows) + 1) - k)))
            kind = row[0]
            h = CH if kind == "cluster" else RH
            if kind == "tx":
                text(draw, LX0 - 14, y + h / 2, f"#{fmt(row[1])}", mix(BG, GREY, a), anchor="rm", size=16)
                rect(draw, LX0, y + 4, LX1, y + h - 4, mix(BG, FAINT, a))
                text(draw, LX0 + 16, y + h / 2, f"{row[2]:.4f} sat/vB", mix(BG, TEXT, a), anchor="lm", size=18)
                text(draw, LX1 - 14, y + h / 2, "standalone tx", mix(BG, GREY, a), anchor="rm", size=15)
            elif kind == "gap":
                text(draw, LX0 - 14, y + h / 2, f"#{fmt(row[1])} to #{fmt(row[2])}", mix(BG, GREY, a), anchor="rm", size=16)
                text(draw, LX0 + 16, y + h / 2, f"{row[2] - row[1] + 1} txs in other clusters", mix(BG, GREY, a * 0.8), anchor="lm", size=16)
            else:
                text(draw, LX0 - 14, y + h / 2, f"#{fmt(lo)} to #{fmt(hi)}", mix(BG, YELLOW, a), anchor="rm", size=16)
                dashed(draw, (LX0, y + 4), (LX1, y + 4), mix(BG, YELLOW, a), 2)
                dashed(draw, (LX0, y + h - 4), (LX1, y + h - 4), mix(BG, YELLOW, a), 2)
                dashed(draw, (LX0, y + 4), (LX0, y + h - 4), mix(BG, YELLOW, a), 2)
                dashed(draw, (LX1, y + 4), (LX1, y + h - 4), mix(BG, YELLOW, a), 2)
                text(draw, LX0 + 16, y + 26, f"the cluster ({len(cl)} txs)", mix(BG, YELLOW, a), anchor="lm", size=17)
                if tags > 0:
                    for k2, (lab, val, col) in enumerate(((f"chunk feerate {c['chunk']:.4f}", c["chunk"], BLUE),
                                                          (f"ancestor-set score {c['anc']:.4f}", c["anc"], ORANGE))):
                        tx = LX0 + 16
                        lit = 1.0
                        if (check or other_check) and not done:
                            is_own = val == own
                            lit = 1.0 if (is_own and check and not other_check) or (not is_own and other_check) else 0.35
                        text(draw, tx, y + 60 + 28 * k2, lab, mix(BG, col, ease(tags) * lit), anchor="lm", size=16)
            y += h
        text(draw, LX0, y + 22, f"sat/vB = {unit}", GREY, anchor="lm", size=14)
        line(draw, (MX, MT), (MX, MB), GREY, 2)
        text(draw, MX, MT - 20, f"the whole block, {fmt(n)} txs", GREY, size=15)
        text(draw, MX - 10, MT, "#1", GREY, anchor="rm", size=14)
        text(draw, MX - 10, MB, f"#{fmt(n)}", GREY, anchor="rm", size=14)
        if reveal >= 1:
            line(draw, (MX - 14, my(lo)), (MX, my(lo)), YELLOW, 4)
            text(draw, MX - 20, my(lo), f"mined #{fmt(lo)}", YELLOW, anchor="rm", size=15)
        if check:
            pos31 = pred31 if is_v31 else pred30
            col = BLUE if is_v31 else ORANGE
            line(draw, (MX, my(pos31)), (MX + 14, my(pos31)), mix(BG, col, ease(check)), 4)
            text(draw, MX + 20, my(pos31), f"{'cluster mempool' if is_v31 else 'ancestor-set'} #{fmt(pos31)}", mix(BG, col, ease(check)), anchor="lm", size=15)
        if other_check:
            col = ORANGE if is_v31 else BLUE
            line(draw, (MX, my(other_pred)), (MX + 14, my(other_pred)), mix(BG, col, ease(other_check)), 4)
            text(draw, MX + 20, my(other_pred), f"{'ancestor-set' if is_v31 else 'cluster mempool'} #{fmt(other_pred)}", mix(BG, col, ease(other_check)), anchor="lm", size=15)
        caption(draw, status, status_col, size=18)
        return _finish_frame(img)

    own_name, other_name = ("chunk feerate", "ancestor-set score") if is_v31 else ("ancestor-set score", "chunk feerate")
    own_col, other_col = (BLUE, ORANGE) if is_v31 else (ORANGE, BLUE)
    direction = "below" if other < own else "above"
    for fi in range(sec(4)):
        frames.append(frame(ease(fi / sec(2.5)), status=f"part of the block, from the highest feerate down: the miner put a cluster at #{fmt(lo)}",
                            status_col=TEXT))
    for fi in range(sec(4)):
        frames.append(frame(1, tags=fi / sec(1), status="the cluster has two scores, one for each builder", status_col=TEXT))
    for fi in range(sec(5)):
        frames.append(frame(1, tags=1, check=fi / sec(1),
                            status=f"its {own_name} {own:.4f} sits between the standalone txs around it, {prev_rate:.4f} and {next_rate:.4f}",
                            status_col=own_col))
    for fi in range(sec(5)):
        frames.append(frame(1, tags=1, check=1, other_check=fi / sec(1),
                            status=f"its {other_name} {other:.4f} would put it {direction} all of these, at #{fmt(other_pred)}",
                            status_col=other_col))
    verdict = ("RESULT: positioning matches cluster mempool", BLUE) if is_v31 else ("RESULT: positioning matches an ancestor-set builder", ORANGE)
    for fi in range(sec(6)):
        frames.append(frame(1, tags=1, check=1, other_check=1, done=True, title=verdict[0], title_col=verdict[1],
                            status=[("over the whole block, txs each order puts on the other side of the cluster:", GREY),
                                    (f"cluster mempool order {fmt(w31)}, ancestor-set order {fmt(w30)}", GREEN)],
                            status_col=GREEN))
    print(f"  block {meta['height']}: anc {c['anc']:.4f} chunk {c['chunk']:.4f} predicted v30 {pred30} v31 {pred31} "
          f"mined {lo}-{hi} neighbours {prev_rate:.4f} {next_rate:.4f} wrong-side v31 {w31} v30 {w30} rows {[r[:2] for r in rows]}")


def make_placement():
    examples = {e["meta"]["height"]: e for e in load("examples.json")}
    frames = []
    _placement_act(frames, examples[980003], 1)
    _placement_act(frames, examples[980000], 2)
    save_gif(frames, os.path.join(FIGDIR, "placement.gif"))


# ═══════════════════════════════════════════════════════════════
# 3. ADOPTION: share of blocks per difficulty period
# ═══════════════════════════════════════════════════════════════
BIG = {"F2Pool": "F2Pool", "ViaBTC": "ViaBTC", "SpiderPool": "SpiderPool", "Foundry USA": "Foundry", "MARA Pool": "MARA"}


def make_adoption():
    A = load("adoption.json")
    periods = A["difficulty_periods"]
    n = len(periods)
    PX0, PX1, PT, PB = 140, 1060, 215, 570
    slot = (PX1 - PX0) / n
    py = lambda share: PB - (PB - PT) * share
    events = []
    for t in A["timeline"]:
        if t["pool"] in BIG and t["majority_from"]:
            idx = next(i for i, p in enumerate(periods) if p["first_day"] <= t["majority_from"] <= p["last_day"])
            events.append((idx, BIG[t["pool"]], t["majority_from"]))
    release_idx = next(i for i, p in enumerate(periods) if p["first_day"] <= "2026-04-15" <= p["last_day"])

    def frame(shown, title, title_col, status, status_col):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        text(draw, W//2, 36, title, title_col, size=22)
        legend(draw, [(BLUE, "blocks labelled cluster mempool", "node"),
                      (TEXT, "95% interval from mining luck", "line"),
                      (GREEN, "a pool's 7-day share stays >= 50% from that day", "line")])
        for v in (0, 0.2, 0.4, 0.6, 0.8, 1.0):
            line(draw, (PX0, py(v)), (PX1, py(v)), FAINT, 1)
            text(draw, PX0 - 10, py(v), f"{v*100:.0f}%", GREY, anchor="rm", size=16)
        prev_month = None
        for i, p in enumerate(periods):
            x = PX0 + slot * (i + 0.5)
            month = day(p["first_day"]).strftime("%b")
            if month != prev_month:
                text(draw, x, PB + 20, month, GREY, size=16)
                prev_month = month
            if i >= shown:
                continue
            share = p["cluster_v31"] / p["n"]
            g = min(1.0, shown - i)
            half = 1.96 * math.sqrt(share * (1 - share) / p["n"])
            bw = slot * 0.36
            top = py(share * ease(g))
            if p["complete"]:
                rect(draw, x - bw, top, x + bw, PB, BLUE)
            else:
                rect(draw, x - bw, top, x + bw, PB, mix(BG, BLUE, 0.45), outline=BLUE)
            if g >= 1 and half > 0:
                line(draw, (x, py(share - half)), (x, py(share + half)), TEXT, 2)
            if g >= 1 and i == n - 1:
                text(draw, x + bw + 10, top, f"{share*100:.1f}%", TEXT, anchor="lm", size=18)
        taken = []
        for i, name, when in sorted(events):
            label = f"{name} {short_day(when)}"
            x = PX0 + slot * (i + 0.5)
            half_w = 0.6 * 16 * len(label) / 2 + 8
            row = 0
            while any(r == row and abs(x - tx) < half_w + tw for r, tx, tw in taken):
                row += 1
            taken.append((row, x, half_w))
            if i < shown:
                ly = PT - 30 + 22 * row
                line(draw, (x, ly + 10), (x, py(periods[i]["cluster_v31"] / periods[i]["n"]) - 4), GREEN, 1)
                text(draw, x, ly, label, GREEN, size=16, box=True)
        if release_idx < shown:
            x = PX0 + slot * (release_idx + 0.5)
            text(draw, x, PB - 18, "v31.0", GREY, size=15)
        caption(draw, status, status_col)
        return _finish_frame(img)

    frames = []
    title = "Share of blocks labelled cluster mempool, per 2,016-block period"
    per = max(1, sec(0.6))
    for fi in range(n * per):
        shown = fi / per
        i = min(n - 1, int(shown))
        p = periods[i]
        partial = "" if p["complete"] else ", partial period"
        frames.append(frame(shown + 0.25, title, TEXT,
                            f"{short_day(p['first_day'])} to {short_day(p['last_day'])}: {p['cluster_v31']/p['n']*100:.1f}% "
                            f"of {fmt(p['n'])} blocks{partial}", BLUE))
    cur = periods[-1]
    share = cur["cluster_v31"] / cur["n"]
    half = 1.96 * math.sqrt(share * (1 - share) / cur["n"])
    for fi in range(sec(6)):
        frames.append(frame(n, f"RESULT: {share*100:.1f}% of this period's blocks likely use cluster mempool", GREEN,
                            [(f"current period ({short_day(cur['first_day'])} to {short_day(cur['last_day'])}, {fmt(cur['n'])} of 2,016 blocks): "
                              f"{share*100:.1f}%, ±{half*100:.1f} percentage points", YELLOW),
                             (f"±: the 95% interval from mining luck, {100*(share-half):.1f}% to {100*(share+half):.1f}%", GREY)], YELLOW))
    save_gif(frames, os.path.join(FIGDIR, "adoption.gif"))


# ═══════════════════════════════════════════════════════════════
# 4. POOLS: who builds with what, last 2,016 blocks
# ═══════════════════════════════════════════════════════════════
def make_pools():
    A = load("adoption.json")
    L = A["last_2016"]
    total = sum(sum(c.values()) for c in L["pools"].values())
    ranked = sorted(L["pools"].items(), key=lambda kv: -sum(kv[1].values()))
    top, rest = ranked[:10], ranked[10:]
    other = {}
    for _, c in rest:
        for k, v in c.items():
            other[k] = other.get(k, 0) + v
    rows = top + [("the rest", other)]
    BX0, BX1, RT = 250, 750, 150
    rh = 36
    scale = (BX1 - BX0) / 0.30
    v_all = sum(c.get("cluster_v31", 0) for c in L["pools"].values())
    a_all = sum(c.get("ancestor_set", 0) for c in L["pools"].values())
    short = lambda p: p.replace(" USA", "").replace(" Pool", "")
    all_v31 = [short(p) for p, c in top if c.get("cluster_v31", 0) == sum(c.values())]
    no_v31 = [short(p) for p, c in top if c.get("ancestor_set", 0) == sum(c.values())]

    def frame(progress, title, title_col, status, status_col):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        text(draw, W//2, 36, title, title_col, size=22)
        legend(draw, [(BLUE, "cluster mempool", "node"), (ORANGE, "ancestor-set", "node")])
        for k in range(0, 6):
            x = BX0 + scale * 0.05 * k
            line(draw, (x, RT - 14), (x, RT + rh * len(rows)), FAINT, 1)
            text(draw, x, RT + rh * len(rows) + 16, f"{5*k}%", GREY, size=15)
        for i, (pool, c) in enumerate(rows):
            y = RT + rh * i + rh / 2
            nblk = sum(c.values())
            v, a = c.get("cluster_v31", 0), c.get("ancestor_set", 0)
            g = ease(min(1.0, max(0.0, progress - i)))
            text(draw, BX0 - 14, y, pool, TEXT, anchor="rm", size=19)
            x = BX0
            for val, col in ((v, BLUE), (a, ORANGE), (nblk - v - a, GREY)):
                if val:
                    w = scale * val / total * g
                    rect(draw, x, y - 11, x + max(w - 2, 0), y + 11, col)
                    x += w
            if g >= 1:
                conc = v + a
                text(draw, x + 10, y, f"{100*nblk/total:.1f}%", TEXT, anchor="lm", size=16)
                if conc:
                    text(draw, 1010, y, f"{100*v/conc:.0f}%", BLUE if v else GREY, anchor="rm", size=16)
        text(draw, BX0, RT + rh * len(rows) + 40, "share of the last 2,016 blocks", GREY, anchor="lm", size=15)
        text(draw, 1010, RT - 24, "cluster mempool", GREY, anchor="rm", size=15)
        caption(draw, status, status_col)
        return _finish_frame(img)

    frames = []
    title = f"Who builds with cluster mempool: blocks {fmt(L['first_height'])} to {fmt(L['last_height'])}"
    per = max(1, sec(0.5))
    for fi in range(len(rows) * per):
        frames.append(frame(fi / per + 1 / per, title, TEXT,
                            f"{short_day(L['first_day'])} to {short_day(L['last_day'])}: pools by share of blocks", TEXT))
    for fi in range(sec(6)):
        frames.append(frame(len(rows), f"RESULT: {100*v_all/total:.1f}% cluster mempool, {100*a_all/total:.1f}% ancestor-set", GREEN,
                            [(f"likely all cluster mempool: {', '.join(all_v31)}", BLUE),
                             (f"likely all ancestor-set: {', '.join(no_v31)}", ORANGE)], YELLOW))
    save_gif(frames, os.path.join(FIGDIR, "pools.gif"))


# ═══════════════════════════════════════════════════════════════
# 5. MONTHLY: each pool's switch, month by month
# ═══════════════════════════════════════════════════════════════
def make_monthly():
    A = load("adoption.json")
    M = A["monthly"]
    months = sorted({m for ms in M.values() for m in ms})
    pools = [p for p in M if sum(sum(c.values()) for c in M[p].values()) >= 100]
    tl = {t["pool"]: t for t in A["timeline"]}
    pools.sort(key=lambda p: (tl.get(p, {}).get("first_v31") or "9999", -sum(sum(c.values()) for c in M[p].values())))
    CX0, CT = 230, 100
    cw, ch = 100, 30
    snap = A["snapshot_day"]
    partial = {"2026-04", snap[:7]}
    notes = {m: [] for m in months}
    for p in pools:
        t = tl.get(p)
        if not t:
            continue
        for key, label in (("majority_from", "majority from"),):
            if t[key] and t[key][:7] in notes:
                notes[t[key][:7]].append(f"{p}: {label} {short_day(t[key])}")

    def frame(shown, title, title_col, status_lines):
        img = _new_frame(); draw = ImageDraw.Draw(img)
        text(draw, W//2, 36, title, title_col, size=22)
        for j, m in enumerate(months):
            lab = dt.date.fromisoformat(m + "-01").strftime("%b") + ("*" if m in partial else "")
            text(draw, CX0 + cw * (j + 0.5), CT - 16, lab, GREY, size=17)
        for i, p in enumerate(pools):
            y = CT + ch * i
            text(draw, CX0 - 14, y + ch / 2, p, TEXT, anchor="rm", size=18)
            for j, m in enumerate(months):
                if j >= shown:
                    continue
                x = CX0 + cw * j
                c = M[p].get(m, {})
                conc = c.get("cluster_v31", 0) + c.get("ancestor_set", 0)
                if conc:
                    s = c.get("cluster_v31", 0) / conc
                    col = mix((22, 27, 35), BLUE, s)
                    rect(draw, x + 3, y + 3, x + cw - 3, y + ch - 3, col)
                    if c.get("cluster_v31", 0):
                        text(draw, x + cw / 2, y + ch / 2, f"{100*s:.0f}", BG if s > 0.6 else TEXT, size=16)
                else:
                    text(draw, x + cw / 2, y + ch / 2, "-", GREY, size=17)
        text(draw, CX0, CT + ch * len(pools) + 16,
             f"% of each pool's conclusive blocks labelled cluster mempool; blank 0%; - no conclusive block; * partial",
             GREY, anchor="lm", size=15)
        caption(draw, status_lines, TEXT)
        return _finish_frame(img)

    def note_lines(m):
        items = notes[m]
        if not items:
            return [("no pool passed 50% for good this month", GREY)]
        half = (len(items) + 1) // 2
        return [("; ".join(items[:half]), YELLOW)] + ([("; ".join(items[half:]), YELLOW)] if items[half:] else [])

    frames = []
    for j, m in enumerate(months):
        for fi in range(sec(2.5)):
            frames.append(frame(j + 1, f"Each pool's switch, month by month: {dt.date.fromisoformat(m + '-01').strftime('%B %Y')}",
                                TEXT, note_lines(m)))
    took = lambda p: (day(tl[p]["majority_from"]) - day(tl[p]["first_v31"])).days
    for fi in range(sec(6)):
        frames.append(frame(len(months), "RESULT: switches are staged, not one-day flips", GREEN,
                            [("majority from: the trailing 7-day share stays >= 50% from that day on", GREY),
                             (f"first v31 block to majority: SpiderPool {took('SpiderPool')} days, MARA {took('MARA Pool')} days, "
                              f"Foundry {took('Foundry USA')} days", YELLOW)]))
    save_gif(frames, os.path.join(FIGDIR, "monthly.gif"))


if __name__ == "__main__":
    print("generating animated GIFs…")
    make_two_scores()
    make_placement()
    make_adoption()
    make_pools()
    make_monthly()
    print("done.")
