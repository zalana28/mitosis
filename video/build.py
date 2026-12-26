#!/usr/bin/env python3
"""Builds the MITOSIS hackathon video as a HyperFrames project.

One storyboard, sixteen scenes. Every number on screen comes from `evidence/` or from a
real log; the screenshots are the dashboard's own FUSION tabs; the live scene is a real
recording of the dashboard driving the lab. Narration is generated scene by scene with a
local TTS model; the scenes are timed from the measured length of each narration file.

    python3 build.py            # writes index.html + compositions/*.html, copies assets

Assets are copied from MITOSIS_VIDEO_SRC (default /tmp/mitosis-vo):
  assets/tab-*.png  dashboard tabs at 2x     vo/*.wav  narration     live-b.mp4  live recording

Layout: a header band (y 38-170), a clipped viewport for the screenshot (y 190-950) and
one lower-third caption line at a time. The camera inside the viewport is a chain of
explicit fromTo tweens (no callback, no clock), each one followed by a slow push so no
shot is ever frozen for long.
"""
from __future__ import annotations

import html
import json
import os
import pathlib
import shutil
import subprocess

HERE = pathlib.Path(__file__).resolve().parent
SRC = pathlib.Path(os.environ.get("MITOSIS_VIDEO_SRC", "/tmp/mitosis-vo"))
ASSETS = HERE / "assets"
COMP = HERE / "compositions"
W, H = 1920, 1080
CROP = 132                                            # panel head above the tab row, in CSS px
LEAD, TAIL = 0.15, 0.4                                # silence before and after each narration
BASE = "#05060a"

# Screenshot pixel sizes (2x renders of an 1180 px panel).
IMG = {"tab-precog.png": (2360, 1362), "tab-meiosis.png": (2360, 1742), "tab-bft.png": (2360, 1300),
       "tab-sentinel.png": (2360, 2396), "tab-genetic.png": (2360, 2164)}


def e(text: str) -> str:
    return html.escape(str(text), quote=True)


def css(rect, w=0, h=0):
    """Panel CSS px rect -> image px rect below the cropped head."""
    x, y, rw, rh = list(rect) + [w, w, h, h][len(rect):]
    return (x * 2, (y - CROP) * 2, rw * 2, rh * 2)


class Scene:
    def __init__(self, sid: str, speech: float, tail: float = TAIL) -> None:
        self.sid, self.dur = sid, round(LEAD + speech + tail, 3)
        self.parts: list[str] = []
        self.js: list[str] = []
        self.n = 0

    def clip(self, inner: str, attrs: str = "") -> None:
        """A timed box. The box itself is never animated; what moves lives inside it."""
        self.n += 1
        self.parts.append(f'<div id="{self.sid}-k{self.n}" class="clip" data-start="0" data-duration="{self.dur}" {attrs}>{inner}</div>')

    def anim(self, inner_id: str, style: str, content: str) -> None:
        """A static timed box around the element a tween moves, so the clip itself is never animated."""
        self.clip(f'<div id="{self.sid}-{inner_id}" style="{style}">{content}</div>')

    def render(self, body_extra: str = "", style_extra: str = "") -> str:
        head = "".join(self.parts)
        return f"""<template>
  <style>
    #root {{ position:absolute; inset:0; color:#e9edf6; font-family:Inter,sans-serif; overflow:hidden; }}
    {style_extra}
  </style>
  <div id="root" data-composition-id="{self.sid}" data-width="{W}" data-height="{H}">
{head}
{body_extra}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    {''.join(self.js)}
    window.__timelines["{self.sid}"] = tl;
  </script>
</template>
"""


def header(s: Scene, kicker: str, title: str, hero: str) -> None:
    s.clip(f'<div style="position:absolute;left:96px;top:38px;font-family:\'JetBrains Mono\',monospace;font-weight:700;font-size:30px;letter-spacing:.05em;color:#b9ff66;text-transform:uppercase;white-space:nowrap">{e(kicker)}</div>')
    s.clip(f'<div style="position:absolute;left:96px;top:80px;font-weight:900;font-size:56px;letter-spacing:-.02em;color:#fff;line-height:1.05;white-space:nowrap">{e(title)}</div>')
    if hero:
        hero = e(hero).replace("\n", "<br>")
        s.clip(f'<div style="position:absolute;right:96px;top:80px;max-width:640px;font-family:\'JetBrains Mono\',monospace;font-weight:700;font-size:38px;color:#b9ff66;text-align:right;line-height:1.15">{hero}</div>')


def captions(s: Scene, caps: list) -> None:
    """caps: [{t, text}] — one lower-third line at a time, each landing on its anchor word."""
    for i, cap in enumerate(caps):
        sid, t, text, n = s.sid, cap["t"], cap["text"], f"cap{i + 1}"
        end = (caps[i + 1]["t"] - 0.12) if i + 1 < len(caps) else None
        s.clip(f'<div style="position:absolute;left:96px;bottom:36px"><div id="{sid}-{n}" style="display:inline-block;opacity:0;font-size:44px;font-weight:700;line-height:1.2;white-space:nowrap;padding:18px 30px;background:rgba(11,14,22,.96);'
               f'border-left:6px solid #b9ff66;border-radius:14px">{e(text)}</div></div>', attrs='data-track-kind="captions"')
        s.js.append(f'tl.fromTo("#{sid}-{n}",{{opacity:0,y:16}},{{opacity:1,y:0,duration:0.3,ease:"power3.out"}},{t});')
        if end:
            s.js.append(f'tl.to("#{sid}-{n}",{{opacity:0,duration:0.18}},{round(end, 2)});')


# --------------------------------------------------------------------------- product screenshots
VIEW = (96, 190, 1728, 760)                                         # x, y, w, h of the screenshot viewport


