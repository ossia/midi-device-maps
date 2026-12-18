# tools

Five standalone Python 3 scripts, no dependencies outside the standard library.
All take `--help`.

| Script | What it does |
|---|---|
| `ardour2midimap.py` | Converts Ardour "Generic MIDI" binding maps into `.midimap.json` documents as specified by [`../spec/FORMAT.md`](../spec/FORMAT.md). |
| `cubase2midimap.py` | Converts Cubase Generic Remote exports (XML) into the same documents. |
| `midnam2midimap.py` | Converts MIDNAM instrument descriptions, one document per device mode. |
| `mixxx2midimap.py` | Converts Mixxx controller mappings (`*.midi.xml`). |
| `validate.py` | Checks `.midimap.json` documents against that spec. |

## ardour2midimap.py

```sh
# the whole Ardour corpus, with provenance from the checkout it came from
./ardour2midimap.py -o ../maps/ardour --upstream-repo /path/to/ardour \
    /path/to/ardour/share/midi_maps

# one file, to stdout
./ardour2midimap.py --stdout Arturia_KeyLab49.map

# machine-readable statistics and the list of everything dropped
./ardour2midimap.py -o out --report report.json /path/to/ardour/share/midi_maps
```

An input may be a `.map` file or a directory (every `*.map` in it is
converted); `Behringer_CMD-LC1` ships without the extension and has to be named
explicitly. Each input produces `OUTDIR/<stem>.midimap.json`.

Warnings — every binding dropped, and why — go to stderr. `-q` silences them,
`--report` collects them into JSON. Output is byte-for-byte reproducible: keys
are in a fixed order, controls are in document order, and nothing records when
the conversion ran.

### The mapping

Ardour's binding map says what a control *does in Ardour*; a device map says
what the control *is*. Everything below follows from that.

**Message.** `ctl`, `ctl-toggle` and `ctl-dial` become `cc`; `note` becomes
`note`; `pgm` becomes `program`; `pb` becomes `pitchbend`; `rpn`/`nrpn` become
`rpn`/`nrpn` with the 14-bit parameter split into `number` (MSB) and `lsb`.
`msg` is a raw hex message: it is decoded when it is a channel-voice message,
and dropped otherwise. `sysex` is always dropped.

**Encoders.** Ardour's four encoder attributes are four different relative
encodings. Taken from `libs/surfaces/generic_midi/midicontrollable.cc`:

| Ardour | behaviour | `value.encoding` |
|---|---|---|
| `enc-l` | `value & 0x40` set ⇒ decrement by `value & 0x3f` | `signed_bit` |
| `enc-r` | `value & 0x40` set ⇒ **in**crement by `value & 0x3f` | `signed_bit_2` |
| `enc-2` | `value > 0x40` ⇒ decrement by `0x7f - value` | `twos_complement` |
| `enc-b` | `0x40` is zero, above increments, below decrements | `binary_offset` |
| `rpn-delta`, `nrpn-delta` | signed 14-bit delta | `twos_complement` |

`enc-r` is signed-bit with the opposite sign convention, which `FORMAT.md`
names `signed_bit_2`: reading one as the other turns every knob backwards.
Nothing in the corpus uses `enc-r` or `enc-l`, so the distinction costs nothing
today and the next Novation map does not arrive silently reversed. Because the
encoding is read off Ardour's attribute names rather than stated by the source,
`source.notes` says so, as `FORMAT.md` requires.

**One control per address.** Bindings that share `(type, channel, number, lsb)`
are one physical control. That merges a press/release pair
(`msg="b0 37 7f"` + `msg="b0 37 00"`, which also yields `momentary: true`), the
two directions of an encoder sent as two fixed messages, and a knob bound to
four plugin parameters at once.

A program change is the exception: it addresses nothing, so it has no `number`
and its one data byte is the control's value. Two buttons that send different
program changes are therefore told apart by `value.sends`, not by an address.

**Values.** Bounds are written only where the message type does not already fix
them — 0–127 for `cc`, `note` velocity and `program`, −8192..8191 for
`pitchbend`, and no range at all for a relative encoder are the format's
defaults, and repeating them says nothing. `value.sends` carries the complete
set of data bytes a control is known to send, whenever every binding on the
address pins one: `[0, 127]` for a press/release pair, `[127]` for a
`msg="b0 2c 7f"` button, `[9]` for a program-change button. A control that also
carries a binding pinning nothing gets no `sends`, because the set would not be
complete — so the 38 controls whose `momentary` comes from Ardour's
`momentary="yes"` attribute have `momentary` without `sends`.

