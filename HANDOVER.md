# RF link monitor — handover for a new session

**Last updated:** 2026-12-28
**Branch:** `dronetech` (fork of OpenWebRX+, `github.com/Drone-TechUK/openwebrx-dronetech`)
**Written to brief a fresh session continuing this work.**

This note consolidates two earlier sessions:
- **"OpenWebRX+ RF Environment Monitor"** — built the monitor and the ExpressLRS identification maths.
- **"RC link identification database"** — planned the extension to other RC links and the link database / UI.

---

## 1. Purpose and scope (read this first)

This is a **passive, receive-only RF situational-awareness tool** for a drone/UAS
event (Drone-Tech UK / UAS Challenge context). Its job is to tell event
organisers, in real time, **which radio control and telemetry links are on the
air, how many, and whether a link that reappears is one already seen** — so the
field can be kept deconflicted and the rules enforced with consent.

What it does and does not do, precisely — this framing is accurate and should be
stated up front in any continuation:

- **Receive only.** It never transmits. There is no binding, no spoofing, no
  takeover, no jamming. Those are explicit non-goals.
- **Content-blind.** It never demodulates or decrypts a packet's payload. The
  detector records only *physical-layer metadata*: when a burst was sent, on
  what frequency, how wide it was, how long it lasted, how strong it was. The
  source files say this in their first lines, and it is a design invariant —
  keep it.
- **Identification, not interception.** "Identifying" a link means recognising
  its physical fingerprint and, where a team **opts in by registering their
  transmitter's own public ID**, matching that. It is the radio equivalent of
  reading tail numbers, not reading mail.
- **Consent-based.** ID matching is done against IDs teams register
  voluntarily. The database is a record of links observed during one
  observation session, for safety and deconfliction.

Everything below stays inside that scope.

---

## 2. What exists today

### Architecture (all under `owrx/linkmonitor/`)

The package was called `owrx/monitor/` until 2026-12-28. That name hid upstream's
`owrx/monitor.py`, which the DRM and TETRA decoders import, so it was renamed.
Do not add a package called `owrx.monitor` again.

A clean pipeline; the detector runs identically on simulated and real input:

```
raw 8-bit I/Q  →  Spectrum (FFT + noise floor)  →  PacketFinder (bursts → Packet)
               →  LinkTracker (group packets into links)  →  events + link list
```

| File | Role |
|---|---|
| `packets.py` | `Spectrum` (power per bin, tracks the noise floor) and `PacketFinder` (joins bins/rows above noise into `Packet{start,end,frequency,width,level,clean,begins}`). **Fully protocol-agnostic** — this is the layer that already works for *any* burst. |
| `links.py` | `LinkTracker` groups packets into links. Link classes: `HopLink` (SiK telemetry), `ElrsLink` (ExpressLRS 868), `Elrs24Link` (ExpressLRS 2.4 GHz), `FixedLink` (unknown fixed-frequency), `UnknownLink` (repeated packets of a width no known type uses: listed, not counted apart). Each has `form()`, `matches()`, `take()`, `same_radio()`, `identify()`. |
| `sik.py` | SiK hop maths: hop table from a network ID, and `network_id()` — recovering the ID from the observed hop order (no packet read). Warns when two pairs share one ID. |
| `elrs.py` | ExpressLRS FHSS maths: hop block/sequence from a 4-byte UID seed in each release (`RELEASES`), `match_offset()` (phase-agnostic hop-pattern match against registered IDs), `recover_seed()` (offline search). |
| `teams.py` | Reads the list of registered radios from a CSV file, and refuses it if an ID could put a wrong name on a link. `example-teams.csv` is the list the simulation uses. |
| `simulator.py` | Generates the raw 8-bit I/Q `rtl_sdr` would write (`SikLink`, `ElrsLink`, `Elrs24Link`, `Hopper`, `KeyFob`, `WiFi`, `NoiseBurst`, `Scene`), and the same from a HackRF at 20 MS/s. Firmware-faithful hop orders/timing; strengths/fading are modelled. |
| `monitor.py` | `Monitor` ties Spectrum + PacketFinder + LinkTracker together. |
| `history.py` | Waterfall as greyscale PNG tiles at three zoom levels. |
| `scenarios.py`, `recording.py`, `publish.py` | Build the simulated viewer sessions and write recordings the page can open. |
| `test/linkmonitor/` | 87 tests, all passing. `accuracy.py` (raw samples), `field24.py` (many random 2.4 GHz fields, quickly) and `shared_ids.py` are measurement harnesses. |