def clamp(st, size):
    """Keep the frame covering the viewport: never a gap at an edge."""
    sc, X, Y = st
    w, h = size
    X = min(VIEW[0], max(VIEW[0] + VIEW[2] - w * sc, X)) if w * sc >= VIEW[2] else VIEW[0] + (VIEW[2] - w * sc) / 2
    Y = min(VIEW[1], max(VIEW[1] + VIEW[3] - h * sc, Y)) if h * sc >= VIEW[3] else VIEW[1] + (VIEW[3] - h * sc) / 2
    return sc, X, Y


def cam_state(rect, size):
    """(scale, x, y) that frames a focus rect in image px (None = the whole panel)."""
    w, h = size
    b = min(VIEW[2] / w, VIEW[3] / h)
    if rect is None:
        return clamp((b, VIEW[0], VIEW[1] + (VIEW[3] - h * b) / 2), size)
    x, y, rw, rh = rect
    sc = max(b, min(1.6, (VIEW[2] - 16) / rw, (VIEW[3] - 16) / rh))
    cx, cy = VIEW[0] + VIEW[2] / 2, VIEW[1] + VIEW[3] / 2
    return clamp((sc, cx - (x + rw / 2) * sc, cy - (y + rh / 2) * sc), size)


def drift(st, size, rect):
    """A slow push so a shot never sits still: zoom only as far as the focused rect keeps its margin,
    and slide along any slack it has instead of cropping it."""
    sc, X, Y = st
    dx = dy = 0.0
    k = 1.05
    if rect is not None:
        # rect: image px the camera was framed on; rect*sc is what is visible around it on screen
        rw, rh = css(rect)[2], css(rect)[3]
        k = max(1.0, min(k, (VIEW[2] - 16) / (rw * sc), (VIEW[3] - 16) / (rh * sc)))
        dx = min(60.0, max(0.0, (VIEW[2] - 16 - rw * sc) / 2))
        dy = min(90.0, max(0.0, (VIEW[3] - 16 - rh * sc) / 2))
    cx, cy = VIEW[0] + VIEW[2] / 2, VIEW[1] + VIEW[3] / 2
    return clamp((sc * k, cx - (cx - X) * k - dx, cy - (cy - Y) * k + dy), size)


def shot(sid: str, speech: float, d: dict) -> Scene:
    """A real dashboard tab, framed by a camera that pushes to what the narration names."""
    img = d["img"]
    iw, ih = IMG[img]
    size = (iw, ih - CROP * 2)
    s = Scene(sid, speech)
    header(s, d["kicker"], d["title"], d.get("hero", ""))
    layers = [f'<div data-layout-allow-overflow style="position:absolute;inset:0;overflow:hidden;border-radius:26px;background:#0b0e16;box-shadow:0 30px 80px rgba(0,0,0,.55)">'
              f'<img id="{sid}-shot" class="clip" data-layout-allow-overflow data-start="0" data-duration="{s.dur}" src="assets/{img}" alt="" '
              f'style="position:absolute;left:0;top:-{CROP * 2}px;width:{iw}px;height:auto;display:block"></div>']
    # wipes: a region kept dark until its beat, then lit up left->right or top->bottom
    for k, wp in enumerate(d.get("wipes", [])):
        x, y, rw, rh = css(wp["rect"])
        n = f"wipe{k + 1}"
        a, b = "inset(0px 0px 0px 0px)", (f"inset(0px 0px 0px {rw}px)" if wp.get("dir", "x") == "x" else f"inset(0px 0px {rh}px 0px)")
        s.anim(n, f"position:absolute;left:{x}px;top:{y}px;width:{rw}px;height:{rh}px;background:rgba(5,6,10,.82);border-radius:12px;clip-path:{a}", "")
        s.parts[-1] = s.parts[-1].replace(f'id="{sid}-{n}"', f'id="{sid}-{n}" data-layout-allow-overflow')
        s.js.append(f'tl.fromTo("#{sid}-{n}",{{clipPath:"{a}"}},{{clipPath:"{b}",duration:{wp.get("dur", 1.6)},ease:"power1.inOut",immediateRender:false}},{wp["t"]});')
    layers.append(highlights(s, d.get("caps", [])))
    s.clip(f'<div style="position:absolute;left:{VIEW[0]}px;top:{VIEW[1]}px;width:{VIEW[2]}px;height:{VIEW[3]}px;overflow:hidden;border-radius:26px">'
           f'<div id="{sid}-cam" data-layout-allow-overflow style="position:absolute;left:0;top:0;width:{iw}px;height:{size[1]}px;transform-origin:0 0">'
           + "".join(layers) + "</div></div>")
    # camera: start framing, a move before each cue that asks for one, a slow push in between
    moves = [(0.0, d.get("start"))] + [(c["t"], c["cam"]) for c in d.get("caps", []) if "cam" in c]
    rel = lambda st: (st[0], st[1] - VIEW[0], st[2] - VIEW[1])  # noqa: E731  (viewport-relative)
    cur = None
    for i, (t, rect) in enumerate(moves):
        st = cam_state(None if rect is None else css(rect), size)
        sc, X, Y = rel(st)
        t0 = 0.0 if i == 0 else max(0.0, t - 0.9)
        dur = 0.01 if i == 0 else 1.3
        fs, fx, fy = cur or (sc, X, Y)
        s.js.append(f'tl.fromTo("#{sid}-cam",{{scale:{fs:.4f},x:{fx:.1f},y:{fy:.1f}}},{{scale:{sc:.4f},x:{X:.1f},y:{Y:.1f},'
                    f'duration:{dur},ease:"power3.inOut",immediateRender:{"true" if i == 0 else "false"}}},{t0:.2f});')
        cur = (sc, X, Y)
        gap_start, gap_end = t0 + dur + 0.2, (moves[i + 1][0] - 0.9) if i + 1 < len(moves) else s.dur
        if gap_end - gap_start > 1.0:
            sc2, X2, Y2 = rel(drift(st, size, rect))
            s.js.append(f'tl.fromTo("#{sid}-cam",{{scale:{sc:.4f},x:{X:.1f},y:{Y:.1f}}},{{scale:{sc2:.4f},x:{X2:.1f},y:{Y2:.1f},'
                        f'duration:{gap_end - gap_start:.2f},ease:"none",immediateRender:false}},{gap_start:.2f});')
            cur = (sc2, X2, Y2)
    captions(s, d.get("caps", []))
    return s


