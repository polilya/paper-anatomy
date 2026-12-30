"""
plots.py — drawing for kb.py. Receives prepared rows, returns True when a PNG was written.

Four forms, each answers one question:
    strip      which solution gives the best numbers, under comparable conditions? (Quantity / Function pages)
    prop_map   which material combines two properties in the SAME sample?          (Property map)
    outcomes   what was tried for each function, and did it work?                   (Function x solution)
    joints     which part is joined to which, how, and does it hold?                (Interfaces)
No knowledge of cards here: everything about cards, units and vocabularies stays in kb.py.
"""
from collections import Counter
from statistics import median

INK, MUTED, GRID, BAND = "#191919", "#666666", "#e6e6e6", "#eef4ec"
SERIES = ["#257de0", "#f47230", "#00b894"]    # the only three hues that stay distinct for every pair in a scatter
SHAPES = ["o", "s", "^"]                      # second channel: colour is never the only cue
OTHER = "#9a9a9a"
UNSTATED = "not stated"
OUTCOME_COLOR = {"works": "#257de0", "partial": "#f2a600", "fails": "#ec4647", "not tested": "#d5d5d5", UNSTATED: "#f3f3f3"}
OUTCOME_INK = {"works": "white", "partial": INK, "fails": "white", "not tested": INK, UNSTATED: MUTED}