**Direction** is `in` throughout, because a binding map describes what the
hardware sends; the faders of a surface whose `DeviceInfo` declares
`motorised="yes"` are `both`. `FORMAT.md` asks a converter to say when it
derived this rather than read it, so `source.notes` does.

**Kind** is inferred from the Ardour target — gain/trim → `fader`,
pan/plugin parameter/EQ/send → `knob`, solo/mute/rec/select/transport/bank and
every `action=`/`function=` → `button` — and then overridden by physical
evidence: a binding written with `enc-*` or `*-delta` is an endless `encoder`
whatever it drives, and a note binding is a `pad` when the map's own words or
the target (a clip trigger) say so, a `key` when they say "key".

**Names**, in order of preference:

1. a trailing same-line comment, which is the map author's own label for the
   control (`<!-- Big Knob Push -->`, `<!-- REWD -->`); when that label opens
   with a bracketed legend, only the legend is kept
   (`<!-- [Button 3] transport Stop -->` is "Button 3");
2. a section comment that covers exactly one control — that is a label, not a
   section (`<!-- Volume knob -->`, `<!-- B + left -->`);
3. `<Kind> <n>`, where `n` is the `B<n>`/`S<n>` argument of the Ardour URI —
   the bank position is the physical position, so `/route/gain B3` is
   "Fader 3". Where those hints are absent or collide, controls of a kind are
   numbered sequentially in document order, taking the lowest free number.

Numbering runs per kind over the whole file, so names stay unique within a
group. `--no-comment-names` turns off 1 and 2 and numbers everything.

**Groups** come from the map's own section comments, which are the best
available hint at the hardware's layout. A comment is a heading only if it is
on its own line, short, and not part of a run of four or more consecutive
comment lines — that run is a prose preamble, and `page 4: send 3 level.` is
not a section. Attribution lines, dates, instructions, bullets and
commented-out bindings are filtered out. Failing all that, no group. A heading
that carries a colon of its own — `Bank B : Equalizer`, `Strip 9 : Master` —
becomes the array form `["Bank B", "Equalizer"]`, so the split into levels and
its whitespace are not left to whoever reads the file.

**Preset** is taken from the `name` attribute and from the comments *above the
first binding* — a remark next to binding 90 ("switch to user mode 1")
describes the device, it does not state a requirement. "Factory default" maps
to an absent `preset`, which is what absent means.

**Requires** is the counterpart for a reconfiguration that is not a selectable
name: "set the Solo, Mute and Record buttons to toggle in the Korg editor",
"configure all four scenes to be identical". The sentence that states it is
lifted out of the comments verbatim, since `FORMAT.md` wants the source's own
words, and is not repeated in `description` or `source.notes`. A document may
carry both fields; 13 of the 59 carry `requires`.

**Provenance.** `source` carries the upstream repository and the exact commit,
the sha256 and size of the bytes read, the licence (`GPL-2.0-or-later`, from
the Ardour project, established by its `COPYING`) with any copyright notice
found in the file verbatim, every
author — from `git log --follow` over the source file, plus any author the file
declares about itself with the verbatim line it came from — and the first and
last date the file was touched. `--upstream-repo` enables the git-derived half;
without it those fields are omitted rather than guessed. If the clone is
shallow, deepen it first (`git fetch --unshallow`), or the history is a single
commit and the authorship is wrong.

### What gets dropped

Per `FORMAT.md` rule 5, a control that cannot be expressed is dropped with a
warning and never approximated. The test is the message, not the name: a
transport button that sends CC 117 is an ordinary button and gets a hardware
name, while these have nothing here to become:

- `sysex=` bindings, and `msg=` holding a System message (`fa`, `fc`: MIDI
  real-time Start and Stop) — a System message addresses no control and is
  outside what this format describes, so the 23 of them in the corpus are
  recorded in `source.notes` with their bytes and their Ardour target;
- bindings with an empty or malformed `uri=`/`action=`/`ctl=` — they describe
  no control;
- bindings whose channel is outside 1–16 (some maps carry channel 0 or 17–24).

The last two are malformed rather than out of scope, so they stay warnings and
are not noted.

Bindings that are commented out in the source are ignored, not dropped: they
describe nothing.

### source.notes

Everything the source said that has no field of its own, in this order: the
map's own remarks; the `DeviceInfo` topology (`bank-size`, `threshold`), which
`FORMAT.md` deliberately gives no field; the System-message bindings that were
dropped; and the two inferences the spec asks a converter to declare, for
`direction` and for a relative `encoding`.