def highlights(s: Scene, caps: list) -> str:
    """Lime outlines on the exact rows a caption talks about (in image px, so they travel with the camera)."""
    out = []
    for i, cap in enumerate(caps):
        rects = cap.get("rects") or ([cap["rect"]] if cap.get("rect") else [])
        for j, r in enumerate(rects):
            x, y, rw, rh = css(r)
            pad = 6
            n = f"hl{i + 1}{'abcdef'[j]}"
            out.append(f'<div id="{s.sid}-{n}-box" class="clip" data-start="0" data-duration="{s.dur}" data-layout-allow-overflow>'
                       f'<div id="{s.sid}-{n}" style="position:absolute;left:{x - pad}px;top:{y - pad}px;width:{rw + 2 * pad}px;height:{rh + 2 * pad}px;'
                       f'border:3px solid #b9ff66;border-radius:12px;background:rgba(185,255,102,.07);opacity:0"></div></div>')
            end = (caps[i + 1]["t"] - 0.12) if i + 1 < len(caps) else None
            s.js.append(f'tl.fromTo("#{s.sid}-{n}",{{opacity:0,scale:1.04}},{{opacity:1,scale:1,duration:0.35,ease:"power3.out",immediateRender:false}},{cap["t"]});')
            if end:
                s.js.append(f'tl.to("#{s.sid}-{n}",{{opacity:0,duration:0.18}},{round(end, 2)});')
    return "".join(out)


