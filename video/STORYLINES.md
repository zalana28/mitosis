# Three storylines

## 1. Built — "Git for running machines" (narration-led tour of the five proofs + live)

A calm voice walks one idea forward: a Virtax Point is a snapshot of a whole running machine; if
you can fork it cheaply, you can ask it what happens next (PRECOG), merge two futures (REAL
MEIOSIS), guard every request in a forked universe and bisect history when a rule breaks
(SENTINEL), and run evolution where every individual is a machine (EVOLVE). Each claim is shown
on the dashboard's own tab with a camera that zooms to the rows being named; the middle is a real
recording of the dashboard driving the lab (a clone killed after boot and re-forked from the same
Point); the end is the real `make verify` log and the honest limits. 16 scenes, 2:47.

Why this one: the judges said they score what the entry does and how hard it is, so every second
goes to a mechanism and its evidence; narration carries the causal links ("so…", "which means…"),
the screen shows the number. It also fits the 3-minute rule with zero reshooting.

## 2. Not built — "The day the service died" (drama cold open)

Open on a payment service in production: it writes a file, a counter and a database, dies at
request #6, comes back with half a transfer. Rewind. MITOSIS guards every request in a forked
universe so the bad request never touches reality; a rule added later fails at request #19;
bisect finds it in 5 forks; heal replays history without it. End on the rolling ledger.

Why not: it would need acted failure (a synthetic crash log, a fake amount) that is not in
`evidence/`; the rule "every number comes from evidence or a real log" would break, and the
telemetry in the real SENTINEL tab already tells this story with true numbers.

## 3. Not built — "One request, sixty seconds" (one continuous screen take)

One unbroken recording: the viewer types a request, watches the skeleton go to one of 64 forked
universes, sees the winner promoted, then watches a second machine merge two versions of the same
database. No voice, only captions and the real UI at 1× speed.

Why not: the lab is a nested VM — one PRECOG run is ~30 s and a meiosis merge ~70 s, so two
mechanisms already fill the limit; and it shows almost none of SENTINEL, EVOLVE or the registry,
which is what the "how hard is it" score is about. The live recording that is in the built film
keeps the "really running" proof without giving the whole film to one take.