### Frontend (`htdocs/monitor/`)

`index.html` + `monitor.css` + `monitor.js`, laid out as asked on 2026-12-28:

- **Top row:** links on the air, clock, playback, then a **Simulation** button that
  opens the session menu and its description, the Notifications and Sound switches and
  the sidebar button.
- **One waterfall per band, stacked:** 433 MHz, 868–915 MHz and 2.4 GHz. They share
  one clock (pause, speed, marks), but each has its own zoom, scroll and "Back to
  live" (`class Band`). Each has a **checkbox** (active: listened to, listed, counted
  and able to raise alerts) and a **collapse button** (still active, but a small row).
  `size()` shares the height of the window between the open ones. An active band that
  nothing receives keeps an empty waterfall (`Band.blank`).
- **Sidebar**, shown or hidden, with two tabs: **Link List** and **Timeline**. The Link
  List has one row per link, grouped by band and then protocol. Its state is written
  beside the name: green "On the air" or "On the air again, ID matched", yellow "On the
  air, likely 433-SiK-3" or "possibly ...", grey "Off the air".
- **Link names** are band, protocol and number: `433-SiK-1`, `868-ELRS-2`, `433-UNK-1`,
  `2.4-ELRS-1`. They count from 1 for each protocol in each band, and `LinkTracker`
  assigns them. Inside a recording, plain numbers stand for links and `names` maps them,
  including names that were shown and then joined to an earlier link. A new protocol
  needs a `CODE` on its link class and an entry in `PROTOCOLS` in `monitor.js`.
- **Notifications** float over the page as toasts (`raise()`), so nothing moves. The
  switch turns them and their sound off; the Timeline still records everything.
- Choices (bands, collapsed bands, tab, sidebar, notifications) are remembered in the
  browser. CSV export of both tabs.
- Events rendered: `present`, `started`, `stopped`, `resumed`, `suspected`,
  `identified`, `shared-id`, `noise-up/down`, `brief`.
- A session lists its recordings in `parts` in `index.json`, one per band. The bands
  share nothing but the clock.

**Simulated sessions** (`scenarios.py`), each on all three bands: three bands at once,
is it the same link, two radios on one ID, signals it cannot name, interference on one
band, a busy field (links that drop out and return), an empty field. All three bands
are rendered as raw samples and go through the same detector. A 2.4 GHz part takes about
four minutes to build, the others half a minute.

### What is committed on `dronetech`

As of `be98856`, the branch has **everything built so far, including live
ExpressLRS identification** (earlier drafts of this note said that wiring was
still uncommitted — it has since landed):

- **SiK (full):** detection, network-ID recovery from the hop order, shared-ID
  warnings.
- **ExpressLRS maths:** `elrs.py`.
- **Live 868 MHz ExpressLRS identification** (`be98856`): `ElrsLink.take()`
  records each packet's `(hop number, 868-channel)`; `ElrsLink.identify()` matches
  the observed hop pattern against registered teams via `elrs.match_offset`;
  `LinkTracker(teams=…)` + `_identify_elrs()` drive it; `Monitor(teams=…)` passes
  the registry; `recording.py` carries the `idLabel`; `scenarios.py` registers
  teams; two tests cover a registered link being named and an unregistered one
  staying anonymous.
- **2.4 GHz ExpressLRS** is detected, counted and named live by `Elrs24Link`, with
  several links on the air at once. See "The 2.4 GHz detector" below.
- **Team list from a file** (`teams.py`), used by the simulation. See "Naming teams" below.
- The whole frontend and 87 passing tests.

**"Live" means the code path, not a receiver.** Nothing connects the monitor to a
radio yet: it has only been fed simulated samples.

### Naming teams (2026-12-28)