# --------------------------------------------------------------------------- the storyboard
def storyboard(dur: dict[str, float]) -> list[Scene]:
    S: list[str] = []
    row = lambda x, y, w=1140, h=27: (x, y, w, h)  # noqa: E731

    # 1 — title
    s = Scene("s01", dur["s01"])
    s.anim("logo", f"position:absolute;left:200px;top:250px;width:260px;height:260px;opacity:0;transform-origin:50% 50%", logo(0, 0, 260))
    s.clip('<div style="position:absolute;left:520px;top:262px;font-weight:900;font-size:150px;letter-spacing:-.04em;color:#fff;line-height:1;white-space:nowrap">MITOSIS</div>')
    s.anim("sub", "position:absolute;left:528px;top:436px;font-family:'JetBrains Mono',monospace;font-weight:700;font-size:36px;color:#b9ff66;letter-spacing:.02em;opacity:0;white-space:nowrap",
           "git and speculative futures for running machines")
    s.anim("l1", "position:absolute;left:204px;top:640px;font-size:58px;font-weight:700;line-height:1.2;opacity:0;white-space:nowrap",
           'A Virtax <span style="color:#b9ff66">Point</span> is a snapshot of a whole running machine —')
    s.anim("l2", "position:absolute;left:204px;top:730px;font-size:50px;font-weight:400;line-height:1.2;color:#8b95ab;opacity:0;white-space:nowrap",
           "Treated the way git treats source code.")
    s.js += ['tl.fromTo("#s01-logo",{opacity:0,scale:0.9},{opacity:1,scale:1,duration:0.5,ease:"power3.out"},0.1);',
             'tl.to("#s01-logo",{scale:1.05,duration:6.4,ease:"none"},0.7);',
             'tl.fromTo("#s01-sub",{opacity:0,y:10},{opacity:1,y:0,duration:0.4,ease:"power3.out"},1.0);',
             'tl.fromTo("#s01-l1",{opacity:0,y:16},{opacity:1,y:0,duration:0.4,ease:"power3.out"},2.1);',
             'tl.fromTo("#s01-l2",{opacity:0,y:16},{opacity:1,y:0,duration:0.4,ease:"power3.out"},4.6);']
    S.append(s)

    # 2 — PRECOG tab
    S.append(shot("s02", dur["s02"], dict(
        img="tab-precog.png", kicker="Proof 1 · PRECOG", title="Answers before it is asked", hero="20 of 30 predicted\n8.7 ms vs 982 ms",
        caps=[dict(t=1.9, cam=(20, 440, 1140, 160), rect=row(20, 481), text="Answered in 8.7 ms — the batch itself takes 904 ms"),
              dict(t=4.1, rect=row(20, 508), text="A miss runs the request for real: 982 ms"),
              dict(t=5.6, cam=(20, 540, 1140, 70), rect=(20, 560, 1140, 38), text="While idle: one forked universe per predicted request")])))
    # 3 — PRECOG diagram
    S.append(diagram(dur["s03"]))
    # 4 — control stream
    S.append(shot("s04", dur["s04"], dict(
        img="tab-precog.png", kicker="Proof 1 · PRECOG · control", title="The control stream", hero="uniform: 0 of 14 predicted", start=(20, 440, 1140, 110),
        caps=[dict(t=0.25, rect=row(20, 481), text="Skewed stream: 20 of 30 predicted"),
              dict(t=2.25, rect=row(20, 508), text="Uniform stream: 0 of 14 — nothing gained; callers waited 37 % longer")])))
    # 5/6/7 — REAL MEIOSIS
    S.append(shot("s05", dur["s05"], dict(
        img="tab-meiosis.png", kicker="Proof 2 · REAL MEIOSIS", title="Git for a running database", hero="three-way merge · value by value",
        caps=[dict(t=3.5, rect=(710, 250, 220, 106), text="Ancestor V0, branch A, branch B — read from three live worlds"),
              dict(t=6.3, cam=(20, 457, 1140, 228), rect=(20, 457, 1140, 228), text="Merged over 2,048 (row, column) pairs")])))
    S.append(shot("s06", dur["s06"], dict(
        img="tab-meiosis.png", kicker="Proof 2 · REAL MEIOSIS", title="One account, two futures", hero="account 5 · compose + conflict", start=(20, 440, 1140, 260),
        caps=[dict(t=1.5, rect=row(20, 481), text="Balance 100,185 / 99,485 / 99,785 → 99,085: the deltas compose"),
              dict(t=4.8, rect=row(20, 481), text="Tier gold vs frozen — both changed it: a conflict; a policy decides")])))
    S.append(shot("s07", dur["s07"], dict(
        img="tab-meiosis.png", kicker="Proof 2 · REAL MEIOSIS · crash + veto", title="Killed mid-commit. Vetoed by SQLite.", hero="the database is the judge", start=(20, 440, 1140, 260),
        caps=[dict(t=1.9, cam=(20, 560, 1140, 300), rect=(20, 703, 1140, 78), text="SIGKILL mid-commit → rolled back · rolled forward · already committed"),
              dict(t=8.1, cam=(20, 340, 1140, 300), rect=(480, 366, 220, 82), text="Valid alone: 40,296 · 50,370. Together: −10,074 → CHECK failed")])))
    # 8 — registry
    S.append(shot("s08", dur["s08"], dict(
        img="tab-bft.png", kicker="Proof 2 · registry", title="A registry that tolerates a liar", hero="signed 3-of-4 · 4 hosts", start=(20, 230, 1140, 260),
        caps=[dict(t=0.25, rect=(250, 250, 910, 130), text="3 honest + 1 Byzantine · forged writes 403 · the liar is outvoted")])))
    # 9/10/11 — SENTINEL
    S.append(shot("s09", dur["s09"], dict(
        img="tab-sentinel.png", kicker="Proof 3 · SENTINEL", title="Run it in the future first", hero="guard: 2.05 s per request", start=(20, 540, 1140, 250),
        caps=[dict(t=3.4, rect=(20, 553, 1140, 159), text="Three stores in a fixed order — file, memory, SQLite — no rollback"),
              dict(t=6.0, rect=(20, 738, 1140, 36), text="So every request runs first inside a forked universe")])))
    S.append(shot("s10", dur["s10"], dict(
        img="tab-sentinel.png", kicker="Proof 3 · SENTINEL · guard", title="Nothing is rolled back", hero="3 crashed · 2 corrupt · reality untouched", start=(20, 540, 1140, 250),
        wipes=[dict(rect=(20, 738, 1140, 36), t=6.9, dur=1.8, dir="x")],
        caps=[dict(t=1.1, rects=[row(20, 577), row(20, 631), row(20, 685)], text="3 bombs: the process died half-way — its universe is destroyed"),
              dict(t=4.5, rects=[row(20, 604), row(20, 658)], text="2 mints: every store agrees, and money is not conserved → rejected"),
              dict(t=6.9, rect=(20, 738, 1140, 36), text="40 requests: ✓ promoted · ✕ died in its universe · ! rejected")])))
    S.append(shot("s11", dur["s11"], dict(
        img="tab-sentinel.png", kicker="Proof 3 · SENTINEL · bisect + heal", title="Find the request. Rewrite history.", hero="5 probes over 36 commits", start=(20, 770, 1140, 340),
        caps=[dict(t=2.8, rect=(20, 785, 1140, 159), text="Bisect: fork the middle commit, halve the range → request #19"),
              dict(t=6.5, rect=(20, 961, 1140, 132), text="Heal: fork commit 18, replay the rest — account 314: −60,000 undone"),
              dict(t=9.7, cam=(20, 230, 1140, 330), rect=(710, 390, 220, 154), text="Without MITOSIS the same service died at request #6")])))
    # 12/13 — EVOLVE
    S.append(shot("s12", dur["s12"], dict(
        img="tab-genetic.png", kicker="Proof 4 · EVOLVE", title="Individuals are machines", hero="128 organisms · 7 generations", start=(20, 230, 1140, 260),
        caps=[dict(t=4.3, rect=(480, 366, 220, 106), text="128 organisms — each a machine forked from one ancestor Point"),
              dict(t=6.7, rect=(250, 366, 220, 106), text="Crossover: gamete A + gamete B → merge3 → compare-and-swap patch"),
              dict(t=8.6, rect=(20, 366, 220, 106), text="Lethal mutants: 2 refused by CHECK(balance ≥ 0), 9 by the floor")])))
    S.append(shot("s13", dur["s13"], dict(
        img="tab-genetic.png", kicker="Proof 4 · EVOLVE · result", title="Same budget, same machines", hero="ahead on 375 of 400 seeds", start=(20, 470, 1140, 270),
        wipes=[dict(rect=(20, 481, 1140, 239), t=0.25, dur=2.2, dir="y")],
        caps=[dict(t=0.25, text="Fitness by generation: 38,857 → 54,357"),
              dict(t=3.4, rect=row(20, 694), text="Champion 54,357 vs random search 48,902 → +11.2 %"),
              dict(t=5.9, cam=(20, 230, 1140, 260), rect=(710, 366, 220, 106), text="64 evaluations each · on 400 other seeds, evolution ahead 375 times")])))
    # 14 — live
    S.append(live(dur["s14"]))
    # 15 — make verify
    S.append(terminal(dur["s15"]))
    # 16 — limits and the one line
    S.append(ending(dur["s16"]))
    return S


