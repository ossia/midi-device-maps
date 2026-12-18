# midi-device-maps

Static descriptions of MIDI devices — what each control sends, what it accepts
back, and what the values mean — in one format, converted from the places that
already have the data.

Two kinds of device share one description, because the difference between them
is direction rather than structure:

- an **instrument** that responds to CC and NRPN, as documented by
  [MIDI Guide](https://github.com/pencilresearch/midi);
- a **controller** whose knobs, faders and pads send CC and notes, as described
  by the binding files that DAWs ship.

The format is specified in [`spec/FORMAT.md`](spec/FORMAT.md). It is consumed by
ossia score's MIDI Controller device; this repository is packaged for score the
way the other data packages are, through `score-packages`.

## Layout

    spec/FORMAT.md      the format
    tools/              converters, one per source format, and a validator
    maps/<source>/      converted output, one .midimap.json per device

## Sources

| Source | What it gives | Licence |
|---|---|---|
| Ardour generic MIDI binding maps | controllers: keyboards and surfaces | GPL-2.0-or-later |
| Mixxx controller mappings | controllers: DJ hardware | GPL-2.0-or-later |
| MIDNAM (MIDINameDocument), as shipped by Ardour | instruments: patch names, some control names | GPL-2.0-or-later, or NOASSERTION published as factual documentation |
| Cubase Generic Remote | controllers, from files a user exports | the exporting user's, or NOASSERTION |
| MIDI Guide CSV | instruments: CC, NRPN and note maps | CC-BY-SA-4.0 |

MIDI Guide is listed because the format was designed to hold it, but it is not
converted here: score reads the CSV directly, from the `midi-guide` package.

Converted files record where they came from in their `source` object, including
the licence of the source data and where that licence was established. The
output of a converter is a derived work of its input and carries the input's
licence.

## What is published, and what is not

`maps/` is the publishable set, and it is all this repository carries.

Converted documents whose licence could not be established **and** whose content
is someone's own creative work -- a user's control mapping from a repository
with no licence file -- are not here at all. Nothing derived from them may be
redistributed, so they are not published, not in this history, and not in any
package built from it. The converters route by `source.license.spdx` into a
`--quarantine-dir` outside the tree, so a re-run cannot promote one by accident.

A document may carry `NOASSERTION` and still be published, when what it states
is factual documentation of hardware: which control number a knob sends, what a
patch is called, which note a drum sits on. Those are facts about a device
rather than anyone's authorship, and restating a fact needs no permission. The
determination is recorded in `source.license.redistribution`, never assumed —
see rule 8 in the format. The attribution obligation is untouched by it: every
credit the source stated is carried verbatim, and anyone redistributing these
files must keep it.

## A caveat that matters

Most DAW binding files are written against one device preset rather than the
factory default. Of Ardour's 59, 23 name a preset the user must select and a
dozen more state a reconfiguration with no name. A map is only true for the
configuration it describes, which is why `preset` and `requires` exist in the
format and why converters must carry both through. A controller whose knobs
have been remapped is better handled by MIDI learn than by any file here.