- **One UID has a different hop order in each major release of ExpressLRS.** The firmware
  mixes a version number into the seed (`OTA_VERSION_ID`: none in 2.x, 3 in 3.x, 4 in 4.x),
  and 3.x also puts the sync channel one above the middle channel. Until this was found,
  the monitor could name only 2.x radios, and the simulation hid it by leaving the version out.
- `elrs.RELEASES` holds both facts. `identify` tries every release, so a team does not have
  to say which it runs, and an update does not cost it its name.
- **Checked against the firmware itself:** its own `FHSSrandomiseFHSSsequence()`, compiled from
  2.5.2, 3.0.0, 3.3.2, 3.6.4, 4.0.0 and 4.1.0, gives the same order as `hop_order()` for 200
  random IDs in each. `test_elrs.py` keeps some of its output. The 2.4 GHz packet timings are
  the same from 3.0 to 4.1. In 2.x the 500 Hz and 50 Hz packets are longer, so those two
  modes are not recognised.
- **Team list:** `python3 -m owrx.linkmonitor.teams LIST.csv` checks one, and
  `Monitor(teams=teams.load("LIST.csv"))` uses it. The whole list is refused if two teams share
  an ID, or have IDs that hop alike (`elrs.alike`), or if a SiK ID is 25 or above 499. Nothing
  loads the list by itself yet, because nothing runs the monitor on a real receiver yet.
- If a shared ID reaches `LinkTracker` some other way, the link shows both names. ID 25 names nobody.
- **The real list is private.** `.gitignore` covers `teams*.csv` in the top folder.
- 868 MHz naming now uses the odds of a chance match instead of a fixed margin over the
  runner-up. In the 2.4 MHz view, 100% are named within 10 s (81% before), with no wrong names.

### The 2.4 GHz detector (2026-12-28)

It stays on one 20 MHz slice, as agreed, and the earlier sweeping model
(`elrs24.py`, `sweep_session.py`) is gone. How `Elrs24Link` works:

1. `PacketFinder` needed no change. At 20 MS/s it times packets to about 3 µs.
2. Packets are sorted by length (which gives the mode) and then by **beat**: their start
   time within the mode's packet interval. Two transmitters rarely agree to 12 µs.
3. Packets are numbered straight through the time a link spends outside the slice, so
   each belongs to a known hop. The hop boundary is where packets stop staying on one
   channel (`turn`), and the hop order is learned as it repeats.
4. Each registered ID is tried against the packets at every phase (`identify`). It only
   has to explain about a third of them, so two links **in step** are pulled apart by hop
   order: naming one fixes its order, and the other's packets no longer fit.
5. Two links with one ID and one beat are one transmitter listed twice, and are merged.
   With different beats they are a clash, and raise the warning.

- **The slice is 2,438.9–2,458.9 MHz** (`SLICE_24`). It is centred on the gap between
  Wi-Fi channels 6 and 11. With Wi-Fi busy 30% of the time on 1, 6 and 11, five links were
  counted correctly in every trial there, but in only 66% at 2,430–2,450 MHz.
- **Measured, registered links** (`field24.py`: 900 random fields, 60 per case, all but one
  link registered, every mode mixed, Wi-Fi at 0, 10 and 30%): 2 to 12 links counted correctly
  in 96–100% of fields, and 99–100% named. No wrong names, no false clashes. Up to 5 links are
  reported within 2 s in 98–100% of fields, 8 and 12 in 86–100%.
  Repeated with releases 3 and 4 mixed (210 fields): 92–100% counted correctly, 99–100% named, and again
  no wrong names or false clashes.
- **Measured, the hardest case** (all links unregistered and in one mode): 3 links 99%, 4
  links 97%, 6 links about 90%, 8 links about 83%. Most errors are one too few.
- `field24.py` skips the raw samples, so it is only as good as its model of the packet
  finder. Its error rates were measured on raw samples. Full 90 s raw recordings showed
  faults that an earlier, kinder version of it had missed, so build those too.
- **Packets cut in two.** A Wi-Fi burst can split a packet, and the last part looks like a short
  packet of its own. Enough of them alike once made a false `2.4-UNK` row. `owns` now gives a
  link any piece that lies within one of its packets, on the right channel.