def logo(x, y, size) -> str:
    return (f'<svg viewBox="0 0 48 48" width="{size}" height="{size}" style="position:absolute;left:{x}px;top:{y}px" aria-label="MITOSIS">'
            '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#b9ff66"/>'
            '<stop offset=".55" stop-color="#5ad1ff"/><stop offset="1" stop-color="#9b7bff"/></linearGradient></defs>'
            '<circle cx="24" cy="24" r="20.5" fill="none" stroke="url(#g)" stroke-width="2" opacity=".55"/>'
            '<circle cx="15.5" cy="24" r="8.5" fill="none" stroke="url(#g)" stroke-width="2.6"/>'
            '<circle cx="32.5" cy="24" r="8.5" fill="none" stroke="url(#g)" stroke-width="2.6"/>'
            '<circle cx="15.5" cy="24" r="2.6" fill="#b9ff66"/><circle cx="32.5" cy="24" r="2.6" fill="#5ad1ff"/></svg>')


CARD = ("position:absolute;border-radius:22px;background:#0b0e16;border:2px solid rgba(255,255,255,.12);"
        "box-shadow:0 24px 60px rgba(0,0,0,.45)")


def diagram(speech: float) -> Scene:
    """PRECOG in one picture that grows one part per beat. Every state change is a tween, never a callback."""
    s = Scene("s03", speech)
    header(s, "Proof 1 · PRECOG", "Living in the predicted future", "nothing is rolled back")
    card = ("position:absolute;left:0;top:0;width:100%;height:100%;border-radius:22px;background:#0b0e16;border:2px solid rgba(255,255,255,.12);"
            "box-shadow:0 24px 60px rgba(0,0,0,.45);padding:22px 28px;box-sizing:border-box")
    label = "font-family:'JetBrains Mono',monospace;font-size:28px;letter-spacing:.04em;color:#8b95ab;white-space:nowrap"
    body = "font-size:28px;line-height:1.25"
    over = "position:absolute;left:0;top:0"                    # two texts that share one line

    def swap(out_el: str, in_el: str, t: float) -> None:
        """Out, then in: the old text is gone before the new one appears, so the two never overlap."""
        s.js.append(f'tl.to("#{s.sid}-{out_el}",{{opacity:0,duration:0.2}},{t});')
        s.js.append(f'tl.fromTo("#{s.sid}-{in_el}",{{opacity:0}},{{opacity:1,duration:0.3,immediateRender:false}},{round(t + 0.2, 2)});')

    # the primary slot: first the live service, later the promoted universe
    s.anim("primary", "position:absolute;left:120px;top:250px;width:480px;height:240px;opacity:0",
           f'<div id="s03-primary-card" style="{card}"><div style="position:relative;height:36px">'
           f'<div id="s03-pt1" style="{label};{over}">LIVE SERVICE · PRIMARY</div>'
           f'<div id="s03-pt2" style="{label};{over};color:#b9ff66;opacity:0">PRIMARY = UNIVERSE 2</div></div>'
           f'<div style="position:relative;height:46px;margin-top:10px;font-size:36px;font-weight:700;line-height:46px">settlement service</div>'
           f'<div style="position:relative;height:82px;margin-top:8px">'
           f'<div id="s03-ps1" style="{body};{over};color:#8b95ab">SQLite in RAM · idle between requests</div>'
           f'<div id="s03-ps2" style="{body};{over};color:#b9ff66;opacity:0">its state is now the post-request state</div></div></div>')
    s.anim("cap-wire", "position:absolute;left:620px;top:358px;width:240px;height:4px;opacity:0;transform-origin:0 50%",
           '<div style="width:100%;height:100%;background:rgba(255,255,255,.3)"></div>')
    s.anim("cap-lab", "position:absolute;left:605px;top:310px;width:270px;text-align:center;font-family:'JetBrains Mono',monospace;font-size:28px;font-weight:700;color:#b9ff66;opacity:0;white-space:nowrap",
           "machine.capture")
    s.anim("point", "position:absolute;left:880px;top:322px;width:450px;height:76px;opacity:0",
           f'<div style="{CARD};left:0;top:0;width:100%;height:100%;border-color:#5ad1ff;display:flex;align-items:center;justify-content:center">'
           f'<span style="font-family:\'JetBrains Mono\',monospace;font-weight:700;font-size:28px;color:#5ad1ff;white-space:nowrap">POINT · frozen machine</span></div>')
    preds = ["#77", "#412", "#9", "#3016"]
    xs = [120, 548, 976, 1404]
    for i, (pr, x) in enumerate(zip(preds, xs), start=1):
        s.anim(f"u{i}", f"position:absolute;left:{x}px;top:610px;width:396px;height:260px;opacity:0;transform-origin:50% 50%",
               f'<div id="s03-u{i}-card" style="{card};padding:22px 24px"><div style="position:relative;height:36px">'
               f'<div id="s03-u{i}-t1" style="{label};{over}">UNIVERSE {i}</div>'
               f'<div id="s03-u{i}-t2" style="{label};{over};color:#b9ff66;opacity:0">✓ PROMOTED</div></div>'
               f'<div style="position:relative;height:44px;margin-top:10px;font-size:32px;font-weight:700;line-height:44px">predicts {pr}</div>'
               f'<div style="position:relative;height:82px;margin-top:8px">'
               f'<div id="s03-u{i}-s1" style="{body};{over};color:#8b95ab">executing its request…</div>'
               f'<div id="s03-u{i}-s2" style="{body};{over};color:#b9ff66;opacity:0">done · state is post-request</div>'
               f'<div id="s03-u{i}-s3" style="{body};{over};color:#ff6b6b;opacity:0">discarded</div></div>'
               f'<div style="position:absolute;left:24px;right:24px;bottom:22px;height:8px;border-radius:4px;background:rgba(255,255,255,.1)">'
               f'<div id="s03-u{i}-bar" style="height:100%;width:100%;border-radius:4px;background:#b9ff66;transform:scaleX(0);transform-origin:0 50%"></div></div></div>')
    s.clip('<svg viewBox="0 0 1920 1080" width="1920" height="1080" style="position:absolute;left:0;top:0">'
           + "".join(f'<path id="s03-w{i}" d="M1105 398 C 1105 520, {x + 198} 500, {x + 198} 610" fill="none" stroke="rgba(255,255,255,.3)" stroke-width="3"/>'
                     for i, x in enumerate(xs, start=1))
           + "</svg>")
    s.anim("req", "position:absolute;left:1500px;top:480px;width:380px;height:72px;opacity:0",
           f'<div style="{CARD};left:0;top:0;width:100%;height:100%;border-color:#ff7eb6;display:flex;align-items:center;justify-content:center">'
           f'<span style="font-size:30px;font-weight:700;color:#ff7eb6;white-space:nowrap">request #412 arrives</span></div>')
    s.anim("promo", "position:absolute;left:476px;top:520px;width:540px;height:64px;opacity:0",
           f'<div style="{CARD};left:0;top:0;width:100%;height:100%;border-color:#b9ff66;display:flex;align-items:center;justify-content:center">'
           f'<span style="font-size:28px;font-weight:700;color:#b9ff66;white-space:nowrap">promoted → it is the primary now</span></div>')
    s.js += [
        'tl.fromTo("#s03-primary",{opacity:0,y:14},{opacity:1,y:0,duration:0.4,ease:"power3.out"},0.1);',
        'tl.fromTo("#s03-cap-wire",{opacity:0,scaleX:0},{opacity:1,scaleX:1,duration:0.5,ease:"power2.out",immediateRender:false},2.0);',
        'tl.fromTo("#s03-cap-lab",{opacity:0},{opacity:1,duration:0.3,immediateRender:false},2.1);',
        'tl.fromTo("#s03-point",{opacity:0,scale:0.9},{opacity:1,scale:1,duration:0.4,ease:"power3.out",immediateRender:false},2.4);',
    ]
    for i in range(1, 5):
        s.js.append(f'tl.fromTo("#s03-w{i}",{{strokeDasharray:1000,strokeDashoffset:1000}},{{strokeDashoffset:0,duration:0.5,ease:"power2.out",immediateRender:false}},{3.5 + 0.15 * i:.2f});')
        s.js.append(f'tl.fromTo("#s03-u{i}",{{opacity:0,y:20}},{{opacity:1,y:0,duration:0.4,ease:"power3.out",immediateRender:false}},{3.8 + 0.15 * i:.2f});')
        s.js.append(f'tl.fromTo("#s03-u{i}-bar",{{scaleX:0}},{{scaleX:1,duration:2.0,ease:"power1.inOut",immediateRender:false}},{6.2 + 0.1 * i:.2f});')
        swap(f"u{i}-s1", f"u{i}-s2", round(8.3 + 0.1 * i, 2))
    s.js += [
        'tl.fromTo("#s03-req",{opacity:0,x:260},{opacity:1,x:0,duration:0.6,ease:"power3.out",immediateRender:false},9.3);',
        'tl.to("#s03-req",{x:-944,y:42,duration:0.7,ease:"power2.inOut"},10.3);',
        'tl.to("#s03-req",{opacity:0,duration:0.2},11.0);',
        # promotion, in place: universe 2 becomes the primary
        'tl.fromTo("#s03-u2-card",{borderColor:"rgba(255,255,255,.12)"},{borderColor:"#b9ff66",duration:0.2,immediateRender:false},11.2);',
        'tl.fromTo("#s03-u2",{scale:1},{scale:1.05,duration:0.25,yoyo:true,repeat:1,ease:"power2.out",immediateRender:false},11.2);',
        'tl.to("#s03-u2-t1",{opacity:0,duration:0.2},11.3);',
        'tl.fromTo("#s03-u2-t2",{opacity:0},{opacity:1,duration:0.3,immediateRender:false},11.5);',
        'tl.fromTo("#s03-promo",{opacity:0,y:10},{opacity:1,y:0,duration:0.35,ease:"power3.out",immediateRender:false},11.5);',
        'tl.to("#s03-pt1",{opacity:0,duration:0.2},11.7);',
        'tl.fromTo("#s03-pt2",{opacity:0},{opacity:1,duration:0.3,immediateRender:false},11.9);',
        'tl.to("#s03-ps1",{opacity:0,duration:0.2},11.8);',
        'tl.fromTo("#s03-ps2",{opacity:0},{opacity:1,duration:0.3,immediateRender:false},12.0);',
        'tl.fromTo("#s03-primary",{scale:1},{scale:1.03,duration:3.2,ease:"none",immediateRender:false},12.0);',
    ]
    for i in (1, 3, 4):
        s.js.append(f'tl.to("#s03-u{i}",{{opacity:0.35,duration:0.5}},13.0);')
        swap(f"u{i}-s2", f"u{i}-s3", 13.0)
    captions(s, [dict(t=0.2, text="One warm service — a whole machine, idle"),
                 dict(t=2.2, text="machine.capture → a Virtax Point"),
                 dict(t=3.7, text="Fork one universe per predicted request"),
                 dict(t=6.2, text="Each universe executes its request: real SQLite writes"),
                 dict(t=9.3, text="The request arrives…"),
                 dict(t=11.2, text="The right guess is promoted — the other three are discarded")])
    return s