One entry is one remark, not one line. These maps hard-wrap a remark across
several consecutive comments, so lines are rejoined unless the previous one
finished a sentence, and a bullet, a changelog date, a blank line or a gap
between comments starts a new entry. A two-line list item is one entry; two
list items are two.

## cubase2midimap.py

```sh
# a directory of exports, named by hand because the format names no device
./cubase2midimap.py -o ../maps/cubase --manufacturer Behringer --model "BCF2000" \
    --match BCF2000 /path/to/exports

# one file, with provenance from the checkout it lives in
./cubase2midimap.py -o out --repo /path/to/repo --license-spdx NOASSERTION map.xml
```

An input may be a `.xml` file or a directory to scan. `--report FILE` writes the
drop list and the statistics as JSON, `-q` silences the per-file progress.

A Generic Remote export describes the *user's own* control labels and names no
manufacturer or model, so `FORMAT.md` has both omitted rather than guessed:
`--manufacturer`, `--model`, `--preset`, `--description` and `--match`
(repeatable) supply them when the operator knows them, and the file name is used
otherwise. `--preset-sysex` pairs a SysEx with `--preset` when a message is what
puts the device into the configuration; `--requires` states a reconfiguration
that is not a selectable preset, in the source's own words. `--repo` enables
`source.upstream`, `source.authors` and `source.dates`; `--upstream-project`,
`--upstream-url` and `--upstream-ref` override what is detected.
`--license-spdx` defaults to `NOASSERTION` — an export is the user's own file
and carries no grant — `--license-from` says how the licence was established,
and `--license-path` (a repository-relative licence file, for
`--license-from "upstream project"`) or `--license-url` says where. `--notes`
appends to `source.notes`.

**Redistribution.** `FORMAT.md` rule 8 is the converter's job, not a cleanup
afterwards: `--quarantine-dir DIR` sends every document whose `license.spdx` is
`NOASSERTION` there instead of to `-o`, so re-running can never promote an
unlicensed document into the published set. Without the flag they go to `-o`
and each one warns. The corpus in this repository is generated with

```sh
./cubase2midimap.py -o ../maps/cubase --quarantine-dir ../quarantine/cubase-unlicensed ...
```

**Fixtures.** `fixtures/cubase/` holds two hand-written Generic Remote exports
and the documents they produce, side by side. They exercise message types and
flag combinations the real corpus covers thinly — pitch bend, program change,
channel and polyphonic aftertouch, Transmit-only, Receive+Transmit, Pickup, both
bank flag bits, and two entries that must be dropped rather than approximated.
They describe no real product, assert no licence, and are deliberately *not*
under `maps/`, which holds only publishable device descriptions. Regenerate them
in place, without `--quarantine-dir`:

```sh
./cubase2midimap.py -o fixtures/cubase fixtures/cubase/*.xml
```

## midnam2midimap.py

```sh
# the whole MIDNAM corpus of a checkout
./midnam2midimap.py -o ../maps/midnam --upstream-repo /path/to/repo \
    --upstream-path share/patchfiles /path/to/repo/share/patchfiles

# keep the files whose licence cannot be asserted out of the published set
./midnam2midimap.py -o out --noassertion-file noassertion.tsv --warnings-file dropped.tsv in/
```

`-o/--output` is required; inputs are `.midnam` files or directories to scan.
One document per (file × `CustomDeviceMode`); the mode name becomes `preset`,
except for the placeholders `Mode 1`, `Mode 2`, `Default` and `PLAY` in a
single-mode file, which name no real configuration. Everything emitted has
`direction: "out"` — a MIDNAM says what an instrument responds to, not what it
sends.

`--no-bank-field` drops every program control that needs a bank select instead
of emitting `message.bank`; `--no-patch-notes` drops the note-name lists
attached to individual patches instead of grouping them by patch.
`--upstream-path` is repeatable, and earlier historical paths make renames
followable (the first is used for `upstream.path`).

**Licensing.** An `<Author>` string that attributes the data to a third party —
Mark of the Unicorn, FreeMIDI, Digidesign, a Waldorf original, the CherryPicker
generator — yields `license.spdx` `NOASSERTION` with the raw string in
`license.notices`, because the redistributing project's licence cannot be
asserted over content it says it did not write (`FORMAT.md`, metadata rule 6).
`--license` sets the project licence (default `GPL-2.0-or-later`) and
`--license-inherit` turns that carve-out off. `--noassertion-file` lists the
files marked `NOASSERTION` and why, as TSV; `--warnings-file` lists every
dropped item.

