# SPEC — MITOSIS, hackathon video

GOAL: in under three minutes a hackathon judge who has never heard of MITOSIS can say what it
does (a Virtax Point is a snapshot of a whole running machine; MITOSIS forks it, merges its
futures, and answers before the question), see it running on the lab, and see that every number
is re-derived offline.

OUTPUT: HyperFrames 0.10.72 project, 1920 × 1080, rendered at 30 fps → 5008 frames.
`renders/mitosis.mp4` (delivery quality).

TIME: 166.93 s (rule: ≤ 180 s). Sixteen scenes; narration-driven. Voice: Kokoro local TTS
(af_heart, speed 1.07), English, 154.7 s of speech. Per scene: 0.15 s lead, 0.40 s tail; the
terminal scene holds +2.3 s and the closing scene +1.9 s. Narration text: `narration.json`.

LOOK: ground `#05060a`; ink `#e9edf6`; muted `#8b95ab`; one accent `#b9ff66` (lime) for the claim
that matters; cyan `#5ad1ff` and pink `#ff7eb6` appear only on the diagram's POINT and request
chips. Faces: Inter (display 900 56 px title; 150 px wordmark; 44 px bold captions; 96 px closing
lines) and JetBrains Mono (30 px kicker, 38 px hero numbers, 28 px diagram + terminal). The medium
is the product's own FUSION dashboard at 2× (2360 px wide screenshots) inside a clipped viewport
(x 96–1824, y 190–950, radius 26), framed by a camera that moves to the rows the narration names;
one scene is real footage of the dashboard driving the lab (1920 × 2200, 1.58× speed).
The one drawn scene (PRECOG) is flat cards on the same ground with 2 px borders, no glow, no
gradient except the wordmark ring (brand).

OBJECTS: the MITOSIS ring logo (SVG, 260 px on the title card, 150 px at the end); the dashboard
tabs (PRECOG, REAL MEIOSIS, BFT, SENTINEL, GENETIC); lime outline boxes (3 px, pad 6 px) on the
exact rows a caption talks about; the diagram's six chips (service, Point, 4 universes, request,
promotion).

MOTION: camera state per cue is an explicit fromTo (power3.inOut, 1.3 s, starts 0.9 s before the
cue), then a slow drift until the next move: ×1.05 zoom if the focused rect keeps its 8 px margin,
otherwise a slide of up to 60/90 px along its slack — a shot never crops what it framed and never
sits still. Captions: 0.30 s power3.out in, 0.18 s out at the next cue − 0.12 s, one line at a
time. Highlights: 0.35 s scale 1.04→1 + fade, out with the caption. Diagram: opacity only, `swap`
one text after another out→in (0.2 s + 0.3 s) so two texts never overlap.

SHOTS (start s, length s, what is read):
 1. s01  0.00  7.16  title: MITOSIS — a Virtax Point is a snapshot of a whole running machine; treated the way git treats source code.
 2. s02  7.16  8.85  PRECOG tab: 20 of 30 predicted, 8.7 ms vs 982 ms; miss 982 ms; strip of forked universes.
 3. s03 16.01 15.25  diagram: machine.capture → a Point; one universe per predicted request; each executes it; #412 arrives; U2 promoted, the other three discarded.
 4. s04 31.26  5.12  control stream: skewed 20 of 30 vs uniform 0 of 14, callers waited 37 % longer.
 5. s05 36.38  8.76  REAL MEIOSIS: three live worlds (V0, A, B), merged over 2,048 (row, column) pairs.
 6. s06 45.14  9.25  account 5: 100,185 / 99,485 / 99,785 → 99,085 (deltas compose); tier gold vs frozen conflict.
 7. s07 54.39 11.96  SIGKILL mid-commit → rolled back · rolled forward · committed; two valid branches together −10,074 → CHECK failed.
 8. s08 66.36  6.03  registry: 3 honest + 1 Byzantine, forged writes 403, the liar is outvoted.
 9. s09 72.39  8.74  SENTINEL: three stores in a fixed order, no rollback → every request runs in a forked universe first.
10. s10 81.13 10.43  guard: 3 bombs destroyed, 2 mints rejected, reality untouched; 40-request strip revealed by a wipe.
11. s11 91.56 11.79  bisect: 5 probes over 36 commits → request #19; heal: commit 18 + replay −60,000; without MITOSIS died at #6.
12. s12 103.35 10.28 EVOLVE: 128 organisms, one ancestor Point; gamete A + B → merge3 → CAS patch; 2 refused by CHECK, 9 by the floor.
13. s13 113.63  7.87 EVOLVE result: 38,857 → 54,357 vs random 48,902 (+11.2 %); 375 of 400 seeds ahead.
14. s14 121.50 19.13 LIVE footage: Fork & compute card (4 workers, 36 items, inject one clone loss) → pull back to the run view; LOST → RE-FORKING → HEALED attempt 2; GEN 1; fork again; GEN 2; cold 28.95 s vs warm 1.90 s.
15. s15 140.63 11.53 make verify: real log lines, Ran 64 tests in 96.980 s, RFC 3161 stamp verified, 4671 assertions.
16. s16 152.16 14.27 honest limits (nested lab; schema-aware merge; guard costs a fork; registry is not Raft) → fork a running machine · merge its futures · answer before the question.

BANNED: templates and stock footage; any number not present in `evidence/` or a real log;
animated text inside a timed `.clip`; callbacks or the clock inside a timeline (every burst is a
fixed-time tween); a caption line over the focused row; stock music (no licensed source — voice
only, declared); the user's own other projects' visual language.

QA: `check --json` clean (0 error, 0 warning in lint, layout, motion, contrast, craft, audio,
runtime; 16 info "timeline_track_too_dense" per scene + 2 craft info about the replay budget are
kept); `snapshot --review` sheets read; the rendered file measured with ffprobe and
`audio <video> --json`; frames of the render compared to the review set.