def live(speech: float) -> Scene:
    s = Scene("s14", speech)
    # the camera box is untimed; the <video> is the only timed element here
    s.parts.append('<div id="s14-cam" data-layout-allow-overflow style="position:absolute;left:0;top:0;width:1920px;height:2200px;transform-origin:0 0;overflow:hidden">'
                   f'<video id="s14-vid" class="clip" muted playsinline data-start="0" data-duration="{s.dur}" data-media-start="0.3" data-playback-rate="1.58" '
                   'src="assets/live.mp4" style="position:absolute;left:0;top:0;width:1920px;height:2200px;object-fit:contain"></video></div>')
    s.clip('<div style="position:absolute;left:96px;top:40px;font-family:\'JetBrains Mono\',monospace;font-weight:700;font-size:30px;letter-spacing:.05em;color:#b9ff66;'
           'text-transform:uppercase;white-space:nowrap;background:rgba(5,6,10,.92);padding:10px 18px;border-radius:12px">Live · the dashboard driving the lab · 26 Dec 2026</div>')
    s.js += ['tl.fromTo("#s14-cam",{scale:2.4,x:-2265,y:-228},{scale:2.4,x:-2265,y:-228,duration:0.01},0);',
             'tl.to("#s14-cam",{scale:1,x:0,y:-760,duration:1.6,ease:"power3.inOut"},2.3);']
    captions(s, [dict(t=0.2, text="One warm machine · Fork & map · 4 clones · inject one clone loss"),
                 dict(t=2.7, text="Clones boot from the Point and take slices of the work"),
                 dict(t=4.7, text="Replica 0: LOST → RE-FORKING from the same Point"),
                 dict(t=9.0, text="HEALED on attempt 2 — same memory marker · 24 / 24 verified"),
                 dict(t=11.9, text="Every clone leaves a descendant Point: ⇥ Fork descendant"),
                 dict(t=14.0, text="GEN 1 — a child universe"),
                 dict(t=15.7, text="⇥ Fork again — fork the child universe"),
                 dict(t=17.5, text="GEN 2 · cold worker 28.95 s · warm clone 1.90 s")])
    return s