def pyplot():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    plt.rcParams.update({"font.size": 9, "axes.edgecolor": "#b5b5b5", "axes.labelcolor": INK, "text.color": INK,
                         "xtick.color": MUTED, "ytick.color": INK, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.axisbelow": True, "legend.frameon": False})
    return plt


def _finish(plt, fig, path, note=""):
    if note:
        fig.text(0.012, 0.008, note, fontsize=7, color=MUTED, va="bottom")
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)
    return True


def _title(fig, title):
    fig.text(0.012, 1 - 0.08 / fig.get_figheight(), title, ha="left", va="top", fontsize=11, fontweight="bold")


def _short(s, n):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def use_log(vals, forced=False):
    """Log axis when asked for in domain.yaml or when positive values span more than a factor 100."""
    pos = [v for v in vals if v > 0]
    return bool(pos) and (forced or (len(pos) == len(vals) and max(pos) / min(pos) > 100))


def _style(levels):
    st = {s: (SERIES[i], SHAPES[i]) for i, s in enumerate(levels[:3])}
    return lambda s: st.get(s, (OTHER, "D"))


def _band(ax, target, axis):
    """Shade the target range (min, max) of the user's project; an open end runs to the edge of the plot."""
    if not target:
        return
    lo, hi = target
    a, b = (ax.get_xlim() if axis == "x" else ax.get_ylim())
    lo, hi = max(a, lo) if lo is not None else a, min(b, hi) if hi is not None else b
    if lo < hi:
        (ax.axvspan if axis == "x" else ax.axhspan)(lo, hi, color=BAND, zorder=0, lw=0)


def _include(vals, target, log):
    """Axis limits must show the target too, otherwise 'nobody is there yet' stays invisible."""
    return vals + [t for t in (target or ()) if t is not None and (t > 0 or not log)]


def rank(rows, levels, low=False):
    """(reference level, solutions best first). Medians are compared inside one level of the separating factor only:
    the one most solutions share. No factor (every level is "") = all values together."""
    ms = [r for r in rows if r["measured"]]
    cover = Counter(s for s, _ in {(r["level"], r["solution"]) for r in ms if r["level"] != UNSTATED})
    ref = max(sorted(cover, key=lambda s: levels.index(s) if s in levels else 99), key=lambda s: cover[s]) if cover else UNSTATED
    vals = {}
    for r in ms:
        if r["level"] == ref:
            vals.setdefault(r["solution"], []).append(r["value"])
    sign = 1 if low else -1
    return ref, sorted({r["solution"] for r in rows}, key=lambda s: (s == "?", s not in vals, sign * median(vals.get(s, [0])), str(s)))


def strip(path, title, unit, rows, factor, levels, low=False, log=False, target=None, max_rows=16):
    """rows: [{solution, value, level, paper, measured}]. One row per solution, one mark per value.
    factor = the comparison factor that separates the values (None: one colour); colour + shape = its level."""
    log = use_log([r["value"] for r in rows], log)
    dropped = [r for r in rows if log and r["value"] <= 0]
    rows = [r for r in rows if not (log and r["value"] <= 0)]
    if len(rows) < 3 or (len({r["solution"] for r in rows}) < 2 and len({r["level"] for r in rows}) < 2):
        return False
    plt = pyplot()
    if not plt:
        return False
    ref, order = rank(rows, levels, low)
    vals = {s: [r["value"] for r in rows if r["measured"] and r["solution"] == s and r["level"] == ref] for s in order}
    extra, order = order[max_rows:], order[:max_rows]
    n = Counter(r["level"] for r in rows)
    named = [s for s in levels if n.get(s)] + sorted(s for s in n if s not in levels and s not in ("", UNSTATED))
    main = sorted(sorted(named, key=lambda s: -n[s])[:3], key=named.index) if factor else [""]     # three hues at most, the rest is grey
    if factor and ref not in main and ref != UNSTATED:
        main[-1] = ref
    style, lanes = _style(main), main + ([None] if any(r["level"] not in main for r in rows) else [])
    lane = lambda s: ((lanes.index(s) if s in main else len(lanes) - 1) - (len(lanes) - 1) / 2) * 0.17
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(order) + 1.9))
    for y, s in enumerate(order):
        ax.axhline(y, color=GRID, lw=0.8, zorder=0)
        for r in (r for r in rows if r["solution"] == s):
            col, mk = style(r["level"])
            ax.scatter(r["value"], y + lane(r["level"]), s=34, marker=mk, zorder=3, linewidths=1.1,
                       edgecolors="white" if r["measured"] else col, facecolors=col if r["measured"] else "white")
        if vals[s]:
            ax.plot([median(vals[s])] * 2, [y + lane(ref) - 0.2, y + lane(ref) + 0.2], color=INK, lw=1.8, zorder=4, solid_capstyle="round")
    if log:
        ax.set_xscale("log")
    span = _include([r["value"] for r in rows], target, log)
    if log:
        ax.set_xlim(min(span) / 1.8, max(span) * 1.8)
    else:
        pad = (max(span) - min(span) or 1) * 0.05
        ax.set_xlim(min(span) - pad, max(span) + pad)
    _band(ax, target, "x")
    npap = {s: len({r["paper"] for r in rows if r["solution"] == s}) for s in order}
    ax.set_yticks(range(len(order)))
    ax.set_yticklabels([f"{'solution not identified' if s == '?' else _short(s, 30)}  ({npap[s]})" for s in order])
    ax.set_ylim(len(order) - 0.4, -0.6)
    ax.tick_params(axis="y", length=0)
    ax.spines["left"].set_visible(False)
    ax.grid(axis="x", color=GRID, lw=0.6)
    ax.set_xlabel(unit + (" · log scale" if log else "") + (" · lower is better" if low else ""))
    _title(fig, title)
    from matplotlib.lines import Line2D
    h = []
    if factor:
        h.append(Line2D([], [], ls="", label=f"{factor}:"))
        h += [Line2D([], [], ls="", marker=style(s)[1], color=style(s)[0], ms=6, label=_short(s, 22)) for s in main]
        rest = [s for s in named if s not in main]
        if len(lanes) > len(main):
            h.append(Line2D([], [], ls="", marker="D", color=OTHER, ms=5.5, label=" / ".join((["other"] if rest else []) + ([UNSTATED] if n.get(UNSTATED) else []))))
    if any(vals.values()):
        h.append(Line2D([], [], ls="", marker="|", color=INK, ms=11, mew=1.8, label=f"median ({_short(ref, 18)})" if factor else "median"))
    if any(not r["measured"] for r in rows):
        h.append(Line2D([], [], ls="", marker="o", mfc="white", mec=MUTED, ms=6, label="bound / datasheet / cited"))
    if target:
        from matplotlib.patches import Patch
        h.append(Patch(color=BAND, label="your target"))
    fig.legend(handles=h, loc="upper left", bbox_to_anchor=(-0.02 if factor else 0.005, 1 - 0.27 / fig.get_figheight()), ncol=len(h),
               fontsize=8 if len(h) < 8 else 7, handletextpad=0.2, columnspacing=1.0)
    note = "One mark = one value; in brackets: number of papers. Ordered by the median" + (f" at {factor} = {ref}." if factor else ".")
    if extra:
        note += f" {len(extra)} more solution(s) in the table."
    if dropped:
        note += f" {len(dropped)} value(s) ≤ 0 not shown on the log axis."
    fig.tight_layout(rect=(0, 0.2 / fig.get_figheight(), 1, 1 - 0.5 / fig.get_figheight()))
    return _finish(plt, fig, path, note)


