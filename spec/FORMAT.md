# score MIDI device map, version 1

A static description of one MIDI device in one configuration: what each of its
controls sends, what it accepts back, and what the values mean.

Two kinds of device fit the same description, because the difference between
them is direction, not structure:

- an **instrument** — a synth that responds to CC and NRPN. The MIDI Guide
  dataset (`pencilresearch/midi`) is a source of these.
- a **controller** — a keyboard or surface that sends CC and notes from knobs,
  faders and pads. DAW binding files are a source of these.

`in-memory`: `Protocols::MIDIDevices::DeviceMap`. `on disk`: JSON, one object
per device-and-configuration, extension `.midimap.json`.

## Why JSON and not the MIDI Guide CSV

The CSV is flat, and three things here are not: a control's named value ranges,
its feedback message when that differs from what it sends, and a note range.
CSV also has nowhere to put the two facts a controller description turns on —
the kind of physical control, and whether an encoder is absolute or relative.

## What this format does not describe

A control here is a channel-voice message with an address. System common,
system real-time (MIDI clock, Start/Stop), MMC and SysEx are deliberately out
of scope: they address no control, they are not per-channel, and a host has to
implement each by name rather than by reading a map. A binding that sends one
of them is dropped under rule 5, and what it was goes in `source.notes`.

The one exception is a SysEx message that *establishes the configuration* the
document describes rather than being a control of its own. That belongs in
`preset.sysex`.

## Document