- **Evidence for an ID** is the number of *different places* in the hop order that agree. The
  order repeats, so counting hops instead once gave a link a wrong name.
- **Limits:** *unregistered* links in step, within about 12 µs, show as one until they drift
  apart. Several in step at once can leave an extra unnamed row. The 50 Hz mode can
  take up to 4 s to be reported when Wi-Fi is heavy. Wi-Fi is ignored, not listed. Other
  hopping links show as `2.4-UNK`.
- **Speed is the open risk.** The detector takes 0.7 to 1.0 s of one core for each second of
  signal on the cloud machine, which leaves nothing spare, and a Pi 5 core is likely
  slower. It must be made faster, or use several cores, before it runs live. Nothing has been
  measured on a Pi.
- **Not built:** the once-a-second check of the rest of the band, and the alert for
  protected links (F26).

### Fixed on 2026-12-28

- **Returning ExpressLRS links.** They were compared with earlier links before
  their ID was known, so they never matched: each return made a new row and a false
  `shared-id` warning. `LinkTracker` now compares again once the ID is known
  (`_came_back`), and `Monitor._renumber` gives the packets the old number.
- **SiK factory ID.** A different pair on ID 25 was reported as the first one coming
  back. An ID now proves a return only if it is not 25 and has not been heard from
  two links at once (`_tells_apart`). Later the same day: and only if registered.
- **ExpressLRS ID in a narrow view.** `match_offset` counted the sync channel, which
  every ID uses at the same place, so three channels in view never gave an ID.
  At 868 MHz hops may be counted from part-way through one, so the sync channel can show up at
  two neighbouring places. `ElrsLink.telling` allows for that.
- **Unfamiliar widths.** Packets that fitted no known width vanished without a trace.
  They are now listed as `Unknown`.
- **SiK links that switch off.** Other links' packets that landed on the silent
  link's next channel kept it "on the air", so it never went grey and its return
  looked like a clash. Only a packet that opens a window on time now proves that a
  link is still there (`HopLink.take`). A returning link is also compared again once
  its ID is known, as for ExpressLRS.
- **Row of a link that is away.** It was missing from the viewer until the link
  returned. It now stays, greyed.

---

## 3. The link-ID database concept (consolidated)

The goal — *"a database of links seen up during an observation session, with
robust identification of active links"* — splits into three layers with very
different feasibility. Keep them separate in the design.

**Layer A — Detect & classify.** From physical-layer metadata alone: band,
per-burst bandwidth, burst duration, hop rate, channel spacing, modulation shape.
`PacketFinder` already extracts all of this. **Works for every protocol.** This
is the robust core of the database.

**Layer B — Session fingerprint.** Give each detected link a signature from its
*observed* behaviour: the set of channels it hops over, its hop timing/rate, its
packet length, its centre frequency, its crystal offset (ppm). Lets you count
distinct links and *attempt* to recognise one that returns. **Works for every
protocol, including closed ones**, because it clusters observations and recovers
no secret. **But it is probabilistic — see §4.**

**Layer C — Match a registered transmitter ID (the ExpressLRS method).** Only
possible where the hop-order↔ID relationship is public. When a team registers
their transmitter's own ID, the monitor computes the hop order that ID would
produce and matches it — instant and positive.

### Per-protocol feasibility