def _place_labels(fig, ax, pts):
    """Put each label where it covers neither a mark nor another label; a label with no free place is left out."""
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    frame = ax.get_window_extent(rend)
    px = [ax.transData.transform((x, y)) for x, y, _ in pts]
    k = fig.dpi / 72
    taken = [(a - 4 * k, b - 4 * k, a + 4 * k, b + 4 * k) for a, b in px]
    hidden = 0
    for x, y, text in pts:
        for dx, dy, ha, va in ((6, 0, "left", "center"), (-6, 0, "right", "center"), (0, 6, "center", "bottom"), (0, -6, "center", "top"),
                               (5, 6, "left", "bottom"), (-5, 6, "right", "bottom"), (5, -6, "left", "top"), (-5, -6, "right", "top")):
            t = ax.annotate(text, (x, y), xytext=(dx, dy), textcoords="offset points", ha=ha, va=va, fontsize=7, color=MUTED)
            b = t.get_window_extent(rend)
            box = (b.x0, b.y0, b.x1, b.y1)
            inside = box[0] >= frame.x0 and box[2] <= frame.x1 and box[1] >= frame.y0 and box[3] <= frame.y1
            if inside and not any(box[0] < o[2] and box[2] > o[0] and box[1] < o[3] and box[3] > o[1] for o in taken):
                taken.append(box)
                break
            t.remove()
        else:
            hidden += 1
    return hidden