```json
{
  "format": "score.midi-device/1",
  "manufacturer": "Arturia",
  "model": "MiniLab mkII",
  "preset": "Factory preset 1",
  "requires": "Reconfigure the record button from Momentary to Toggle.",
  "description": "Works with the device's factory settings.",
  "match": ["MiniLab mkII", "Arturia MiniLab"],
  "source": { ... },
  "controls": [ ... ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | Exactly `score.midi-device/1`. |
| `manufacturer`, `model` | when known | As printed on the hardware. A source may genuinely not name the device — a Cubase Generic Remote export describes only the user's own control labels — in which case omit them rather than writing a placeholder. A document without them can still be chosen by hand, but can never be matched to a port automatically. |
| `preset` | no | The device configuration this describes, as a *name* the user can select on the hardware. Absent means the factory default. **State it whenever the source says so** — most DAW binding maps are written against one preset, not the default. Either a string, or an object (below). |
| `requires` | no | A reconfiguration the map depends on that is not a selectable preset: "set the Solo buttons to toggle in the Korg editor", "configure all four scenes identically". Prose, in the source's own words. Distinct from `preset`, which is a name; a document may carry both. |
| `description` | no | What the source file says about the device or the mapping, in its own words. |
| `match` | no | Substrings to match against a live port's name, most specific first. May be *derived* from `manufacturer` and `model` when the source states no port name — matching is a heuristic applied to a string the user can see, not a claim about the wire, so rule 1 does not bite. |
| `source` | yes | Where this came from, who wrote it, and under what licence. See below. |
| `controls` | yes | The controls, in the order they should appear in the tree. |

### preset as an object

```json
"preset": {
  "name": "User mode 1",
  "sysex": "f0 00 20 6b 7f 42 02 00 00 01 f7"
}
```

Both members are optional, but one must be present. `sysex` is what puts the
device into this configuration: lowercase hex bytes separated by spaces,
`f0`…`f7` inclusive, or an **array** of such strings when the device needs a
sequence and sending only the first would not enter the mode. A byte that
depends on the individual unit rather than the model — a SysEx device ID — is
written `??`, which a host must fill in before sending; a document is still
worth having when the only unknown is which unit it is addressed to. A host may
offer to send this; it is not a control and never appears in `controls`. The plain string form is shorthand for
`{ "name": ... }` and is the normal case.

## source

Every document is derived from someone else's work, most of it copyleft. This
object is what makes the derivation honest: it carries attribution, the licence
that governs redistribution, and enough provenance to reproduce the conversion
or to notice that the upstream file has moved on.

```json
"source": {
  "format": "ardour-midi-binding-map",
  "upstream": {
    "project": "Ardour",
    "url": "https://github.com/Ardour/ardour",
    "commit": "9f1c0a3e5b7d2f4a6c8e0b1d3f5a7c9e1b3d5f70",
    "path": "share/midi_maps/Arturia_KeyLab49.map",
    "ref": "master"
  },
  "file": { "name": "Arturia_KeyLab49.map", "sha256": "e3b0c442...", "bytes": 4096 },
  "license": {
    "spdx": "GPL-2.0-or-later",
    "from": "upstream project",
    "path": "COPYING",
    "notices": [
      "Copyright (C) 2013 Paul Davis",
      "This program is free software; you can redistribute it ..."
    ]
  },
  "authors": [
    { "name": "Jane Doe", "email": "jane@example.org", "commits": 4,
      "first": "2013-05-02", "last": "2021-09-14", "from": "git" },
    { "from": "declared",
      "verbatim": "Mark of the Unicorn - converted from FreeMIDI (Adapted by Harrison Consoles)" }
  ],
  "dates": { "created": "2013-05-02", "modified": "2021-09-14" },
  "links": { "forums": "https://...", "manual": "...", "wiki": "..." },
  "converter": { "name": "ardour2midimap", "version": "1" },
  "notes": ["Transport control is available through MMC.",
            "DeviceInfo bank-size=8."]
}
```

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | The source format this was converted from: `ardour-midi-binding-map`, `mixxx-controller-mapping`, `midnam`, `cubase-generic-remote`, `midi-guide-csv`, `csi-surface-template`. |
| `upstream` | when the source is a public repository | `project`, `url`, `commit` (the full SHA actually converted), `path` within the repository, and the `ref` it was fetched from. The commit is what makes a conversion reproducible and what tells you the upstream file has changed. |
| `file` | yes | `name`, `sha256` of the exact bytes converted, and `bytes`. The hash detects an upstream edit even without a repository. |
| `license` | yes | `spdx` is an SPDX identifier, or `"NOASSERTION"` when it genuinely cannot be determined — never a guess. `redistribution` is present only on a `NOASSERTION` document that is published anyway: `factual-documentation` records the determination of rule 8, that the content states facts about hardware rather than anyone's authorship. Its absence on a `NOASSERTION` document means the document is not published. `from` says how it was established: `upstream project`, `file header`, `declared`. `path` or `url` says *where*, so the claim is checkable: the repository-relative path of the licence file for `upstream project`, and omitted for `file header`, where the evidence is in `notices`. `notices` holds copyright and permission notices found in the source, **verbatim**. |
| `authors` | when any can be determined | Everyone credited. `from` is `git` for authorship taken from the source repository's history, or `declared` for a name the file states about itself. Git entries carry `name`, `commits`, `first` and `last`. Declared entries carry `verbatim`, the exact string the file gave, and `name` **only when the string names one party**: `Mark of the Unicorn - converted from FreeMIDI (Adapted by Harrison Consoles)` names three, and picking one drops two. |
| `dates` | no | `created` and `modified` for the source file, ISO 8601 dates, from the repository history. |
| `links` | no | Documentation the source points at — Mixxx mappings carry `forums`, `manual` and `wiki`. Keep the keys the source uses. |
| `converter` | yes | Which converter produced this, and its version. |
| `notes` | no | Anything else the source said that has nowhere else to go: a dropped SysEx binding's bytes, a hardware fact with no field (`bank-size`, `threshold`), an inference the converter made. A string, or an array of strings when the source made several separate remarks — joining unrelated sentences with a newline is not verbatim. |

### Rules for metadata

1. **Verbatim, never normalised.** Copyright lines, author strings and licence
   notices are copied exactly as written. Attribution is a legal obligation, not
   a display string: reformatting a name is how credit gets lost.
2. **Omit what is unknown.** An absent field means "not determined". Never write
   a placeholder, an empty string, or a guessed licence.
3. **No conversion timestamp.** Output must stay byte-identical when nothing
   upstream changed, so a re-run diffs cleanly. Provenance in time comes from
   `upstream.commit` and `dates`, which are properties of the input.
4. **Record every author, not the most recent one.** A file touched by six
   people has six entries.
5. **The output inherits the input's licence.** A converted document is a
   derived work. `license.spdx` is the licence the *document* may be
   redistributed under, not merely a note about where it came from.
6. **A repository's licence does not cover data the repository did not author.**
   When a file names an origin outside the project that ships it, that claim
   outranks the project's `COPYING`: the licence is `NOASSERTION` established
   `from: "file header"`, not the project's.

## Control

```json
{
  "name": "Knob 1",
  "kind": "knob",
  "group": "Encoders",
  "direction": "in",
  "message": { "type": "cc", "channel": 1, "number": 74 },
  "value": { "mode": "absolute", "min": 0, "max": 127, "default": 64 }
}
```

| Field | Required | Meaning |
|---|---|---|
| `name` | yes | What is printed next to the control, or the parameter's name. Distinct from the other names in its `group`, compared exactly — a source that ships `WoodblockL` and `WoodBlockL` as two notes is naming two different pads, and flattening the case would lose one; if a source cannot supply one, generate `Fader 1`, `Knob 3`, `Pad 5` from the kind and position. |
| `kind` | yes | `fader`, `knob`, `encoder`, `button`, `pad`, `key`, `wheel`, `ribbon`, `xy`, `parameter`, `other`. `parameter` is for an instrument parameter with no physical control. |
| `group` | no | A section or bank. Becomes a level in the node tree. A string nests on `:`, as in the MIDI Guide sections, with whitespace around the separator insignificant — `"Bank B : Equalizer"` and `"Bank B:Equalizer"` are the same two levels. A level whose own name contains a colon therefore **cannot** be written in the string form and must use the array. The **array** form `["Bank B", "Equalizer"]` states the levels outright and each member is taken literally, so it is the only way to write a level whose own name contains a colon — `["Group 1: ( Pan 1 / CH 1 )"]` is one level, not two, which is what a real section heading usually means. Presentational: prefer the grouping the source itself states, and do not invent geography the hardware does not have. Inferring a group from application text is allowed where it is plainly physical — a DJ mapping's `[Channel1]` is one half of the surface — but not where the same text may equally mean a shift layer, as `[Channel3]` does on two-deck hardware. When in doubt, no group. |
| `direction` | yes | `in` (device to host), `out` (host to device — an instrument parameter, or an LED), `both`. Most sources never state it, so it is derived from what the source *is*: a controller binding map describes what the hardware sends, so `in`, unless the source says the control is motorised or lit, which makes it `both`; an instrument's parameter list describes what the device accepts, so `out`. Say in `source.notes` that it was derived. |
| `message` | yes | What is sent. |
| `feedback` | no | A different message the host sends back to light an LED or move a motorised fader. Same shape as `message`. Omit when it is identical to `message`. |
| `value` | yes | What the numbers mean. |
| `when` | no | Conditions this control's existence on the device's current program. See below. |
| `layer` | no | This control is a second use of a physical control the surface already has, reached by holding a modifier. See below. |
| `description` | no | One line, no newlines. |

### message

| Field | Meaning |
|---|---|
| `type` | `cc`, `cc14`, `nrpn`, `rpn`, `note`, `pitchbend`, `aftertouch`, `poly_aftertouch`, `program`. |
| `channel` | 1-16; an **array** of channels when the source says the same control exists identically on several, as an instrument's name set usually does (`[1,2,3,4,5,6,7,8,9,11,12,13,14,15,16]` — "every channel but 10" is a real and common shape); or `null` for "whichever channel the device is set to". `null` is not a substitute for the array: it says the channel is unknown, not that there are many. |
| `number` | An *address*, never a value. CC number, note number, or the NRPN/RPN parameter MSB. Absent for `pitchbend`, `aftertouch` and `program`, which address nothing: a program change's data byte is the value, so it belongs in `value` (0-127). Present for `poly_aftertouch`, where it is the note. |
| `lsb` | The second CC number of a `cc14`, or the NRPN/RPN parameter LSB. |
| `bank` | `program` only: `{ "msb": 0, "lsb": 12 }`, the CC 0 and CC 32 that must be sent before the program change to reach this bank. Either member may be absent when the device uses only one of them. Absent `bank` means the device's currently selected bank. Without this field a device's banked patch list collapses into one unreachable 128-entry namespace. |
| `range` | `{ "from": 12, "to": 60 }` — a `note` control covering several notes, such as a chromatic track or a bank of sample slices. The note becomes a value rather than a fixed address. |

### value

| Field | Meaning |
|---|---|
| `mode` | `absolute` or `relative`. |
| `encoding` | `relative` only: `twos_complement`, `signed_bit`, `signed_bit_2`, or `binary_offset`. `signed_bit_2` is `signed_bit` with the sign inverted, the convention several Novation and Arturia encoders use; reading one as the other turns every knob backwards. **Required when `mode` is `relative`** — an endless encoder read as absolute produces 1 and 127 forever instead of a delta. Sources rarely state it outright, so a converter usually has to infer it from the source's own documentation; when inferred rather than read, say so in `source.notes`. |
| `min`, `max`, `default` | Integers. Omitted when `mode` is `relative`: a delta's range is fixed by the `encoding`, and the range of whatever it drives is not the device's business. Omitted when the message type has one natural range and the source adds nothing: 0-127 for `cc`, `note` velocity, `aftertouch`, `program` and `poly_aftertouch`; 0-16383 for `cc14`, `nrpn`, `rpn` and `pitchbend`. Pitch bend is 14-bit unsigned like the others, centred on 8192, and is marked `"orientation": "bipolar"` rather than renumbered: bounds are the values actually on the wire. `default` may be absent when the source does not state one, which is not the same as zero. |
| `sends` | The complete set of data values the control is known to send, when it sends fixed values rather than a range: `[0, 127]` for a button whose two bindings carry those bytes. Distinct from `labels`, which names ranges the control may send; `sends` says the control sends *only* these. Omit when the control is continuous. |
| `scale` | What the numbers *mean* in the parameter's own terms, when that differs from what is sent. See below. |
| `orientation` | `unipolar` (default) or `bipolar`, where the midpoint is neutral. |
| `labels` | `[ { "from": 0, "to": 63, "name": "Off" }, ... ]` — named value ranges. A range with `from == to` names a single value. Omit `name` never; omit the whole array when the values are continuous. For a `program` message these are the patch names, one per program number within the `bank`. |
| `momentary` | Controls that report a contact ending -- buttons, pads, keys, and the touch-sensitive wheels and ribbons that say when the finger leaves: `true` when the control sends a release, `false` when it toggles. Omit it when the source gives no evidence either way; omission means unknown, not "not a button". |
| `inverted` | `true` when the control's rest position is its maximum, so the numbers run backwards. Recorded rather than corrected: `min` and `max` stay the values actually on the wire. |
| `pickup` | `true` when the source says the control needs soft takeover — the host should ignore it until it passes the current value. A property the source states about the control, even though acting on it is the host's business. |

#### value.scale

```json
"value": { "mode": "absolute", "scale": { "min": -64, "max": 63 } }
"value": { "mode": "absolute", "scale": { "min": 0, "max": 100, "unit": "%" } }
"value": { "mode": "absolute", "scale": { "from": "Left", "to": "Right" } }
```

A control very often sends 0-127 while the parameter it drives reads
`-64..+63`, `0..100 %`, or simply `Left` to `Right`. Sources say so constantly
-- it is the commonest thing a MIDI implementation states that has nowhere else
to go -- and without a field for it the fact survives only as prose that a host
cannot act on.

`min` and `max` are the logical range the wire range maps onto, linearly and in
order, so `min` may exceed `max` for a parameter that counts backwards. `from`
and `to` name the ends instead, for a scale whose extremes the source names
rather than numbers. `unit` is the unit the source states, verbatim and
unnormalised (`%`, `dB`, `Hz`, `semitones`, `ms`). All are optional; at least
one of the two pairs must be present.

**`scale` never changes what is sent.** The wire values stay in `min`/`max`,
which remain the only thing a host may put on the cable; `scale` is for what it
shows the user. A control whose `labels` already name every value does not need
one -- `scale` is for the continuous case, which is exactly where `labels`
cannot help.

What `value` means for a `note` control depends on `message`: with a `number`,
the note is the address and the value is its velocity; with a `range`, the note
number *is* the value and velocity is not modelled. A control cannot say both.

### layer

```json
"layer": { "name": "Shift", "of": "Deck1/Jog" }
```

Controllers routinely send a second address from the same knob when a modifier
is held, and the two addresses are otherwise unrelated: nothing in either
message says they are one piece of hardware. `name` is the modifier as printed
on the panel (`Shift`, `Shift+Hotcue`); `of` is the `group/name` path of the
control they share, omitted when the modifier selects a whole-surface mode
rather than pairing two controls.

Without this a host shows two knobs where the player has one, and a map cannot
say that turning one means the other is unreachable. The modifier button itself
is an ordinary control when it sends anything, and absent when it does not --
many shift keys send nothing at all and only gate the encoder.

### when

```json
"when": { "program": 12, "bank": { "msb": 0, "lsb": 0 } }
"when": [ { "program": 12 }, { "program": 13 }, { "program": 40 } ]
```

Either one condition or an **array** of them, the control existing while any one
of them holds. The array is not a convenience: a drum kit's note names are
routinely shared by dozens of patches, and writing the control once per patch
multiplies the same data by that many.

The control exists only while that program is selected — an instrument whose
drum kit names note 36 `Bass Drum` in one patch and `Kick 2` in another. `bank`
has the same shape and meaning as in `message`, and is absent when the source
does not bank its programs. A host that does not track the device's current
program should treat a `when` control as always present and let the grouping
keep the variants apart.

## Rules for a converter

1. **Never invent a control that the source does not describe.** A missing knob
   is recoverable; a wrong CC number is a silent wrong note.
2. **Carry `preset` through.** If the source names or implies a required device
   preset, mode or bank, put it in `preset`. If the source describes a
   reconfiguration rather than a named preset, that is `requires`. If it states
   neither, leave both absent.
3. **Name by the hardware, not by the application.** A DAW binding file says
   what the control *does in that DAW*; the name here is what the control *is*.
   `/route/gain B3` is fader 3, not "route gain".

   Names and group levels become an address, so write them as one: short,
   specific, no sentence and no punctuation. `Deck1/EQ/Low`, not
   `[Channel1]/Equalizer section/filterLowKill`. A word the hardware prints next
   to the control is the best name there is; the second best is what the control
   physically is (`Jog`, `Crossfader`, `Pad3`). Say the same thing the same way
   across a document -- one of `Deck1` and `Ch1`, never both -- and leave the
   application's vocabulary out of it entirely. Anything that will not fit,
   including what the source called it, belongs in `description`.
4. **Infer `kind` conservatively** and fall back to `other`. A wrong `kind` only
   costs a wrong icon; a wrong `mode` costs a broken control.
5. **A control whose message cannot be expressed is dropped, with a warning**,
   never approximated. The test is the message, not the name: a transport button
   that sends CC 117 is an ordinary button and rule 3 fixes its name, while a
   binding that sends SysEx or MIDI Start has nothing here to become.
6. Output is deterministic: stable ordering, stable formatting, and no
   timestamps, so a re-conversion diffs cleanly.
7. **Fill `source` completely.** Query the source repository's history for
   authors and dates rather than settling for what the file says about itself;
   both belong in the output. See "Rules for metadata".
8. **A document whose licence is `NOASSERTION` is published only on a recorded
   determination.** No grant exists, so by default neither the source nor
   anything derived from it may be published. The exception is content that is
   *factual device documentation* — which control number a knob sends, what a
   patch is called, which note a drum sits on. Those are facts about a piece of
   hardware, not authorship, and no licence is needed to restate them. When that
   determination is made it goes in `license.redistribution`, and the
   attribution obligation does not go away with it: `notices` and `authors`
   still carry every credit the source stated, verbatim.

   The determination is about the *content*, not the inconvenience. A user's own
   control mapping is their creative work however factual it looks, so a Cubase
   Generic Remote export from a repository with no licence stays unpublished.