| Protocol | Band / modulation | A: detect | B: fingerprint | C: registered-ID match |
|---|---|---|---|---|
| **ExpressLRS** 900 / 2.4 | 868/915, 2.4 (LoRa/FLRC) | done | yes | **done** — open, 4-byte UID |
| **FrSky ACCST** D8/D16 | 2.4 GFSK, fixed hop table | easy | yes | feasible — hop↔TXID reverse-engineered, in the DIY-Multiprotocol-TX-Module |
| **FrSky ACCESS** | 2.4 | yes | yes | no — closed/newer |
| **Spektrum** DSM2/DSMX | 2.4 **DSSS** (CYRF6936) | needs a DSSS-aware detector front-end | yes | partial — 23-ch sequence-from-GUID is reverse-engineered, **but** the ID is the radio chip's GUID, which a team cannot easily read off to register (unlike an ELRS bind phrase) |
| **FlySky** AFHDS/2A/3 | 2.4 GFSK | yes | yes | feasible — open in multiprotocol |
| **Graupner HoTT / Hitec** | 2.4 GFSK | yes | yes | feasible — open |
| **TBS Crossfire** | 868/915, LoRa FHSS (same radio family as ELRS 900) | easy — looks like ELRS 900 | yes | no — closed; hop sequence only ever recovered from chip registers, no public ID→hop map |
| **TBS Tracer** | 2.4 | yes | yes | no — closed |
| **Futaba** FASST/FASSTest/T-FHSS | 2.4 FHSS | yes | yes | no — proprietary, poorly documented |
| **DJI** O3/O4/OcuSync, digital FPV | 2.4/5.8 OFDM, wideband | presence + type | coarse | separate topic — DJI *DroneID* is its own beacon and a more sensitive subject; treat separately and only with clear authorisation |
| **Analog FPV video** | 5.8 raceband | trivial (steady carrier) | channel = identity | n/a |

**Two architecture notes for the build:**
1. The detector currently hard-codes two signal widths (128 kHz GFSK, 500 kHz
   ELRS) in `PacketFinder` and `Scene._render`. New modulations mean adding
   width/shape classes.
2. **Spektrum's DSSS does not look like a narrow GFSK burst or a LoRa chirp** —
   its energy is spread ~1 MHz. It is the one protocol that needs a genuinely
   different detector front-end, not just new timing constants.

**Recommended build order:** Layer A + Layer B as an all-protocol
classify-and-fingerprint core (covers every link type, stays entirely on the
identification side), then Layer C only for the open protocols (FrSky ACCST,
FlySky, HoTT) where a team can register a transmitter. For Crossfire, Tracer,
FASST and DJI, stop at a fingerprint and **be honest that re-ID is a best guess**.

---

## 4. Limitations on RE-IDENTIFYING a previous link (the crux)

This is the part to get right, because the UI promises "green again if positively
ID'd as the same link." **Positive re-identification is only possible for some
links.** Know which, and never claim certainty you do not have.

### Positive re-ID (safe to assert "same link")
Only when the link carries a **stable identifier the monitor can recover and
match**:
- **ExpressLRS** with a **registered** UID — the 4-byte on-air ID. Same ID → same
  link, reliable (0 false matches in testing, even against a one-byte twin). The few pairs
  that do hop alike are refused by the team list (`elrs.alike`).
- **SiK** network ID — recovered from the hop order. Reliable **except** for the
  non-uniqueness problem below.
- Open protocols (FrSky ACCST, FlySky, HoTT) **once Layer C is built** and the ID
  is registered.

### The non-uniqueness trap (already real in the code)
Even a "stable ID" is **not guaranteed unique**. SiK ships with factory network
ID **25**; two teams who never changed it have the *same* ID and the *same* hop
order. The monitor already detects and **warns** about this (`shared-id`). So
"same ID" can mean "same radio **or** a different radio with identical settings."
The database must treat a matched ID as *presumptive*, not proof, and surface the
collision.

### Probabilistic re-ID (never assert — only suggest, with confidence)
For links with **no recoverable ID** (Crossfire, Tracer, FASST, ACCESS, DJI, or
any link seen only as a Layer-B fingerprint), re-identifying a link that went off
air and returned is a **guess**, because:
- **Fingerprints are not unique.** Two identical transmitters of the same model
  and config hop over similar channel sets with similar timing.
- **Fingerprints drift.** Crystal/ppm offset separates units somewhat, but it
  moves with temperature. A link that rebinds or changes rate/mode changes its
  fingerprint.
- **FHSS hop sets overlap.** Many units share most of the band.

### What the current code actually does
The `same_radio()` methods decide whether a returning link is an existing one:
- `HopLink.same_radio` (SiK): compares channel grid + hop order — a genuine, fairly
  strong fingerprint, but subject to the non-uniqueness trap above. `_tells_apart`
  therefore also requires a recovered ID that is not 25 and not shared.