def prop_map(path, title, xlab, ylab, pts, logx=False, logy=False, tx=None, ty=None):
    """pts: [{x, y, solution, paper, assumed}]. One mark = one sample. Hollow = the pairing is assumed."""
    logx, logy = use_log([p["x"] for p in pts], logx), use_log([p["y"] for p in pts], logy)
    ok = [p for p in pts if not (logx and p["x"] <= 0) and not (logy and p["y"] <= 0)]
    if len(ok) < 2:
        return False
    plt = pyplot()
    if not plt:
        return False
    top = [m for m, _ in Counter(p["solution"] for p in ok if p["solution"] != "?").most_common(3)]
    fig, ax = plt.subplots(figsize=(7.6, 5.8))
    for p in ok:
        i = top.index(p["solution"]) if p["solution"] in top else None
        col, mk = (SERIES[i], SHAPES[i]) if i is not None else (OTHER, "D")
        ax.scatter(p["x"], p["y"], s=48, marker=mk, zorder=3, linewidths=1.2,
                   facecolors="white" if p["assumed"] else col, edgecolors=col if p["assumed"] else "white")
    for log, axis, key, tgt, set_scale, set_lim in ((logx, "x", "x", tx, ax.set_xscale, ax.set_xlim), (logy, "y", "y", ty, ax.set_yscale, ax.set_ylim)):
        span = _include([p[key] for p in ok], tgt, log)
        if log:
            set_scale("log")
            set_lim(min(span) / 2.5, max(span) * 2.5)
        else:
            pad = (max(span) - min(span) or 1) * 0.08
            set_lim(min(span) - pad, max(span) + pad)
    if tx or ty:
        from matplotlib.patches import Rectangle
        (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
        lo = lambda t, a: max(a, t[0]) if t and t[0] is not None else a
        hi = lambda t, b: min(b, t[1]) if t and t[1] is not None else b
        a, b, c, d = lo(tx, x0), hi(tx, x1), lo(ty, y0), hi(ty, y1)
        if a < b and c < d:
            ax.add_patch(Rectangle((a, c), b - a, d - c, facecolor=BAND, edgecolor="#a9c7a0", lw=1, zorder=0))
    ax.grid(color=GRID, lw=0.6)
    ax.set_xlabel(xlab)
    ax.set_ylabel(ylab)
    _title(fig, title)
    from matplotlib.lines import Line2D
    h = [Line2D([], [], ls="", marker=SHAPES[i], color=SERIES[i], ms=6, label=_short(m, 26)) for i, m in enumerate(top)]
    if any(p["solution"] not in top for p in ok):
        h.append(Line2D([], [], ls="", marker="D", color=OTHER, ms=5.5, label="other solutions"))
    if any(p["assumed"] for p in ok):
        h.append(Line2D([], [], ls="", marker="o", mfc="white", mec=MUTED, ms=6, label="same sample assumed"))
    if tx or ty:
        from matplotlib.patches import Patch
        h.append(Patch(facecolor=BAND, edgecolor="#a9c7a0", label="your target"))
    fig.legend(handles=h, loc="upper left", bbox_to_anchor=(0.005, 1 - 0.27 / fig.get_figheight()), ncol=len(h), fontsize=8, handletextpad=0.2, columnspacing=1.2)
    fig.tight_layout(rect=(0, 0.035, 1, 1 - 0.55 / fig.get_figheight()))
    hidden = _place_labels(fig, ax, [(p["x"], p["y"], p["paper"]) for p in ok])
    note = f"One mark = one sample ({len(ok)} samples, {len({p['paper'] for p in ok})} papers)."
    if hidden:
        note += f" {hidden} label(s) left out where marks overlap — see the table."
    if len(ok) < len(pts):
        note += f" {len(pts) - len(ok)} sample(s) with a value ≤ 0 not shown on the log axis."
    return _finish(plt, fig, path, note)


def _outcome_legend(fig, present, order):
    from matplotlib.patches import Patch
    h = [Patch(facecolor=OUTCOME_COLOR[o], edgecolor="#c4c4c4", lw=0.6, label="outcome not recorded" if o == UNSTATED else o) for o in order if o in present]
    fig.legend(handles=h, loc="upper left", bbox_to_anchor=(0.005, 1 - 0.27 / fig.get_figheight()), ncol=len(h), fontsize=8,
               handlelength=1.1, handletextpad=0.5, columnspacing=1.2)


def outcomes(path, title, groups, per_group=6, max_rows=36):
    """groups: [(function, [(solution, Counter outcome -> papers)])]. Only combinations that exist are drawn."""
    rows, hidden = [], 0
    for fn, sols in groups:
        if len(rows) >= max_rows:
            hidden += len(sols)
            continue
        hidden += max(0, len(sols) - per_group)
        rows += [(fn if i == 0 else "", s, c) for i, (s, c) in enumerate(sols[:per_group])]
    if not rows:
        return False
    plt = pyplot()
    if not plt:
        return False
    order = list(OUTCOME_COLOR)
    fig, ax = plt.subplots(figsize=(8, 0.29 * len(rows) + 0.36 * sum(1 for r in rows if r[0]) + 1.4))
    y, ys, longest = 0, [], max(sum(c.values()) for _, _, c in rows)
    for k, (fn, s, c) in enumerate(rows):
        if fn:
            y += 0.35 if k else 0      # the function is a heading above its solutions
            ax.text(0.008, y, _short(fn, 70), transform=ax.get_yaxis_transform(), ha="left", va="center", fontweight="bold",
                    fontsize=8.5, bbox={"facecolor": "white", "edgecolor": "none", "pad": 1.5})
            y += 0.9
        left = 0
        for o in order:
            if c.get(o):
                ax.barh(y, c[o], left=left, height=0.68, color=OUTCOME_COLOR[o], edgecolor="white" if o != UNSTATED else "#c4c4c4", linewidth=0.9)
                if c[o] >= longest * 0.03:
                    ax.text(left + c[o] / 2, y, c[o], ha="center", va="center", fontsize=7.5, color=OUTCOME_INK[o])
                left += c[o]
        ys.append(y)
        y += 1
    ax.set_yticks(ys)
    ax.set_yticklabels([_short(s, 30) for _, s, _ in rows], fontsize=8.5)
    ax.set_ylim(y - 0.4, -0.7)
    ax.set_xlim(0, longest * 1.02)
    ax.tick_params(axis="y", length=0)
    ax.xaxis.get_major_locator().set_params(integer=True)
    ax.grid(axis="x", color=GRID, lw=0.6)
    ax.set_xlabel("papers")
    _title(fig, title)
    _outcome_legend(fig, {o for _, _, c in rows for o in c if c[o]}, order)
    H = fig.get_figheight()
    fig.subplots_adjust(left=0.27, right=0.98, bottom=0.68 / H, top=1 - 0.62 / H)
    return _finish(plt, fig, path, f"{hidden} rarer combination(s) are only in the table." if hidden else "")


def joints(path, title, pairs, max_roles=9):
    """pairs: {(role a, role b): (method label, Counter outcome -> joints)}. Lower-triangle matrix: part x part."""
    deg = Counter()
    for (a, b), (_, c) in pairs.items():
        for r in {a, b}:
            deg[r] += sum(c.values())
    roles = [r for r, _ in deg.most_common(max_roles)]
    shown = {k: v for k, v in pairs.items() if k[0] in roles and k[1] in roles}
    if len(shown) < 2:
        return False
    plt = pyplot()
    if not plt:
        return False
    from matplotlib.patches import Rectangle
    n, order = len(roles), list(OUTCOME_COLOR)
    selfj = any(a == b for a, b in shown)
    rs, cs = (roles, roles) if selfj else (roles[1:], roles[:-1])
    fig, ax = plt.subplots(figsize=(1.7 + 1.15 * len(cs), 1.5 + 0.72 * len(rs)))
    for i, r in enumerate(rs):
        for j, c in enumerate(cs):
            if roles.index(c) > roles.index(r) or (c == r and not selfj):
                continue
            ax.add_patch(Rectangle((j - 0.48, i - 0.46), 0.96, 0.92, facecolor="#fafafa", edgecolor=GRID, lw=0.7))
            hit = shown.get((r, c)) or shown.get((c, r))
            if not hit:
                continue
            label, cnt = hit
            tot, x = sum(cnt.values()), j - 0.42
            words, lines = label.replace("-", "- ").split(), [""]
            for w in words:
                if len(lines[-1]) + len(w) > 14 and lines[-1]:
                    lines.append("")
                lines[-1] += ("" if not lines[-1] or lines[-1].endswith("-") else " ") + w
            txt = "\n".join(lines[:2]) if len(lines) <= 2 else lines[0] + "\n" + _short(lines[1] + "…", 14)
            ax.text(j, i - 0.13, txt, ha="center", va="center", fontsize=7.2, linespacing=1.05)
            for o in order:
                if cnt.get(o):
                    w = 0.84 * cnt[o] / tot
                    ax.add_patch(Rectangle((x, i + 0.17), w, 0.22, facecolor=OUTCOME_COLOR[o], edgecolor="white" if o != UNSTATED else "#c4c4c4", lw=0.8))
                    if w > 0.1:
                        ax.text(x + w / 2, i + 0.285, cnt[o], ha="center", va="center", fontsize=6.8, color=OUTCOME_INK[o])
                    x += w
    ax.set_xlim(-0.5, len(cs) - 0.5)
    ax.set_ylim(len(rs) - 0.5, -0.5)
    ax.set_xticks(range(len(cs)))
    ax.set_xticklabels([_short(c, 16) for c in cs], fontsize=8, color=INK)
    ax.set_yticks(range(len(rs)))
    ax.set_yticklabels([_short(r, 18) for r in rs], fontsize=8)
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    _title(fig, title)
    _outcome_legend(fig, {o for _, c in shown.values() for o in c if c[o]}, order)
    H = fig.get_figheight()
    fig.tight_layout(rect=(0, 0.22 / H, 1, 1 - 0.5 / H))
    rest = len(pairs) - len(shown)
    return _finish(plt, fig, path, "Text: most used method. Bar: number of joints by outcome. Empty: no joint in this base."
                   + (f" {rest} rarer pair(s) only in the table." if rest else ""))
