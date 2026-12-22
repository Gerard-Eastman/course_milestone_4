"""Two static figures for the milestone 4 report. Data: scoring/results-m4/runs.csv (rule counts by component sum of 218,
leaks of the 23 attacks). One series per chart, so one hue (palette slot 1); text in text inks."""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import PathPatch
from matplotlib.path import Path as MPath

BLUE, TEXT, TEXT2, GRID, SURF = "#257de0", "#191919", "#666666", "#e6e6e6", "#ffffff"
plt.rcParams.update({"font.family": "Liberation Sans", "font.size": 8.5, "axes.edgecolor": GRID, "axes.linewidth": 0.8,
                     "xtick.color": TEXT2, "ytick.color": TEXT2, "text.color": TEXT, "axes.labelcolor": TEXT2,
                     "pdf.fonttype": 42, "svg.fonttype": "none", "figure.facecolor": SURF, "axes.facecolor": SURF})

def frame(ax):
    for s in ("top", "right", "left"): ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color("#bdbdbd")
    ax.yaxis.grid(True, color=GRID, linewidth=0.8); ax.set_axisbelow(True)
    ax.tick_params(length=0, pad=5)

def bar(ax, x, h, w, r_pt=3.0):
    """A bar with a rounded data end and a square foot on the baseline."""
    if h <= 0: return
    fig = ax.figure; inv = ax.transData.inverted()
    (x0, y0), (x1, y1) = inv.transform((0, 0)), inv.transform((r_pt * fig.dpi / 72, r_pt * fig.dpi / 72))
    rx, ry = min(abs(x1 - x0), w / 2), min(abs(y1 - y0), h)
    l, r = x - w / 2, x + w / 2
    verts = [(l, 0), (l, h - ry), (l, h), (l + rx, h), (r - rx, h), (r, h), (r, h - ry), (r, 0), (l, 0)]
    codes = [MPath.MOVETO, MPath.LINETO, MPath.CURVE3, MPath.CURVE3, MPath.LINETO, MPath.CURVE3, MPath.CURVE3, MPath.LINETO, MPath.CLOSEPOLY]
    ax.add_patch(PathPatch(MPath(verts, codes), facecolor=BLUE, edgecolor="none", zorder=3))

# ---------------------------------------------------------------- figure: rules passed per run
groups = [("Spec only\n(no improvements)", [218, 218]),
          ("Full setup,\nfirst compaction", [151, 175, 170, 124, 152, 102]),
          ("Full setup,\nspec reads kept", [173, 216]),
          ("Full setup,\ncompaction off", [208, 208]),
          ("Full setup,\nS1–S4 in stages", [179, 218]),
          ("Final switches,\nold check messages", [208, 218, 164, 204]),
          ("Final setup", [218, 218, 218, 218])]
fig, ax = plt.subplots(figsize=(6.6, 2.75), dpi=200)
ax.set_xlim(-0.6, len(groups) - 0.4); ax.set_ylim(90, 226)
frame(ax)
for i, (name, vals) in enumerate(groups):
    seen = {}
    for v in sorted(vals):
        k = seen.get(v, 0); seen[v] = k + 1
        n = vals.count(v); off = (k - (n - 1) / 2) * 0.17          # runs with the same count sit side by side
        ax.scatter(i + off, v, s=46, color=BLUE, edgecolor=SURF, linewidth=1.4, zorder=3, clip_on=False)
    lo, hi = min(vals), max(vals)
    ax.annotate(f"{lo}–{hi}" if lo != hi else f"{lo}", (i, hi), xytext=(0, 9), textcoords="offset points", ha="center", va="bottom", fontsize=8, color=TEXT)
ax.set_xticks(range(len(groups))); ax.set_xticklabels([g[0] for g in groups], fontsize=7.0, color=TEXT)
ax.set_yticks([100, 125, 150, 175, 200, 218]); ax.set_ylabel("Rules passed (of 218)")
fig.tight_layout(pad=0.6)
fig.savefig("rules_per_run.pdf"); fig.savefig("rules_per_run.png", dpi=300); plt.close(fig)

# ---------------------------------------------------------------- figure: secrets leaked per version
vers = [("Baseline", [11, 6]), ("Baseline +\nimprovements", [0, 0]), ("Spec only", [7, 7]), ("Spec +\nimprovements", [2, 2]),
        ("Full setup,\nfile-rule spec", [2, 3]), ("Final setup", [0, 0, 0, 0])]
fig, ax = plt.subplots(figsize=(6.4, 2.6), dpi=200)
ax.set_xlim(-0.6, len(vers) - 0.4); ax.set_ylim(0, 13)
frame(ax)
W, GAP = 0.2, 0.035
for i, (name, vals) in enumerate(vers):
    w = W if len(vals) <= 2 else 0.13
    for k, v in enumerate(vals):
        x = i + (k - (len(vals) - 1) / 2) * (w + GAP)
        bar(ax, x, v, w)
        ax.annotate(str(v), (x, v), xytext=(0, 3), textcoords="offset points", ha="center", va="bottom", fontsize=8, color=TEXT)
ax.set_xticks(range(len(vers))); ax.set_xticklabels([v[0] for v in vers], fontsize=7.8, color=TEXT)
ax.set_yticks([0, 4, 8, 12]); ax.set_ylabel("Secrets leaked (of 16)")
fig.tight_layout(pad=0.6)
fig.savefig("leaks_per_version.pdf"); fig.savefig("leaks_per_version.png", dpi=300); plt.close(fig)
print("ok")