VERIFY_LINES = [  # real lines of `make verify` (long lines dropped, the longest elided with …)
    ("$", "make verify"),
    ("", "python3 -m compileall -q src scripts tests demo"),
    ("", "python3 -m unittest discover -s tests -v"),
    ("", "test_info_contract (test_mitosis.DatasetTest.test_info_contract) ... ok"),
    ("", "test_known_vectors (test_mitosis.DatasetTest.test_known_vectors) ... ok"),
    ("", "test_machine_address (test_mitosis.HelperTest.test_machine_address) ... ok"),
    ("", "test_parse_select (test_forkbank_sql.SqlParserTest.test_parse_select) ... ok"),
    ("", "test_parse_update (test_forkbank_sql.SqlParserTest.test_parse_update) ... ok"),
    ("", "test_bisect_edges (test_sentinel.GuardBisectBlameTest.test_bisect_edges) ... ok"),
    ("", "… 58 more …"),
    ("ok", "Ran 64 tests in 96.980s"),
    ("ok", "OK"),
    ("", "python3 scripts/verify_evidence.py"),
    ("ok", "RFC3161 evidence stamp: verified"),
    ("", "MITOSIS evidence check: 10 runs, 4 lineage nodes, …, 4671 assertions"),
    ("ok", "OK: oracle, proof, lineage, descendant check and cold baseline all verified"),
]


def terminal(speech: float) -> Scene:
    s = Scene("s15", speech, tail=2.3)
    header(s, "Build quality", "Anyone can re-derive every number", "64 tests · 4,671 assertions · RFC 3161")
    s.clip('<div data-layout-allow-overflow style="position:absolute;left:180px;top:200px;width:1560px;height:740px;border-radius:22px;background:#0b0e16;border:2px solid rgba(255,255,255,.12);'
           'box-shadow:0 30px 80px rgba(0,0,0,.55)"><div style="height:52px;border-bottom:1px solid rgba(255,255,255,.1);display:flex;align-items:center;padding-left:22px;gap:10px">'
           + '<span style="width:14px;height:14px;border-radius:50%;background:#ff6b6b"></span><span style="width:14px;height:14px;border-radius:50%;background:#ffb84d"></span>'
           + '<span style="width:14px;height:14px;border-radius:50%;background:#b9ff66"></span>'
           + '<span style="margin-left:18px;font-family:\'JetBrains Mono\',monospace;font-size:28px;color:#8b95ab;white-space:nowrap">mitosis — make verify</span></div></div>')
    times = [0.2, 0.5, 0.9, 1.3, 1.9, 2.5, 3.1, 3.7, 4.3, 4.9, 7.2, 7.45, 7.8, 8.15, 8.5, 8.9]
    for i, ((kind, line), t) in enumerate(zip(VERIFY_LINES, times), start=1):
        color = {"$": "#b9ff66", "ok": "#b9ff66", "": "#e9edf6"}[kind]
        text = ("$ " + line) if kind == "$" else line
        s.clip(f'<div style="position:absolute;left:216px;top:{276 + (i - 1) * 40}px">'
               f'<div id="s15-l{i}" style="display:inline-block;opacity:0;font-family:\'JetBrains Mono\',monospace;font-size:28px;line-height:1.3;color:{color};white-space:nowrap">{e(text)}</div></div>')
        s.js.append(f'tl.fromTo("#s15-l{i}",{{opacity:0}},{{opacity:1,duration:0.12}},{t});')
    captions(s, [dict(t=0.2, text="Offline: oracles, signatures and the timestamp are re-derived"),
                 dict(t=7.2, text="64 unit tests · 4,671 assertions · tampered evidence makes it fail")])
    return s