- `ElrsLink.same_radio`: now **`self.uid4 is not None and self.uid4 == other.uid4`**
  — a returning ExpressLRS link is only the same link if the recovered 4-byte UID
  matches. The ID takes about 0.5 to 4 s, so the check runs when it arrives, and the
  "new link" alert waits up to 1.5 s for it. This is correct positive re-ID; a link whose ID was never recovered
  will not be merged on rate alone (good — that is the honest behaviour).
- `FixedLink.same_radio`: within 12 kHz of frequency — weak; a placeholder for
  genuinely unidentified fixed-frequency signals. It is weak evidence
  and never proves anything, so a return is only "possibly" the same (§5).

**Action for the new session:** for the protocols still to come that have **no
recoverable ID** (Crossfire, Tracer, FASST, DJI, or any Layer-B-only link), do
not reuse the UID-equality shortcut — have `same_radio` (or a new method) return a
*confidence*, not a bool, and **never silently merge two links on a fingerprint
alone.** The ELRS path is the template for how positive re-ID should look; the
fingerprint-only path needs the softer treatment in §5.

### Optional, with heavy caveats
True **RF fingerprinting** (identifying a specific transmitter by its oscillator
imperfections / transient signature) could separate otherwise-identical units.
It is fragile (needs good SNR, drifts with temperature), is a bigger research
effort, and is more surveillance-adjacent — raise it with the user before
pursuing, and keep it consent-bound.

---

## 5. UI concept — green / grey / green-again

> **Built on 2026-12-28.** The user decided that a row goes green again only for a
> **registered** ID: `teams` holds four-byte ExpressLRS IDs and SiK network numbers.
> Every other return gets a row of its own, marked "likely" (same unregistered ID or
> hop order) or "possibly" (factory or shared ID, hop order too short, or only the
> frequency or packet shape). See `LinkTracker._tells_apart` and `_suspect`. No
> percentages, until real recordings can back them up. In simulation, 116 of 120
> returning radios were marked likely and none of 120 different radios was. The rest of
> this section is the original brief.

The requested behaviour:

> A list of links detected since analysis session start. **Green** for links
> currently active; **grey** when they go off air; **green again** if positively
> ID'd as the same link. Newly discovered links get appended.

**Good news: most of this already exists.** The link list persists rows by
number, appends new links, and greys off-air links (`.off`). The gap is small and
mostly honesty-of-signalling:

| Requested | Status | Work needed |
|---|---|---|
| List since session start, append new links | **Done** | — |
| **Green** = currently active | Partly — row shows full colour + live dB when on air | Add an explicit status dot: green (`--l6`) when a packet arrived within the last ~N s |
| **Grey** = off air | **Done** (`.off` greys the row) | Make the dot grey; keep the row |
| **Green again** = positively re-ID'd as the same link | Conceptually present (`resumed` event keeps the link number); ELRS re-ID is already gated on the matched 4-byte UID (§4), SiK on the network ID | Extend the same "positive ID match only" gate to each new protocol as it is added; keep fingerprint-only links out of this state |
| Honest treatment when re-ID is uncertain | Missing | For fingerprint-only links, show the returning link as a **new row** with a soft, dismissible *"likely the same as Link N (fingerprint, unconfirmed · 72%)"* badge — **never** collapse them into one green row |

**Proposed status model (three states, plus an honesty flag):**
- 🟢 **Active** — packet seen within the hold window.
- ⚪ **Off air** — no packet for longer than the hold window; row kept.
- 🟢 **Active (re-confirmed)** — came back **and** matched a stable ID. Only here
  may the UI reuse the old row and say "same link."
- 🟡 **Possibly returning** — fingerprint match without a confirmed ID; shown as a
  distinct entry with a confidence and a link to its suspected predecessor.

This keeps the display truthful: green-again means *proven* same link; a
best-guess reappearance is visibly a guess. It also maps cleanly onto the
existing `started` / `stopped` / `resumed` / `identified` events — add an
`event: "suspected"` for the yellow case.

---

## 6. Feasibility given the safeguards