## mixxx2midimap.py

```sh
./mixxx2midimap.py -o ../maps/mixxx --repo /path/to/mixxx /path/to/mixxx/res/controllers
./mixxx2midimap.py -o out --report report.json one-controller.midi.xml
```

Inputs are `*.midi.xml` files or directories to scan. `--report FILE` writes the
drop list and the statistics as JSON, `-q` silences the per-file progress.
`--repo` enables `source.upstream`, `source.authors` (from git) and
`source.dates`, with `--upstream-project`, `--upstream-url` and `--upstream-ref`
to override what is detected. Mixxx mappings are `GPL-2.0-or-later`, and that is
what each output records unless `--license-spdx`/`--license-from` say otherwise.
`--license-path` defaults to `LICENSE`, which is where Mixxx actually keeps the
licence text; its `COPYING` is a three-line pointer at that file.

Use a full clone. A shallow one has a single commit, so `git log --follow`
reports the tip's author and date rather than the file's, and the output
misattributes the work without saying anything.

**Names that restate their group.** A name and its group are both levels of
one address, so a name that opens with its own group says the same thing twice
— group `Deck 1` with name `Ch1 THRU` is /Deck 1/Ch1 THRU. The leading
restatement is taken off, case-insensitively, wherever the group's words end
on a separator — `Filter: Cutoff` and `Fader 1` under `Fader` become `Cutoff`
and `1`, while `LFO1 Rate` under `LFO` keeps its name, because there the
prefix runs into the middle of a word and says *which* LFO. Taking one level
off can uncover the next, so it runs until nothing more is restated. A first
word that was lower-case only because it began mid-name is capitalised;
nothing else about the source's casing is touched. Two guards hold it back:
nothing is stripped when nothing would be left, and nothing is stripped when
the result would collide with another control in the same group — there every
name in the clash keeps the one it had, since a silent collision is worse than
a redundant name and which of them "won" would otherwise be decided by
document order. The group levels here are this converter's own words, so a
synonym restates the group just as literally as the words themselves: `Ch1`,
`Channel 1`, `Chan1` and `Deck1` are all `Deck 1`, and `Sampler1` is `Sampler
1`. The number has to be the group's own — `Sampler 1` in group `Deck 1` names
a different thing, not the same one twice. **461** of the corpus's names lose
a restatement.

**Encoders.** Mixxx's eight relative `<options>` are not one encoding.
`rot64`, `rot64inv`, `rot64fast` and `spread64` centre on 64, which is
`binary_offset`; `diff`, `selectknob`, `hercjog` and `hercjogfast` read the byte
as a 7-bit signed value, which is `twos_complement`. Both are read off Mixxx's
own `MidiController::computeValue` rather than inferred. `rot64inv` counts the
same delta backwards and the format has no identifier for that, so the inversion
is stated in the control's `description`.

**What is read out of the JavaScript.** The mapping's scripts are not converted,
but two things in them are statements about the hardware rather than about
Mixxx, and both are read from the text and recorded in `source.notes`: a handler
that decodes `value & 0x40` is a relative encoder, and whether it is
`signed_bit`, `signed_bit_2` or (when it goes on to subtract `0x80`)
`twos_complement` follows from what the set bit means; and a literal SysEx sent
from `init()` that the script's own comment describes as configuring the device
becomes `preset.sysex`. A query, a poll, a keep-alive, a Universal SysEx, and
anything the script says nothing about are not presets — they are noted and go
no further.

## csi2midimap.py

```sh
# the surface templates a CSI install ships, with provenance from the checkout
./csi2midimap.py -o ../maps/csi --repo /path/to/CSI_Install \
    /path/to/CSI_Install/CSI/Surfaces

# a template extracted from an archive the repository tracks
./csi2midimap.py -o ../maps/csi --repo /path/to/CSI_Install \
    --upstream-path "Older Versions/CSI v1_0.zip" RolandA800.mst

# one file, to stdout
./csi2midimap.py --stdout Nanokontrol2/Surface.txt
```

Inputs are `.mst` files, `Surface.txt` files, or directories to scan. The
output is named for the template's own stem, or for its parent directory when
the file is called `Surface.txt` — CSI 3 and later name the device with the
folder and call every template inside it the same thing. `--report FILE`
writes the drop list and the statistics as JSON, `-q` silences the per-file
progress.

