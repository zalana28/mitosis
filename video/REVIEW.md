# REVIEW — MITOSIS hackathon video

## Creative calls

- **Narration-led, product-true.** The voice carries the argument; the screen always shows the
  product's own FUSION tab (`evidence/` numbers, 2× screenshots) with a camera that moves to the
  rows the narration names. No actors, no stock, no template.
- **One drawn scene only (s03, PRECOG)** because the mechanism is a fork tree that the tab cannot
  show; it is built from flat cards on the same ground, text swapped out→in, no glow.
- **The middle is real footage (s14)**: the dashboard at `mitosis-rig.boxd.sh` clicking
  "Fork & map" with 4 workers, 36 items, "inject one clone loss", then forking a descendant twice.
  Recorded 26 Dec 2026 at 1920 × 2200, played at 1.58× so the run fits 19 s.
- **The end is the real `make verify` log** (lines verbatim, two long lines elided with `…`,
  "… 58 more …" for the 58 unshown tests) and the honest limits, then the three-clause line.
- **Storylines not built** (detail in `STORYLINES.md`): a drama cold-open ("The day the service
  died") because it needs synthetic numbers; a single continuous take ("One request, sixty
  seconds") because the nested lab's latencies fill the limit and it would hide four of the five
  proofs.
- **No music.** No licensed source was available (the sound library needs a HeyGen sign-in); the
  film is voice-only on purpose rather than using unlicensed audio.

## What was measured, what was looked at, what nobody checked

- **Measured:** `check --json` — 0 error, 0 warning across lint / layout / motion / contrast /
  craft / audio / runtime (after 4 rounds of fixes: nested `<video>`, relative `data-start`
  expressions, opacity on a wrapper instead of the tweened element, zoom cropping rows, `<br>`
  escaped in the hero, drift cropping; `line_unread` was answered by marking the speech-timed
  lower thirds `data-track-kind="captions"` and retiming the live captions to the recording's
  marks). Length 166.93 s ≤ 180 s; 5008 frames at 30 fps; narration 154.7 s, 16 wavs measured with
  ffprobe. The rendered file was probed with ffprobe and `audio <video> --json` (see the delivery
  note below the numbers).
- **Looked at:** both beat contact sheets (32 frames, every scene at start+0.3 s and middle), both
  phone sheets (360 px), seam strips 01 and 13, and full-resolution frames of every place a fix
  was made (s02 hero, s03 diagram, s05/s07/s10/s12 zooms, s14 opening, s15 lines).
- **Not looked at:** the other 13 seam strips at full size (the beat sheets and the seam strips
  share frames; the cuts are plain 0.3 s-fade caps/headers, no transitions to fail).
- **Not checked by anyone:** the sound was measured, never heard. Onsets, loudness and silence
  come from `audio --json`; whether the voice is pleasant is the one thing this review cannot say.

## Weakest shot

s09, the first SENTINEL scene (72.4–81.1 s): for its first 3.4 s the caption talks about "three
stores in a fixed order" while the camera still shows the top of the tall SENTINEL panel and the
relevant table is small. With more time: start the camera on the store rows and give the fixed
order its own caption beat. Second weakest: the last 2 s of s03 hold after "discarded" (a small
push on the primary card is all that moves).

## Warnings kept on purpose

- `timeline_track_too_dense` (info ×16): one per scene — a generator writes 5–22 clips per scene;
  an advisory about Studio lanes, not about the film.
- `hold_unverified` (info ×2, s08 and s12): the checker hit its 30 s replay budget and could not
  prove stillness was intended; both spans carry a 90 px camera slide (drift) that the beat
  frames at 66.7 / 69.4 / 72.7 and 103.7 / 108.5 s show moving.

## Delivery note (numbers from the rendered file)

`renders/mitosis.mp4` (97.1 MB, rendered in 7 m 30 s at delivery quality):

- container MP4: H.264 1920 × 1080, 30/1 fps, 5008 frames, 166.93 s, 4.88 Mbps; AAC 48 kHz stereo.
- `audio renders/mitosis.mp4 --json`: classified voice (0.6); first speech onset 0.22 s, last speech
  ends 164.96 s (the closing card holds ~2 s silent); integrated −19.2 LUFS, short-term max −17.8
  LUFS, sample and true peak −1.0 dBFS, **0 clipping**; 66 silent gaps, the seam gaps land on the
  scene cuts (6.68–7.36 s over the 7.16 s cut, 15.54–16.20 s over 16.01 s).
- eight frames pulled from the rendered file at 3.5 / 12.5 / 25 / 58.6 / 122 / 131 / 146.6 / 160 s
  match the review set (title, PRECOG caption + hero, diagram, SIGKILL zoom, live card, live
  healed, terminal lines, limits).
- the audio was measured, not heard (see above); nobody listened to the voice track.