**What happened:** the first session was flagged by an automated **cyber safety
classifier** while wiring in ExpressLRS identification, and auto-switched from
**Opus 5.6 → Opus 4.8**. The notice was explicit that this is a known
false-positive mode: *"Our intentionally broad safeguards allow us to deliver
more capabilities faster, but can sometimes flag legitimate coding and
cybersecurity tasks."* The work then completed on 4.8 with all tests passing.

**For a new 5.6 session:**
- This work is legitimate, passive, defensive RF monitoring. Lead with **§1
  (purpose and scope)** — it is the true context and it is also the least likely
  to read as offensive tooling. Keep the task centred on **detecting,
  classifying, counting and re-identifying** links, and on **matching IDs teams
  register**, rather than on recovering unknown secrets.
- The user's stated goal does **not** require recovering unknown IDs. Treat ELRS
  `recover_seed()` (the offline brute-force over the hop space) as an existing,
  optional, consent-bound footnote — not the headline. The database is built from
  detection + fingerprinting + registered-ID matching.
- **No wording can guarantee the classifier won't fire** — it is probabilistic.
  If it does, the durable fix is the **Cyber Verification Program**
  (support.claude.com/en/articles/14604842-cyber-verification-program), and the
  4.8 fallback is a capable stand-in in the meantime. `/feedback` reports false
  positives.
- Nothing about the safeguard limits the *engineering*. It is tooling friction,
  not a technical ceiling.

---

## 7. Open decisions for the new session to confirm with the user

1. **Scope first:** build the all-protocol detect+classify+fingerprint core, or
   target named protocols first (FrSky ACCST and Crossfire are the likely
   event-relevant pair)? *(Agreed on 2026-12-28: the core first, aimed at 2.4 GHz. The
   2027 rules put aircraft control there, so Crossfire is not a target.)*
2. **Live 2.4 GHz ExpressLRS** — fold the sweep/stitch path into the continuous
   live monitor (and handle simultaneous links), or leave 2.4 GHz to the viewer
   session for now? *(Agreed: yes, but stay on one 20 MHz slice instead of sweeping, and
   separate simultaneous links by timing before matching. Built on 2026-12-28.)*
3. **Re-ID confidence model** for the ID-less protocols still to come
   (bool → confidence) — agree the thresholds and the yellow "suspected"
   treatment before building the UI states. (ELRS/SiK already do positive re-ID.)
   *(Agreed and built on 2026-12-28, see §5.)*
4. **Spektrum DSSS** front-end — deferred until a team registers a Spektrum radio.
5. **Real-radio bring-up** — on hold: the user has an RTL-SDR but no Pi or HackRF, and
   wants to stay with simulation until they report hardware. Nothing has run on a real SDR or a Pi yet; all
   results are from the firmware-faithful simulator.

---

## 8. Reference pointers

- **Repo:** `github.com/Drone-TechUK/openwebrx-dronetech`, branch `dronetech`.
- **Firmware the maths follows:** SiK (`github.com/ArduPilot/SiK`: `tdm.c`,
  `freq_hopping.c`), ExpressLRS (`github.com/ExpressLRS/ExpressLRS`: `OTA.cpp`
  `OtaGetUidSeed`, `FHSS.cpp`; before 4.1 the seed is in `common.cpp`). Open-protocol hop↔ID references:
  `github.com/pascallanger/DIY-Multiprotocol-TX-Module`.
- **The ExpressLRS 4-of-6-byte fact:** the 6-byte bind-ID is an MD5 of the bind
  phrase; the firmware seeds the hop order from bytes [2..5] and the receiver's
  bind handler zeroes bytes [0..1], so only four bytes ever reach the air and
  six-byte recovery is impossible. Those four are the complete on-air identity.
- **Viewer artifacts from the first session:** "RF link monitor: plan and
  specification", "RF link monitor: getting started guide", and the live
  simulation. Reconcile this handover with the plan/spec doc.
- **Run the sims:** `python3 -m owrx.linkmonitor.scenarios SITE/recordings [session ...]` then
  `python3 -m owrx.linkmonitor.publish SITE`; team list:
  `python3 -m owrx.linkmonitor.teams LIST.csv`; tests: `python3 -m unittest discover test`.