CSI splits its configuration into a **surface template**, which says what the
hardware is, and **zone files**, which say what each control does in REAPER.
Only the template is converted; the zone layer is the DAW binding layer that
`FORMAT.md` rule 3 exists to undo. That is why this source needs almost none
of that undoing: `Widget Fader1 / Fader14Bit e0 7f 7f` names a fader and gives
the bytes it sends, and CSI's own documentation says a template "doesn't
specify anything about behavior, just surface capabilities".

**Licensing.** No CSI template repository states a licence, so `license.spdx`
is `NOASSERTION` and each document carries the rule 8 determination
`redistribution: "factual-documentation"` — a template states which byte a
fader sends, which is a fact about the hardware and not anyone's authorship.
`--no-redistribution` withholds that determination and `--quarantine-dir`
sends the documents that lack it somewhere other than `-o`. `--license-spdx`,
`--license-from`, `--license-path` and `--license-url` cover the repositories
that do state one — `KrisBash/ReaperCSINano` is MIT. Attribution is
unaffected: `authors` carries every author `git log --follow` names for the
file, plus any the file declares about itself ("by Michael Bodenbach", "Files
provided by Freex"), verbatim.

**Names that restate their group.** A name and its group are both levels of
one address, so a name that opens with its own group says the same thing twice
— group `FADER` with name `Fader Touch` is /FADER/Fader Touch. The leading
restatement is taken off, case-insensitively, wherever the group's words end
on a separator — `Filter: Cutoff` and `Fader 1` under `Fader` become `Cutoff`
and `1`, while `LFO1 Rate` under `LFO` keeps its name, because there the
prefix runs into the middle of a word and says *which* LFO. Taking one level
off can uncover the next, so it runs until nothing more is restated. A first
word that was lower-case only because it began mid-name is capitalised;
nothing else about the source's casing is touched. Two guards hold it back:
nothing is stripped when nothing would be left, and nothing is stripped when
the result would collide with another control in the same group — there every
name in the clash keeps the one it had, since a silent collision is worse than
a redundant name and which of them "won" would otherwise be decided by
document order. **21** of the corpus's names lose one.

**Encoders.** CSI's plain `Encoder` decodes `(value & 0x3f)` negated when
`value & 0x40` is set, which is `signed_bit`. Where a template states an
acceleration list — its own `[ > 01-0f < 41-4f ]`, or the file's
`AccelerationValues` block for the widget's class — the encoding is read off
that list rather than assumed: increments clear of bit 0x40 with decrements
above it is `signed_bit`, the reverse is `signed_bit_2`, and a list that
splits any other way names no encoding this format has, so the control is
dropped. `Encoder7Bit` is not relative at all — the wire carries an absolute
0-127 and CSI derives the delta by comparing successive values.

**Feedback.** Only the processors that put their stated bytes on the wire are
converted: `FB_TwoState`, `FB_Fader7Bit`, `FB_Fader14Bit`, the Console 1
meters. `FB_Encoder` drives an MCU-style LED ring, which CSI writes at the
encoder's CC number **plus 0x20**, so that is the `feedback` address rather
than the one the template states. Everything else — every RGB processor,
which sends four messages or a SysEx; the SCE24 and Asparion families; every
display and meter addressed by slot index — has its message built in CSI's C++
rather than stated in the file, so there is nothing to convert and it is
dropped and counted in `source.notes`.

**What else is dropped.** OSC surfaces, whose controls are addresses and not
MIDI messages; the handful of OSC-addressed virtual widgets a MIDI surface may
also carry; and a template byte-identical to one already converted, because
two devices cannot share a template and publishing the copy under the other
folder's name would describe the wrong hardware.

**Manufacturer and model** are not in a template — the folder around it
carries the model, and nothing carries the manufacturer. `DEVICES`, a table in
the converter, supplies both from that folder name; it is the operator's
reading of the hardware and not a claim the source makes, and every document
built with it says so in `source.notes`. `--no-device-table` turns it off, and
`--manufacturer`, `--model`, `--preset` and `--requires` override it for one
run. A stem the table does not know yields a document with neither field,
which `FORMAT.md` prefers to a guess.

## midiguide2midimap.py

```sh
# the whole dataset, with provenance from a checkout of the upstream repository
./midiguide2midimap.py -o ../maps/midi-guide \
    --upstream-repo /path/to/pencilresearch/midi \
    /path/to/pencilresearch/midi

# an installed copy converted against a checkout kept somewhere else
./midiguide2midimap.py -o ../maps/midi-guide \
    --upstream-repo ~/src/midi ~/packages/midi-guide

# one device, to stdout
./midiguide2midimap.py --stdout "Moog/Subsequent 37.csv"
```

Inputs are MIDI Guide CSV files or directories to scan; the output is named
`<Manufacturer>_<Device>.midimap.json`. `--report FILE` writes the per-device
counts and the whole drop list as JSON, `-q` silences the per-row warnings.
The current dataset yields **413 devices and 30814 controls**, and 0 errors
from `validate.py`.

MIDI Guide is an instrument dataset, not a controller one, so almost none of
rule 3's undoing applies: `parameter_name` is already the manufacturer's own
word for the parameter and passes through with only its whitespace
normalised. `direction` is `out` and `kind` is `parameter` for every CC and
NRPN control, and `pad` for a note trigger; both are derived and say so in
`source.notes`.

**Names that restate their group.** A name and its group are both levels of
one address, so a name that opens with its own group says the same thing twice
— group `Amp` with name `AMP Lfo2amt` is /Amp/AMP Lfo2amt. The leading
restatement is taken off, case-insensitively, wherever the group's words end
on a separator — `Filter: Cutoff` and `Fader 1` under `Fader` become `Cutoff`
and `1`, while `LFO1 Rate` under `LFO` keeps its name, because there the
prefix runs into the middle of a word and says *which* LFO. Taking one level
off can uncover the next, so it runs until nothing more is restated. A first
word that was lower-case only because it began mid-name is capitalised;
nothing else about the source's casing is touched. Two guards hold it back:
nothing is stripped when nothing would be left, and nothing is stripped when
the result would collide with another control in the same group — there every
name in the clash keeps the one it had, since a silent collision is worse than
a redundant name and which of them "won" would otherwise be decided by
document order. **7828** of the dataset's names lose one, and 50 of the whole
corpus become a bare index under a named group, which is the cleanest name
available when the source gives no other.

**Two files, one device.** `<Device>.csv` holds the CCs and NRPNs and
`<Device>.triggers.csv` the note-triggered sounds; they describe one device in
one configuration, so they become one document. `source.file` names only one
file, so the triggers file's own sha256 and size go in `source.notes` and
`source.authors` merges the `git log --follow` of both — a share-alike licence
makes dropping half the credits a licence problem and not a cosmetic one.
Four devices in the dataset have only a triggers file.

**One row is one to three controls.** A control carries one message and the
CSV packs up to three addresses into a row:

- `cc_msb` is a `cc`, or a `cc14` when `cc_lsb` is the low half of one 14-bit
  number. The **range decides which, not the column**: the dataset uses
  `cc_lsb` both for a genuine 14-bit pair and for a second, unrelated CC on
  the same row — `Bank select` carries `cc_msb 0, cc_lsb 32, 0..127` and
  `Data entry` carries `0..16383` — so `cc_lsb` is a 14-bit half only where
  `cc_max_value` exceeds 127 (243 rows), and is otherwise a second `cc`
  control of its own, named with an `LSB` qualifier (347 rows). Reading the
  second as the first would turn two independent CCs into one broken 14-bit
  control.
- `nrpn_msb`/`nrpn_lsb` is an `nrpn`. A row stating both a CC and an NRPN
  (1894 of them) becomes **two controls**, not one: the format writes one
  address per control, and the two are not interchangeable — 425 of those rows
  give the CC and the NRPN different value ranges, which is a different
  resolution and a different control. The NRPN's name carries an `(NRPN)`
  qualifier so the pair can share a group.
- A row with neither a CC number nor both halves of an NRPN number addresses
  nothing and is dropped under rule 5, counted in `source.notes`. There are 25
  in the current dataset, and nothing else is dropped.

**Usage.** The `usage` column is the dataset's own grammar, and the reader
follows `parseUsage` in score's `Protocols/MIDIGuide/MidiGuideMap.cpp`: a
field that does not conform is refused whole rather than naming the wrong
values. A single value or a `-` range names every value in it and becomes a
`value.labels` entry; a `~` range is continuous and has no single value to
name, so it becomes no label. The field is attached to whichever of the row's
controls has a range wide enough to hold it — several devices document the
NRPN's 14-bit enumeration on a row whose CC is 7-bit — and a field whose
ranges overlap each other (59 rows, all dataset typos) yields no labels at
all. Whenever a field is not fully expressed as labels, **the field itself is
carried verbatim in the control's `description`** — including where it also
became a `scale`, since the source's own wording is cheap to keep.

**Scale.** A `~` range's label is very often not prose but the parameter's
logical range: the control sends 0-127 while the parameter reads `-64 to
+63`, `0-100`, `-24 to +24 semitones`, or `Near-instant to slowest`. That is
`value.scale`, and **it never changes what is sent** — `value.min`/`max` stay
the wire values and the scale is only what a host shows.

A scale is read only from a usage field that is continuous end to end *and*
covers the whole of the control's range, because a scale describes a range
and not a fragment of one; a field with any `-` range in it becomes `labels`
and no scale, which is also what keeps the two from ever appearing together.
`min`/`max` are used where both ends are numbers agreeing on one unit
(`-12dB to +18dB`, `between -10 and +10`, the bare `0-100`), `from`/`to`
where the source names the ends (`Open to closed`, `128' to 1/2'`) or states
two ends whose units would have to be converted to become one range (`0ms to
45s`, `96 kHz to 750 Hz`) — converting those is exactly what this field must
not do. `unit` is written back as the source spelled it and only where the
trailing word is a unit, so `semitone` and `semitones`, `cent` and `cents`,
`%` and `percent` all survive as themselves and `-63 to +63 intensity` scales
-63..63 with no unit at all. `min` may exceed `max` and is not normalised:
`200Hz to 0.4Hz` and `32-bit to 4-bit` count backwards and say so.

The reading is deliberately narrow, because a label misread is a parameter
displayed in units it does not have while a label refused costs nothing — it
is already in `description`. A label is refused when it runs through a
preposition (`Length up to 64 notes`, `Select from pattern 1 to 24`), when it
opens with an imperative (`Save to preset slot`), when it names three stops
rather than two (`Sine to saw to pulse`), or when it carries a bracket or a
colon. Of the 1,680 wholly continuous rows, **554 yield a scale** (255
numeric, 299 named) over 44 devices; the other 1,126 are labels like
`Amount`, `Level`, `Decay time` and `MIDI note number`, which restate the
parameter and state no scale at all.

**What the format cannot hold.** `message.channel` is `null` on every CC and
NRPN control: the CSV states no channel for a parameter, which is "whichever
channel the device is set to". About a thousand `notes` cells narrow that in
prose ("Only responds on MIDI channel 4", "Received on MIDI channel+1"); those
are carried in the control's `description` and not parsed into an address,
since reading a channel out of free prose is how a map gets a silent wrong
one. `parameter_description` and `notes` share the one prose field the format
has, joined into a line.

**Collisions.** The dataset says outright that a CC may repeat: if one CC
controls different things in different device modes, each behaviour is its own
row. The format's discriminator is `when`, which conditions a control on a
program number the CSV never states, so those rows land on one address with
nothing but their `section` to separate them — 1518 such groups over 76
devices, every one of them a warning `validate.py` raises and none of them
avoidable without inventing a program number. Where two of them would also
share a name inside one group, a qualifier naming the address is appended
(`Routable parameter (CC 16)`), since the address is the one thing that tells
them apart.

**Licensing.** The dataset is CC BY-SA 4.0 (`from: "upstream project"`, `path:
"LICENSE"`), which makes attribution a condition of redistribution: every
document carries every author `git log --follow` names for both of its source
files, with commit counts and first and last dates. The dataset's README also
states that "the portions of this dataset that refer to specific devices may
be owned by the devices' respective manufacturers", and that sentence travels
verbatim in every document's `source.notes`.

**Reproducibility.** `--upstream-repo` supplies `source.upstream.commit` and
the authorship; without it both are omitted rather than invented. The
converter checks the bytes it read against the blob at that commit and, where
they differ, omits the commit and says so in `source.notes` instead of pinning
a commit the input does not match. `manufacturer` and `model` come from the
file's path, which is also its repository path, and not from the
`manufacturer` and `device` columns, which a couple of files spell differently
under Unicode normalization.

## validate.py

```sh
./validate.py ../maps ../quarantine       # directories, searched recursively
./validate.py --strict one.midimap.json   # warnings become errors
./validate.py -e ../maps/mixxx            # errors only; warnings still counted
./validate.py -q ../maps                  # only the summary line
```

Every problem is printed as `path: where: what`, where `where` is the JSON path
of the offending value (`controls[12]`, `source.license`, `preset.sysex`). The
exit status is 1 if any document has an error.

An **error** is a document the spec forbids. A **warning** is one it allows but
that is worth a second look: a licence claim nothing says where to check, a
device with no `manufacturer`/`model` that can never be matched to a port, a
one-element `channel`, `when` or `sysex` array, an unknown field, a `value.max` outside the message
type's natural range, a document whose `controls` array is empty.

**Document.** `format` exactly `score.midi-device/1`; `source` and `controls`
present; `manufacturer` and `model` non-empty when present, and only warned
about when absent, because a source may genuinely not name the device. `preset`
is a string or a `{name, sysex}` object with at least one member. A `sysex` is
lowercase two-digit hex bytes separated by single spaces, starting `f0` and
ending `f7`, with no byte between them above `0x7f` — or an array of such
messages when the device needs a sequence to enter the mode. `??` stands for a
byte that depends on the individual unit rather than the model (a SysEx device
ID the host fills in): it is accepted anywhere but at the two ends, and being
unknown it is not checked against `0x80`. `requires` and
`description` are non-empty strings, `match` a non-empty array of them —
deriving `match` from `manufacturer` and `model` is explicitly allowed, so it is
not warned about.

**Control.** `name`, `kind`, `direction`, `message` and `value` present; `kind`
and `direction` from their enumerations; `description` one line. `group` is a
string, which nests on `:`, or an array whose members are levels taken
literally — `["Group 1: ( Pan 1 / CH 1 )"]` is one level, not two; whitespace
around a `:` in the string form is insignificant, so `"Bank B : Equalizer"` and
`"Bank B:Equalizer"` are one group. `when` names a `program` 0-127 and
optionally a `bank`, or is an array of such conditions — the control exists
while any one holds — which must be non-empty and must not repeat a condition. Names are distinct within a group,
compared **exactly**: `WoodblockL` and `WoodBlockL` are two different pads, and
flattening the case would lose one. `"A:B"` and `["A","B"]` are the same group.

**message.** `type` from its enumeration. `channel` is 1-16, `null`, or an array
of channels that must be non-empty, duplicate-free and sorted ascending, since
the output has to be deterministic; a one-element array is a warning. `number`
is an address, so it must be absent for `pitchbend`, `aftertouch` and `program`,
and present for `cc`, `cc14`, `nrpn`, `rpn` and `poly_aftertouch`. `range`
belongs to a `note` alone, where exactly one of `number` and `range` is present.
`bank` belongs to a `program` alone and carries an `msb` and/or an `lsb`, each
0-127. `feedback` is checked as a message too.

**value.** `mode` is `absolute` or `relative`; `encoding` — including
`signed_bit_2` — is required exactly when the mode is relative. `min` and `max`
must be *absent* when it is: a delta's range is fixed by the encoding. They may
be absent otherwise, meaning the message type's natural range — 0-127, or
0-16383 for `cc14`, `nrpn`, `rpn` and `pitchbend`, which is 14-bit unsigned on
the wire and marked `bipolar` rather than renumbered — and a value outside that range is
a warning. `sends` is a
non-empty ascending duplicate-free array within that range, and carries a
warning alongside `min`/`max`, which says two different things about one
control. `labels` must not overlap, must lie within 0-127 on a `program`, and are warned
about when they fall outside the natural range of any other message type.
`momentary` appears only on buttons, pads and keys; `inverted` and `pickup` are
booleans.

**Provenance** (the obligations of "Rules for metadata"): `source.format`,
`source.file`, `source.license` and `source.converter` present; `file.sha256` 64
hex characters and `file.bytes` a non-negative integer; `license.spdx` a
plausible SPDX identifier or `NOASSERTION`. `license` carries at most one of
`path` and `url`, and the one its `from` calls for — a repository-relative path
or a URL for `upstream project`, neither for `file header`, where the evidence
belongs in `notices`; a mismatch is a warning, because an unverifiable licence
claim is a quality problem rather than a malformed document. `upstream.commit`
is a full 40-character SHA alongside `project`, `url` and `path`; every
`from: "git"` author carries `name`, `commits`, `first` and `last`, and every
`from: "declared"` author carries `verbatim` and may omit `name`, because one
declared string can name three parties and picking one drops two. `dates` are
ISO `YYYY-MM-DD`; `notes` is a string or an array of strings. Finally, no field
anywhere holds a timestamp of the conversion itself, which would stop re-runs
from diffing cleanly — verbatim text (`notices`, `verbatim`, `notes`,
`description`, `requires`) is exempt, since a timestamp there is the source's.