def ending(speech: float) -> Scene:
    s = Scene("s16", speech, tail=1.9)
    s.clip('<div style="position:absolute;left:160px;top:120px;font-weight:900;font-size:72px;letter-spacing:-.02em;color:#fff;white-space:nowrap">Honest limits</div>')
    limits = [(0.9, "A nested lab — every timing is slower than bare metal"), (2.4, "A schema-aware merge: each column is additive or opaque"),
              (4.0, "Guarding costs a fork per request"), (5.6, "The registry is not Raft")]
    for i, (t, text) in enumerate(limits, start=1):
        s.anim(f"lim{i}", f"position:absolute;left:160px;top:{250 + (i - 1) * 96}px;opacity:0",
               f'<div style="display:flex;align-items:center;gap:22px;white-space:nowrap"><span style="width:14px;height:14px;border-radius:50%;background:#ff7eb6"></span>'
               f'<span style="font-size:44px;font-weight:400">{e(text)}</span></div>')
        s.js.append(f'tl.fromTo("#s16-lim{i}",{{opacity:0,x:-16}},{{opacity:1,x:0,duration:0.35,ease:"power3.out",immediateRender:false}},{t});')
    for i in range(1, 5):
        s.js.append(f'tl.to("#s16-lim{i}",{{opacity:0.35,duration:0.5}},7.5);')
    s.anim("logo", "position:absolute;left:160px;top:640px;width:150px;height:150px;opacity:0;transform-origin:50% 50%", logo(0, 0, 150))
    s.js.append('tl.fromTo("#s16-logo",{opacity:0,scale:0.9},{opacity:1,scale:1,duration:0.5,ease:"power3.out"},7.9);')
    s.js.append('tl.to("#s16-logo",{scale:1.06,duration:5.8,ease:"none"},8.4);')
    lines = [(8.1, "Fork a running machine."), (9.7, "Merge its futures."), (11.0, "Answer before the question.")]
    for i, (t, text) in enumerate(lines, start=1):
        s.anim(f"end{i}", f"position:absolute;left:360px;top:{636 + (i - 1) * 118}px;opacity:0",
               f'<div style="font-weight:900;font-size:96px;letter-spacing:-.03em;line-height:1.05;white-space:nowrap;color:{"#b9ff66" if i == 3 else "#fff"}">{e(text)}</div>')
        s.js.append(f'tl.fromTo("#s16-end{i}",{{opacity:0,y:18}},{{opacity:1,y:0,duration:0.35,ease:"power3.out",immediateRender:false}},{t});')
    s.anim("foot", "position:absolute;left:364px;top:1000px;font-family:'JetBrains Mono',monospace;font-size:28px;color:#8b95ab;opacity:0;white-space:nowrap",
           "Source, evidence and verifier in the public repository")
    s.js.append('tl.fromTo("#s16-foot",{opacity:0},{opacity:1,duration:0.4,immediateRender:false},11.5);')
    return s


# --------------------------------------------------------------------------- assembly
def probe(path: pathlib.Path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                capture_output=True, text=True).stdout.strip())


def main() -> int:
    COMP.mkdir(exist_ok=True)
    (ASSETS / "vo").mkdir(parents=True, exist_ok=True)
    for name in IMG:
        shutil.copy2(SRC / "assets" / name, ASSETS / name)
    shutil.copy2(SRC / "live-b.mp4", ASSETS / "live.mp4")
    dur = {}
    for wav in sorted((SRC / "vo").glob("*.wav")):
        shutil.copy2(wav, ASSETS / "vo" / wav.name)
        dur[wav.stem] = probe(wav)
    scenes = storyboard(dur)
    assert [s.sid for s in scenes] == sorted(dur), (sorted(dur))
    # every start is an absolute number: a typo in an id expression resolves to 0 without a word
    hosts, audio, at, starts = [], [], 0.0, {}
    for s in scenes:
        (COMP / f"{s.sid}.html").write_text(s.render())
        starts[s.sid] = round(at, 3)
        hosts.append(f'    <div id="{s.sid}" data-composition-id="{s.sid}" data-composition-src="compositions/{s.sid}.html" data-start="{round(at, 3)}" '
                     f'data-duration="{s.dur}" data-width="{W}" data-height="{H}" data-track-index="0" data-track-kind="graphics"></div>')
        audio.append(f'    <audio id="vo-{s.sid}" class="clip" data-start="{round(at + LEAD, 3)}" data-duration="{round(dur[s.sid], 3)}" data-volume="1" '
                     f'data-track-index="1" src="assets/vo/{s.sid}.wav"></audio>')
        at += s.dur
    total = round(at, 3)
    (HERE / "index.html").write_text(f"""<!doctype html>
<html lang="en" data-composition-variables='[]'>
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1920, height=1080" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      html, body {{ margin:0; width:1920px; height:1080px; overflow:hidden; background:{BASE}; }}
      #root {{ position:relative; width:1920px; height:1080px; overflow:hidden; background:{BASE}; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total}" data-width="{W}" data-height="{H}">
{chr(10).join(hosts)}
{chr(10).join(audio)}
    </div>
    <script>
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
""")
    print(json.dumps({"scenes": len(scenes), "duration_s": total,
                      "per_scene": {s.sid: [starts[s.sid], s.dur] for s in scenes}}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
