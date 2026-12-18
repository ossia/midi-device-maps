#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Convert the MIDI Guide dataset into score MIDI device maps.

MIDI Guide (https://midi.guide, https://github.com/pencilresearch/midi) is the
CC / NRPN / note implementation of a few hundred instruments, one CSV per
device, specified by the dataset's own ``CONTRIBUTING.md``.  Two file shapes
describe one device:

  ``<Manufacturer>/<Device>.csv``           continuous parameters: CC and NRPN
                                            numbers, ranges, defaults, and what
                                            each range of values does
  ``<Manufacturer>/<Device>.triggers.csv``  note triggers: which note on which
                                            channel fires which drum voice

Both become one ``score.midi-device/1`` document (``spec/FORMAT.md``), because
they are one device in one configuration.

Usage
-----

    midiguide2midimap.py -o OUTDIR INPUT [INPUT ...]

``INPUT`` may be a ``.csv`` file, a manufacturer directory, or the dataset
root (every ``*.csv`` below it is converted, except the templates that sit at
the root).  Each device produces
``OUTDIR/<Manufacturer>_<Device>.midimap.json``.

    midiguide2midimap.py --stdout "Moog/Subsequent 37.csv"
    midiguide2midimap.py -o out --report r.json --upstream-repo /path/to/midi .

Warnings about rows that could not be converted go to stderr; ``--quiet``
silences them, ``--report`` collects them.  Output is byte-for-byte
reproducible: nothing in it depends on when the converter ran.

How the mapping works
---------------------

*One row, one to three controls.*  The CSV packs more than one address into a
row, and a control carries exactly one message, so a row can produce several:

- ``cc_msb`` becomes a ``cc`` control, or a ``cc14`` when ``cc_lsb`` is the low
  half of one 14-bit number.  The range decides which, not the column: the
  dataset uses ``cc_lsb`` both for a genuine 14-bit pair and for a second,
  unrelated CC documented on the same row (``Bank select`` carries ``cc_msb 0,
  cc_lsb 32, 0..127``; ``Data entry`` carries ``0..16383``).  Reading the
  second as the first turns two independent CCs into one broken 14-bit
  control, so ``cc_lsb`` is a 14-bit half only when ``cc_max_value`` exceeds
  127, and otherwise becomes a second ``cc`` control of its own.
- ``nrpn_msb``/``nrpn_lsb`` become an ``nrpn`` control.  A row that states a CC
  *and* an NRPN describes one parameter reachable two ways, and the format has
  no way to write two addresses on one control, so it becomes two controls.
  Collapsing them to one would drop an address the CSV states, and the two are
  not interchangeable: a quarter of the dataset's both-rows give the CC and the
  NRPN different value ranges, which is a different resolution and a different
  control.
- A row with neither a CC number nor both halves of an NRPN number addresses
  nothing and is dropped under rule 5, counted in ``source.notes``.

*Values.*  ``cc_min_value``/``cc_max_value`` (and their NRPN counterparts)
become ``value.min``/``value.max``, written only where they differ from the
range the message type already fixes -- 0-127 for ``cc``, 0-16383 for ``cc14``
and ``nrpn``.  ``orientation: centered`` becomes ``value.orientation:
"bipolar"``.  A default is carried when the column states one and it falls
inside the stated range.

*Usage.*  ``usage`` is the dataset's own grammar: semicolon-separated
``<range>: <label>``, where a range is ``N``, ``A-B`` (every value in it does
the same thing) or ``A~B`` (every value does something different).  A ``-`` or
single-value range names every value in it and becomes a ``value.labels``
entry; a ``~`` range is continuous and cannot be labelled.  The field is
attached to whichever of the row's controls has a value range wide enough to
hold it -- several devices document the NRPN's 14-bit enumeration on a row
whose CC is 7-bit -- and a field whose ranges overlap each other is refused
whole rather than naming the wrong values.  Whenever a usage field is not
fully expressed as labels, the field itself is carried verbatim in the
control's ``description``, which is also where a ``~`` range's name stays when
it is prose rather than a scale.

*Scale.*  A ``~`` range's label is very often not prose at all but the
parameter's logical range -- ``-64 to +63``, ``0-100``, ``-24 to +24
semitones``, ``Near-instant to slowest`` -- which is what ``value.scale``
holds.  It is read only from a usage field that is continuous end to end and
covers the whole of the control's range, since a scale describes a range and
not a fragment of one: ``min``/``max`` where both ends are numbers in one
unit, ``from``/``to`` where the source names them (or states two ends in
units that would have to be converted to become one range, as ``0ms to 45s``
does).  ``unit`` is written back exactly as the source spelled it and only
where the trailing word is a unit -- ``-63 to +63 intensity`` scales -63..63
and has no unit.  ``min`` may exceed ``max``, which is how a parameter that
counts backwards is written (``200Hz to 0.4Hz``), and is never normalised
away.  **Nothing here touches ``value.min``/``value.max``**, which stay the
bytes that go on the cable.  A label that cannot be read as a range with
confidence stays prose, so an absent scale means the converter would not
claim one.

*Triggers* become ``note`` controls of kind ``pad``.  One note is an address
(``message.number``) and the value is its velocity; several notes are
``message.range``, where the note number is the value and velocity is not
modelled.  ``midi_channel`` is an integer, or ``null`` for ``basic``, ``auto``
and ``omni`` -- "whichever channel the device is set to", which is a fact and
not a guess.  ``velocity_usage`` is read with the same grammar as ``usage``.

*Names* pass through: a MIDI Guide parameter name is already the hardware's
own word for the parameter, which rule 3 says is the best name there is.  Only
whitespace is normalised.  Where a document would otherwise carry two controls
of one name in one group -- the dataset allows a name to repeat, and the two
addresses of one row share a name by construction -- a qualifier naming the
address is appended, because the address is the one thing that tells them
apart.

*Groups* are the ``section`` column, which nests on ``:`` for multi-track
devices (``Track 1: LFOs``).  A section that carries one is written as the
array of its levels so the split is not left to the reader, and a section
whose own name contains a colon it does not mean as a separator is written as
a one-element array.

*Provenance*.  The dataset is CC BY-SA 4.0, so attribution is a condition of
redistribution and not a courtesy: ``source.authors`` carries every author
``git log --follow`` names for the file -- both files, where a device has a
triggers CSV -- with the commit counts and the first and last date each
touched it.  ``--upstream-repo`` enables that half; without it those fields
are omitted rather than invented.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from collections import OrderedDict

FORMAT_ID = "score.midi-device/1"
SOURCE_FORMAT = "midi-guide-csv"
CONVERTER = OrderedDict((("name", "midiguide2midimap"), ("version", "3")))

DEFAULT_PROJECT = "MIDI Guide"
DEFAULT_URL = "https://github.com/pencilresearch/midi"

LICENSE_SPDX = "CC-BY-SA-4.0"
LICENSE_FROM = "upstream project"
LICENSE_PATH = "LICENSE"

#: The dataset's README, verbatim: the project's own statement that its licence
#: does not cover everything in it.  FORMAT.md rule 6 turns on exactly this
#: kind of claim, so it travels with every document rather than being summarised.
README_NOTICE = (
    "The portions of this dataset that refer to specific devices may be owned "
    "by the devices' respective manufacturers. For everything else, see "
    "[LICENSE](LICENSE).")

# --------------------------------------------------------------------------
# the inferences FORMAT.md asks a converter to declare
# --------------------------------------------------------------------------

NOTE_DIRECTION = (
    "direction is derived, not stated: a MIDI Guide CSV documents what an "
    "instrument accepts over MIDI, so every control is \"out\"")
NOTE_KIND = (
    "kind is derived, not stated: a CC or NRPN row documents an instrument "
    "parameter with no physical control, which is \"parameter\", and a "
    "triggers row is a sound fired by a note, which is \"pad\"")
NOTE_IDENTITY = (
    "manufacturer and model come from the file's path, not from its "
    "manufacturer and device columns: the dataset requires the two to match, "
    "and a few files disagree with their own folder over Unicode "
    "normalization")
NOTE_CHANNEL_PARAM = (
    "message.channel is null on every CC and NRPN control: the CSV states no "
    "channel for a parameter, which is \"whichever channel the device is set "
    "to\" and not a guess")
NOTE_CHANNEL_TRIGGER = (
    "message.channel is null where the triggers CSV says basic, auto or omni: "
    "the channel the instrument is set to, which only the user can say")
NOTE_BOTH_ADDRESSES = (
    "a parameter the CSV gives both a CC and an NRPN number for becomes two "
    "controls, one per address: a control carries one message, and dropping "
    "either would drop an address the source states. The NRPN control's name "
    "carries an \"(NRPN)\" qualifier so the two can share a group")
NOTE_SECOND_CC = (
    "cc_lsb is the low half of a 14-bit CC only where the row's own range "
    "needs one (cc_max_value above 127); where it does not, the row documents "
    "a second, independent CC, which becomes a control of its own named with "
    "an \"LSB\" qualifier")
NOTE_USAGE = (
    "value.labels names only the usage ranges the CSV writes as a single "
    "value or with \"-\"; a \"~\" range is continuous and has no single value "
    "to name. Where a usage field was not fully expressed as labels the field "
    "itself is carried verbatim in the control's description")
NOTE_SCALE = (
    "value.scale is read out of the label of a wholly continuous usage range "
    "and states what the wire numbers mean in the parameter's own terms; the "
    "wire range stays in value.min and value.max. A label that could not be "
    "read as a range with confidence is left as prose, so an absent scale "
    "means the converter did not read one and not that the source states "
    "none")
NOTE_DESCRIPTION = (
    "a control's description carries the row's parameter_description and "
    "notes columns, which the format has one prose field for")
NOTE_DESCRIPTION_TRIGGER = (
    "a note control's description carries the row's sound_description and "
    "comments columns, which the format has one prose field for")
NOTE_VELOCITY_UNMODELLED = (
    "a note control that covers a range of notes models the note number as "
    "its value, so velocity is not modelled and the row's velocity_usage is "
    "carried in the control's description instead")
NOTE_NAME_QUALIFIER = (
    "a qualifier naming the address was appended where two controls would "
    "otherwise share a name within one group; the dataset allows a parameter "
    "name to repeat, and the address is what tells the two apart")

# --------------------------------------------------------------------------
# CSV reading
#
# Python's csv is RFC 4180: a quoted field keeps its embedded line breaks
# instead of ending the row early, which one file in the dataset needs
# (`uCApps.de/MIDIbox SID v2.0.csv` spells out bitmasks over several lines).
# --------------------------------------------------------------------------

#: `\r` is trimmed for the CRLF files, which would otherwise leave a carriage
#: return on the last field of every row.
_BLANK = " \t\r\n\v\f"


def read_table(raw):
    """(header, rows) of stripped strings.  ([], []) for a file csv refuses."""
    text = raw.decode("utf-8-sig", "replace")
    rows = []
    for row in csv.reader(io.StringIO(text, newline="")):
        rows.append([(cell or "").strip(_BLANK) for cell in row])
    if not rows:
        return [], []
    return rows[0], rows[1:]


class Row:
    """Read through the header rather than by position, so a file with its
    columns in another order comes up short rather than reading a neighbour's
    values."""

    __slots__ = ("_index", "_fields", "line")

    def __init__(self, index, fields, line):
        self._index = index
        self._fields = fields
        self.line = line

    def str(self, column):
        i = self._index.get(column)
        if i is None or i >= len(self._fields):
            return ""
        return self._fields[i]

    def num(self, column, fallback):
        return to_int(self.str(column), fallback)

    def empty(self):
        return not any(self._fields)


def to_int(s, fallback):
    """Strict: every number in the format is a non-negative decimal integer,
    so anything else is a field not to guess at."""
    s = s.strip(_BLANK)
    if not s or not s.isdigit():
        return fallback
    try:
        return int(s)
    except ValueError:
        return fallback


def rows_of(raw, gate_column):
    """Yield Row objects, or None when the file is not of this shape."""
    header, body = read_table(raw)
    if not header:
        return None
    index = {}
    for i, name in enumerate(header):
        index.setdefault(name, i)
    if gate_column not in index:
        return None
    return [Row(index, fields, n + 2) for n, fields in enumerate(body)]


# --------------------------------------------------------------------------
# the usage grammar
#
# Semicolon-separated `<range>: <label>`, where a range is `N`, `A-B` (every
# value does the same thing) or `A~B` (every value does something different).
# A field that does not conform is refused whole, as well as an empty one: a
# partially understood enumeration would name the wrong values.
# --------------------------------------------------------------------------

class UsageRange:
    __slots__ = ("min", "max", "continuous", "label")

    def __init__(self, lo, hi, continuous, label):
        self.min = lo
        self.max = hi
        self.continuous = continuous
        self.label = label


def parse_usage(usage):
    out = []
    usage = usage.strip(_BLANK)
    if not usage:
        return []
    for segment in usage.split(";"):
        segment = segment.strip(_BLANK)
        if not segment:
            continue
        # The colon is reserved by the format, so the first one is the
        # separator.
        head, colon, label = segment.partition(":")
        if not colon:
            return []
        text = head.strip(_BLANK)
        label = label.strip(_BLANK)
        if not text:
            return []
        # A bare `N` is the range [N, N].  Every number is non-negative by the
        # format, so the separator can be searched for without meeting a sign.
        m = re.search(r"[-~]", text)
        if m is None:
            value = to_int(text, -1)
            if value < 0:
                return []
            out.append(UsageRange(value, value, False, label))
        else:
            lo = to_int(text[:m.start()], -1)
            hi = to_int(text[m.start() + 1:], -1)
            if lo < 0 or hi < 0 or hi < lo:
                return []
            out.append(UsageRange(lo, hi, text[m.start()] == "~", label))
    return out


def usage_overlaps(ranges):
    spans = sorted((r.min, r.max) for r in ranges)
    return any(nxt[0] <= cur[1] for cur, nxt in zip(spans, spans[1:]))


def labels_for(ranges, lo, hi):
    """(labels, whole) for a value domain of [lo, hi].

    ``whole`` is True when every range in the field became a label, which is
    what decides whether the field also has to be carried as prose.
    """
    if not ranges:
        return None, True
    named = [r for r in ranges if not r.continuous and r.label]
    if not named or usage_overlaps(named):
        return None, False
    if any(r.min < lo or r.max > hi for r in named):
        # The field describes another of the row's addresses, not this one.
        return None, False
    labels = [OrderedDict((("from", r.min), ("to", r.max), ("name", r.label)))
              for r in named]
    return labels, len(named) == len(ranges)


# --------------------------------------------------------------------------
# the logical scale
#
# A `~` range's label is the one thing the dataset states most often that the
# wire numbers cannot carry: the control sends 0-127 while the parameter reads
# `-64 to +63`, `0-100 %`, or simply `Left` to `Right`.  `value.scale` holds
# it, and nothing here ever touches `value.min`/`value.max`, which stay the
# bytes that go on the cable.
#
# Everything below is deliberately narrow.  A label that cannot be read as a
# range with confidence is prose, and prose stays in `description`, so the
# cost of refusing one is nil and the cost of misreading one is a parameter
# displayed in units it does not have.
# --------------------------------------------------------------------------

#: Units the dataset states, matched case-insensitively and then written back
#: exactly as the source spelled them.  A trailing word that is not one of
#: these is not a unit -- `-63 to +63 intensity` scales -63..63 and has no
#: unit -- so the range is kept and the word is left to the prose.
UNITS = frozenset("""
% percent db dbu dbv dbfs hz khz ms us s sec secs second seconds minute
minutes semitone semitones st cent cents octave octaves degree degrees bpm
v mv volt volts sample samples step steps note notes bar bars beat beats
""".split())

#: A named end never runs through one of these: they turn a scale into a
#: sentence, and "Length up to 64 notes" is an instruction, not a continuum.
PREPOSITIONS = frozenset(
    "from in of up at on for into after before with via per by".split())

#: An imperative first word says the label is what the control *does*, not
#: what its ends are called.
IMPERATIVES = frozenset("""
save select set send change transpose route routes play add apply assign
switch move jump go convert choose enable disable turn adjust use press hold
""".split())

RANGE_SEPARATORS = (" to ", " – ", " — ")
NUMBER_END = re.compile(r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(.*)$")
HYPHEN_RANGE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*([^\s\d-]*)\s*-\s*(\d+(?:\.\d+)?)\s*(.*)$")
BETWEEN_RANGE = re.compile(
    r"\bbetween\s+([+-]?\d+(?:\.\d+)?)\s+and\s+([+-]?\d+(?:\.\d+)?)\b",
    re.IGNORECASE)
WORD = re.compile(r"[A-Za-z]+")


def _number(text):
    """(value, trailing text) for an end that starts with a number."""
    m = NUMBER_END.match(text.strip())
    if m is None:
        return None
    raw = m.group(1)
    value = float(raw) if "." in raw else int(raw)
    return value, m.group(2).strip()


def _unit(low, high):
    """The unit both ends agree on, or False when they name different ones.

    Only the first word counts: `-15.0 to +15.0 dB in 0.5dB steps` states dB
    and then says something else about the steps, which is prose.
    """
    first = low.split()[0] if low else ""
    second = high.split()[0] if high else ""
    if first and second and first.lower() != second.lower():
        return False
    token = first or second
    if not token:
        return None
    return token if token.lower() in UNITS else None


def _numeric_scale(text):
    """`-64 to +63`, `0-100`, `-12dB to +18dB`, `between -10 and +10`."""
    ends = None
    for separator in RANGE_SEPARATORS:
        if text.count(separator) == 1:
            ends = [part.strip() for part in text.split(separator)]
            break
    if ends is None:
        m = HYPHEN_RANGE.match(text)
        if m is not None:
            ends = ["%s %s" % (m.group(1), m.group(2)),
                    "%s %s" % (m.group(3), m.group(4))]
    if ends is None:
        m = BETWEEN_RANGE.search(text)
        if m is None:
            return None
        ends = [m.group(1), m.group(2)]

    low = _number(ends[0])
    high = _number(ends[1])
    if low is None or high is None:
        return None
    unit = _unit(low[1], high[1])
    if unit is False:
        return None
    # "min may exceed max for a parameter that counts backwards": only an
    # empty scale is refused.
    if low[0] == high[0]:
        return None
    scale = OrderedDict((("min", low[0]), ("max", high[0])))
    if unit:
        scale["unit"] = unit
    return scale


def _is_end_name(text):
    if not text or len(text) > 40:
        return False
    words = {w.lower() for w in WORD.findall(text)}
    return not (words & PREPOSITIONS)


def _named_scale(text):
    """`Left to Right`, `Near-instant to slowest`, `0ms to 45s`.

    The last of those is a range the numeric reading refused because its two
    ends are in different units; naming them keeps the source's own words
    without converting anything, which is what this field is for.
    """
    if any(c in text for c in "():;"):
        return None
    if text.count(" to ") != 1:
        return None
    low, high = (part.strip() for part in text.split(" to "))
    if not _is_end_name(low) or not _is_end_name(high) or low == high:
        return None
    first = WORD.search(low)
    if first is not None and first.group(0).lower() in IMPERATIVES:
        return None
    return OrderedDict((("from", low), ("to", high)))


def scale_for(ranges, lo, hi):
    """The logical scale a wholly continuous usage field states, or None.

    A scale describes the whole of a control's range, so the field has to
    cover it end to end: a continuum over part of the range is a fragment,
    and the format has `labels` for those.
    """
    if not ranges or any(not r.continuous for r in ranges):
        return None
    ordered = sorted(ranges, key=lambda r: r.min)
    if ordered[0].min != lo or ordered[-1].max != hi:
        return None
    if any(not r.label for r in ordered):
        return None

    if len(ordered) == 1:
        label = ordered[0].label
        return _numeric_scale(label) or _named_scale(label)

    if len(ordered) != 2:
        # Three named stops are a path through a space, not two ends of one.
        return None
    # Two continuous halves name the two ends, but only where they abut: a
    # gap between them is a range the field does not describe.
    if ordered[0].max + 1 != ordered[1].min:
        return None
    low, high = ordered[0].label, ordered[1].label
    if low == high or ":" in low or ":" in high:
        return None
    if len(low) > 60 or len(high) > 60:
        return None
    # Each half stating its own numeric range is two scales, not two ends.
    if _numeric_scale(low) or _numeric_scale(high):
        return None
    return OrderedDict((("from", low), ("to", high)))


# --------------------------------------------------------------------------
# text
# --------------------------------------------------------------------------

def clean(text):
    """One line: the format's prose fields carry no newlines, and one file's
    notes column spells a bitmask out over several."""
    return re.sub(r"\s+", " ", text).strip()


def join_prose(parts):
    """The row's several prose columns as one line, which is all the format
    has room for."""
    out = ""
    for part in parts:
        part = clean(part)
        if not part:
            continue
        if out:
            out += " " if out[-1] in ".!?;:" else ". "
        out += part
    return out or None


def group_of(section):
    """The section as a group path.

    The string form nests on ``:``; a level whose own name contains a colon
    therefore cannot be written that way and needs the array, which is taken
    literally.  Writing the array whenever a colon is present states the split
    outright rather than leaving it to the reader.
    """
    section = clean(section)
    if not section:
        return None
    if ":" not in section:
        return section
    levels = [level.strip() for level in section.split(":")]
    if all(levels):
        return levels
    # A colon that is not a separator here -- an empty level is not a level.
    return [section]


def group_key(group):
    if group is None:
        return ()
    if isinstance(group, list):
        return tuple(group)
    return tuple(part.strip() for part in group.split(":"))


# --------------------------------------------------------------------------
# names that restate their group
#
# A name and its group are both levels of one address, so a name that opens
# with its own group says the same thing twice: "AMP Lfo2amt" in group "Amp"
# is /Amp/AMP Lfo2amt.  FORMAT.md rule 3 asks for the address to be written as
# one, and the group is already saying that part of it.
# --------------------------------------------------------------------------

ECHO_SEPARATORS = " \t-_:;,./|"


def echo_prefixes(level):
    """The ways a name can open by restating this group level."""
    return (level,)


def echo_rest(name, prefix):
    """``name`` past a leading ``prefix``, or None when it does not open with
    one.

    The prefix has to end where a word ends: "LFO" in "LFO1 Rate" says which
    LFO and restates nothing.  Whatever separators follow go with it, so
    "Filter: Cutoff" and "Fader 1" leave "Cutoff" and "1".
    """
    if (len(name) <= len(prefix)
            or name[:len(prefix)].lower() != prefix.lower()):
        return None
    if name[len(prefix)] not in ECHO_SEPARATORS:
        return None
    return name[len(prefix):].lstrip(ECHO_SEPARATORS) or None


def echo_stripped(name, levels):
    """The name with the part its group already states taken off, or None to
    leave it as it is.

    The longest level that matches wins, so a name under ``["Bank B", "EQ"]``
    loses "Bank B" rather than "Bank".  Taking one level off can uncover
    another -- "Slice: Slice Select" under ``["Source", "Slice"]`` restates it
    twice -- so this runs until nothing more is restated.  Nothing is left when
    the name was the group and nothing else, and a name that says nothing is
    worse than one that says too much, so that one stays.
    """
    rest = name
    while True:
        best = None
        for level in levels:
            for prefix in echo_prefixes(level):
                found = echo_rest(rest, prefix)
                if found is not None and (best is None
                                          or len(prefix) > best[0]):
                    best = (len(prefix), found)
        if best is None:
            break
        rest = best[1]
    if rest == name:
        return None
    if rest[0].islower():
        # The word begins the name now; the rest of the source's casing is
        # not ours to touch.
        rest = rest[0].upper() + rest[1:]
    return rest


def strip_group_echo(controls):
    """Take the group back out of the names that restate it, in place.

    Returns (stripped, kept).  A stripped name that another control in the
    same group already answers to is worse than the redundancy it removes: the
    tree uniquifies the second one and the address stops being predictable.
    Every name in such a clash keeps the one it had -- every one, because
    which of them "wins" would otherwise be decided by document order.
    Reverting one name can collide with the next, so this settles rather than
    sweeping once.
    """
    stripped = kept = 0
    groups = {}
    for control in controls:
        levels = group_key(control.get("group"))
        groups.setdefault(levels, []).append(control)
    for levels, members in groups.items():
        if not levels:
            continue
        was = [control["name"] for control in members]
        now = [echo_stripped(name, levels) or name for name in was]
        while True:
            counts = {}
            for name in now:
                counts[name] = counts.get(name, 0) + 1
            clash = [n for n, name in enumerate(now)
                     if name != was[n] and counts[name] > 1]
            if not clash:
                break
            for n in clash:
                now[n] = was[n]
        for control, before, after in zip(members, was, now):
            if after != before:
                control["name"] = after
                stripped += 1
            elif echo_stripped(before, levels):
                kept += 1
    return stripped, kept


# --------------------------------------------------------------------------
# the repository the sources were read from
#
# Rules for metadata: verbatim, never normalised; omit what is unknown rather
# than writing a placeholder; no conversion timestamp.
# --------------------------------------------------------------------------

US = "\x1f"


class Repo:
    """Results are memoised so a run over the whole dataset queries each file
    once."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self._log = {}
        self._head = None
        self._ref = None
        self._blobs = None

    def _git(self, *args):
        try:
            out = subprocess.run(("git", "-C", self.root) + args,
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL,
                                 check=True)
        except (OSError, subprocess.CalledProcessError):
            return None
        return out.stdout.decode("utf-8", "replace")

    @property
    def head(self):
        if self._head is None:
            self._head = (self._git("rev-parse", "HEAD") or "").strip() or False
        return self._head or None

    @property
    def ref(self):
        if self._ref is None:
            r = (self._git("rev-parse", "--abbrev-ref", "HEAD") or "").strip()
            self._ref = r if r and r != "HEAD" else False
        return self._ref or None

    def history(self, relpath):
        """[(name, email, date)] newest first, verbatim from git."""
        if relpath in self._log:
            return self._log[relpath]
        out = self._git("log", "--follow",
                        "--format=%an" + US + "%ae" + US + "%aI",
                        "--", relpath)
        rows = []
        if out:
            for line in out.splitlines():
                parts = line.split(US)
                if len(parts) == 3:
                    rows.append((parts[0], parts[1], parts[2][:10]))
        self._log[relpath] = rows
        return rows

    @property
    def blobs(self):
        """{path: blob sha1} at HEAD, so the bytes converted can be checked
        against the commit the document pins.  A document that pins a commit
        its own input does not match is not reproducible."""
        if self._blobs is None:
            self._blobs = {}
            out = self._git("ls-tree", "-r", "-z", self.head or "HEAD")
            if out:
                for entry in out.split("\0"):
                    if not entry:
                        continue
                    meta, _, path = entry.partition("\t")
                    parts = meta.split()
                    if len(parts) == 3 and parts[1] == "blob":
                        self._blobs[path] = parts[2]
        return self._blobs


def blob_sha1(raw):
    """The object name git would give these bytes."""
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


def repo_path(path):
    """The dataset's own layout is its repository layout: a device file is
    always ``<Manufacturer>/<file>``.  Deriving the upstream path that way
    rather than from the filesystem lets an installed copy of the dataset be
    converted against a checkout kept somewhere else."""
    directory, base = os.path.split(os.path.abspath(path))
    return "%s/%s" % (os.path.basename(directory), base)


def git_authors_and_dates(repo, relpaths):
    """Every author of every file the document was built from.

    A device with a triggers CSV was written by the authors of both files, and
    a share-alike licence makes leaving either half out a licence problem and
    not a cosmetic one.
    """
    rows = []
    for rel in relpaths:
        rows.extend(repo.history(rel))
    if not rows:
        return [], None
    agg = OrderedDict()
    for name, email, date in sorted(rows, key=lambda r: (r[2], r[0], r[1])):
        key = (name, email)
        entry = agg.get(key)
        if entry is None:
            agg[key] = entry = {"commits": 0, "first": date, "last": date}
        entry["commits"] += 1
        if date < entry["first"]:
            entry["first"] = date
        if date > entry["last"]:
            entry["last"] = date
    authors = []
    for (name, email), entry in agg.items():
        a = OrderedDict()
        a["name"] = name
        if email:
            a["email"] = email
        a["commits"] = entry["commits"]
        a["first"] = entry["first"]
        a["last"] = entry["last"]
        a["from"] = "git"
        authors.append(a)
    authors.sort(key=lambda a: (a["first"], a["name"], a.get("email", "")))
    dates = OrderedDict((("created", min(r[2] for r in rows)),
                         ("modified", max(r[2] for r in rows))))
    return authors, dates


# --------------------------------------------------------------------------
# the device
# --------------------------------------------------------------------------

class Control:
    """One control, plus what the converter needs to name it."""

    __slots__ = ("doc", "group", "base", "qualifier", "address", "order")

    def __init__(self, doc, group, base, qualifier, address, order):
        self.doc = doc
        self.group = group
        self.base = base
        self.qualifier = qualifier
        self.address = address
        self.order = order

    def name(self, with_address):
        name = self.base
        if self.qualifier:
            name += self.qualifier
        if with_address:
            name += " (%s)" % self.address
        return name


NATURAL = {"cc": (0, 127), "cc14": (0, 16383), "nrpn": (0, 16383),
           "note": (0, 127)}


class Device:
    def __init__(self, manufacturer, model):
        self.manufacturer = manufacturer
        self.model = model
        self.param_path = None          # filesystem path
        self.trigger_path = None
        self.controls = []
        self.warnings = []
        self.notes = []
        self.stats = {"rows": 0, "dropped": 0, "controls": 0,
                      "usage_refused": 0, "usage_overlapping": 0,
                      "range_dropped": 0, "scale_candidates": 0,
                      "scale_rows": 0, "scales": 0, "group_echoes": 0,
                      "echo_collisions": 0}

    def warn(self, text):
        self.warnings.append(text)


def slug(manufacturer, model):
    return re.sub(r"[^A-Za-z0-9]+", "_", "%s_%s" % (manufacturer, model)).strip("_")


def value_block(mode_lo, mode_hi, natural, default, centered, labels,
                scale=None):
    value = OrderedDict()
    value["mode"] = "absolute"
    if (mode_lo, mode_hi) != natural:
        value["min"] = mode_lo
        value["max"] = mode_hi
    if default is not None:
        value["default"] = default
    if centered:
        value["orientation"] = "bipolar"
    if scale:
        value["scale"] = scale
    if labels:
        value["labels"] = labels
    return value


def bounded(lo, hi, natural, where, device, what):
    """The row's stated range, or the natural one when it cannot be a range.

    A bound the message type cannot carry is not silently clamped: clamping
    would assert a maximum the source never stated.  The stated one is
    reported instead and the control keeps the type's own range.
    """
    if lo > hi or lo < natural[0] or hi > natural[1]:
        device.warn("%s: %s range %d..%d is outside what a %s carries "
                    "(%d..%d), so the control keeps the natural range"
                    % (where, what, lo, hi, what, natural[0], natural[1]))
        device.stats["range_dropped"] += 1
        return natural
    return lo, hi


def convert_parameters(device, rows):
    """Append one to three controls per row."""
    saw_both = False
    saw_second_cc = False
    saw_usage_prose = False
    saw_prose = False
    saw_scale = False
    for row in rows:
        if row.empty():
            continue
        name = clean(row.str("parameter_name"))
        if not name:
            device.warn("line %d: no parameter name, skipped" % row.line)
            device.stats["dropped"] += 1
            continue
        device.stats["rows"] += 1

        cc_msb = row.num("cc_msb", -1)
        cc_lsb = row.num("cc_lsb", -1)
        cc_min = row.num("cc_min_value", 0)
        cc_max = row.num("cc_max_value", 127)
        cc_default = row.num("cc_default_value", -1)
        nrpn_msb = row.num("nrpn_msb", -1)
        nrpn_lsb = row.num("nrpn_lsb", -1)
        nrpn_min = row.num("nrpn_min_value", 0)
        nrpn_max = row.num("nrpn_max_value", 16383)
        nrpn_default = row.num("nrpn_default_value", -1)

        has_cc = cc_msb >= 0
        # An NRPN needs both halves of its parameter number; one alone
        # addresses nothing.
        has_nrpn = nrpn_msb >= 0 and nrpn_lsb >= 0
        if not has_cc and not has_nrpn:
            # A parameter the dataset documents as not MIDI-reachable.
            device.warn("parameter %r: neither a CC nor an NRPN number, "
                        "skipped" % name)
            device.stats["dropped"] += 1
            continue
        if has_cc and cc_msb > 127:
            device.warn("parameter %r: cc_msb %d is not a CC number, skipped"
                        % (name, cc_msb))
            device.stats["dropped"] += 1
            continue
        if has_nrpn and (nrpn_msb > 127 or nrpn_lsb > 127):
            device.warn("parameter %r: NRPN parameter number %d/%d is not two "
                        "7-bit halves, skipped" % (name, nrpn_msb, nrpn_lsb))
            device.stats["dropped"] += 1
            continue

        centered = row.str("orientation") == "centered"
        usage_text = clean(row.str("usage"))
        usage = parse_usage(usage_text)
        if usage_text and not usage:
            device.stats["usage_refused"] += 1
            device.warn("parameter %r: usage does not conform to the "
                        "dataset's grammar, no labels" % name)
        elif usage and usage_overlaps(usage):
            device.stats["usage_overlapping"] += 1
            device.warn("parameter %r: usage ranges overlap each other, no "
                        "labels" % name)

        group = group_of(row.str("section"))
        where = "parameter %r" % name

        # Whether cc_lsb is the low half of one 14-bit parameter or a second,
        # unrelated CC: the dataset uses the column for both, and the range
        # decides, not the column.
        is14 = cc_lsb >= 0 and cc_max > 127
        second_cc = cc_lsb >= 0 and not is14

        pending = []
        # A wholly continuous field is where a scale may hide; counting the
        # candidates is what makes the residue measurable.
        if usage and all(r.continuous for r in usage):
            device.stats["scale_candidates"] += 1
        # A field the grammar refused is not "nothing to express": it is the
        # case where the prose carries the most.
        whole = not usage_text
        if has_cc:
            natural = NATURAL["cc14"] if is14 else NATURAL["cc"]
            lo, hi = bounded(cc_min, cc_max, natural, where, device,
                             "cc14" if is14 else "cc")
            default = cc_default if lo <= cc_default <= hi else None
            if cc_default >= 0 and default is None:
                device.warn("%s: cc_default_value %d is outside %d..%d, "
                            "dropped" % (where, cc_default, lo, hi))
            labels, full = labels_for(usage, lo, hi) if usage else (None,
                                                                    False)
            scale = scale_for(usage, lo, hi)
            saw_scale = saw_scale or scale is not None
            whole = whole or full
            message = OrderedDict()
            message["type"] = "cc14" if is14 else "cc"
            message["channel"] = None
            message["number"] = cc_msb
            if is14:
                message["lsb"] = cc_lsb
            pending.append((message,
                            value_block(lo, hi, natural, default, centered,
                                        labels, scale),
                            "",
                            "CC %d/%d" % (cc_msb, cc_lsb) if is14
                            else "CC %d" % cc_msb))
            if second_cc:
                saw_second_cc = True
                message = OrderedDict()
                message["type"] = "cc"
                message["channel"] = None
                message["number"] = cc_lsb
                # The enumeration the row states names the values of the
                # parameter as the first CC carries them, so it is not
                # repeated on the second.
                pending.append((message,
                                value_block(lo, hi, NATURAL["cc"], default,
                                            centered, None, scale),
                                " LSB", "CC %d" % cc_lsb))
        if has_nrpn:
            natural = NATURAL["nrpn"]
            lo, hi = bounded(nrpn_min, nrpn_max, natural, where, device,
                             "nrpn")
            default = nrpn_default if lo <= nrpn_default <= hi else None
            if nrpn_default >= 0 and default is None:
                device.warn("%s: nrpn_default_value %d is outside %d..%d, "
                            "dropped" % (where, nrpn_default, lo, hi))
            labels, full = labels_for(usage, lo, hi) if usage else (None,
                                                                    False)
            scale = scale_for(usage, lo, hi)
            saw_scale = saw_scale or scale is not None
            whole = whole or full
            message = OrderedDict()
            message["type"] = "nrpn"
            message["channel"] = None
            message["number"] = nrpn_msb
            message["lsb"] = nrpn_lsb
            pending.append((message,
                            value_block(lo, hi, natural, default, centered,
                                        labels, scale),
                            " (NRPN)" if has_cc else "",
                            "NRPN %d:%d" % (nrpn_msb, nrpn_lsb)))
            if has_cc:
                saw_both = True

        prose = [row.str("parameter_description"), row.str("notes")]
        if usage_text and not whole:
            # The `~` ranges' names -- "0-100", "-64 to +63", "Left" -- are the
            # parameter's logical scale, and the format has nowhere else for
            # them.
            prose.append("Usage: " + usage_text)
            saw_usage_prose = True
        description = join_prose(prose)
        saw_prose = saw_prose or description is not None

        scaled = sum(1 for _, value, _, _ in pending if "scale" in value)
        device.stats["scales"] += scaled
        if scaled:
            device.stats["scale_rows"] += 1

        for message, value, qualifier, address in pending:
            doc = OrderedDict()
            doc["name"] = None          # filled in once collisions are known
            doc["kind"] = "parameter"
            if group is not None:
                doc["group"] = group
            doc["direction"] = "out"
            doc["message"] = message
            doc["value"] = value
            if description:
                doc["description"] = description
            device.controls.append(
                Control(doc, group, name, qualifier, address,
                        len(device.controls)))

    if saw_both:
        device.notes.append(NOTE_BOTH_ADDRESSES)
    if saw_second_cc:
        device.notes.append(NOTE_SECOND_CC)
    if saw_scale:
        device.notes.append(NOTE_SCALE)
    return saw_usage_prose, saw_prose


def convert_triggers(device, rows):
    saw_usage_prose = False
    saw_prose = False
    saw_scale = False
    saw_null_channel = False
    saw_velocity_dropped = False
    for row in rows:
        if row.empty():
            continue
        name = clean(row.str("sound_name"))
        if not name:
            device.warn("line %d: no sound name, skipped" % row.line)
            device.stats["dropped"] += 1
            continue
        device.stats["rows"] += 1

        note_min = row.num("note_number_min_value", -1)
        note_max = row.num("note_number_max_value", note_min)
        if note_min < 0 or note_max < note_min or note_max > 127:
            device.warn("sound %r: note range outside 0-127, skipped" % name)
            device.stats["dropped"] += 1
            continue
        note_default = row.num("note_number_default_value", -1)

        # `basic`, `auto` and `omni` mean the channel the instrument is set
        # to, which the device settings supply.
        channel = row.num("midi_channel", -1)
        if not 1 <= channel <= 16:
            channel = None
            saw_null_channel = True

        usage_text = clean(row.str("velocity_usage"))
        usage = parse_usage(usage_text)
        if usage_text and not usage:
            device.stats["usage_refused"] += 1
            device.warn("sound %r: velocity_usage does not conform to the "
                        "dataset's grammar, no labels" % name)
        elif usage and usage_overlaps(usage):
            device.stats["usage_overlapping"] += 1
            device.warn("sound %r: velocity_usage ranges overlap each other, "
                        "no labels" % name)

        message = OrderedDict()
        message["type"] = "note"
        message["channel"] = channel
        value = OrderedDict()
        value["mode"] = "absolute"
        whole = not usage_text
        if note_max > note_min:
            # The note number is the value; velocity is not modelled.
            message["range"] = OrderedDict((("from", note_min),
                                            ("to", note_max)))
            if (note_min, note_max) != NATURAL["note"]:
                value["min"] = note_min
                value["max"] = note_max
            if note_min <= note_default <= note_max:
                value["default"] = note_default
            if usage_text:
                whole = False
                saw_velocity_dropped = True
            address = "notes %d-%d" % (note_min, note_max)
        else:
            message["number"] = note_min
            labels, full = (labels_for(usage, *NATURAL["note"]) if usage
                            else (None, False))
            whole = whole or full
            scale = scale_for(usage, *NATURAL["note"])
            if scale:
                value["scale"] = scale
                saw_scale = True
            if labels:
                value["labels"] = labels
            address = "note %d" % note_min

        prose = [row.str("sound_description"), row.str("comments")]
        if usage_text and not whole:
            prose.append("Velocity usage: " + usage_text)
            saw_usage_prose = True
        description = join_prose(prose)
        saw_prose = saw_prose or description is not None

        if usage and all(r.continuous for r in usage):
            device.stats["scale_candidates"] += 1
        if "scale" in value:
            device.stats["scales"] += 1
            device.stats["scale_rows"] += 1

        group = group_of(row.str("section"))
        doc = OrderedDict()
        doc["name"] = None
        doc["kind"] = "pad"
        if group is not None:
            doc["group"] = group
        doc["direction"] = "out"
        doc["message"] = message
        doc["value"] = value
        if description:
            doc["description"] = description
        device.controls.append(
            Control(doc, group, name, "", address, len(device.controls)))

    if saw_null_channel:
        device.notes.append(NOTE_CHANNEL_TRIGGER)
    if saw_velocity_dropped:
        device.notes.append(NOTE_VELOCITY_UNMODELLED)
    if saw_scale:
        device.notes.append(NOTE_SCALE)
    return saw_usage_prose, saw_prose


def resolve_names(device):
    """Give every control a name distinct within its group.

    Two controls of one name in one group is an error in the format and a
    control the user can never reach alone, and it happens for two reasons the
    dataset intends: a row states two addresses for one parameter, and the
    same parameter name may legitimately repeat on several CC numbers.  The
    address is the one thing that separates them, so the address is what the
    qualifier names.
    """
    qualified = 0
    buckets = {}
    for control in device.controls:
        buckets.setdefault((group_key(control.group), control.name(False)),
                           []).append(control)
    final = {}
    for key, group in buckets.items():
        with_address = len(group) > 1
        for control in group:
            name = control.name(with_address)
            if with_address:
                qualified += 1
            final.setdefault((key[0], name), []).append(control)
    for (levels, name), group in final.items():
        if len(group) == 1:
            group[0].doc["name"] = name
            continue
        # Two rows of one name on one address: the dataset documents the same
        # control twice, and only the row order tells them apart.
        for n, control in enumerate(sorted(group, key=lambda c: c.order), 1):
            control.doc["name"] = name if n == 1 else "%s #%d" % (name, n)
            qualified += 1
    return qualified


def build_source(device, repo, project, url, notes):
    src = OrderedDict()
    src["format"] = SOURCE_FORMAT

    primary = device.param_path or device.trigger_path
    secondary = device.trigger_path if device.param_path else None

    raws = {}
    rels = []
    stale = []
    for path in (primary, secondary):
        if path is None:
            continue
        with open(path, "rb") as fh:
            raws[path] = fh.read()
        if repo is None or not repo.head:
            continue
        rel = repo_path(path)
        if rel not in repo.blobs:
            stale.append(
                "%s is not at %s in the checkout %s was read from, so no "
                "authorship could be taken for it"
                % (rel, repo.head, os.path.basename(path)))
        elif repo.blobs[rel] != blob_sha1(raws[path]):
            stale.append(
                "the converted bytes of %s differ from %s at commit %s, so "
                "the commit is not pinned" % (os.path.basename(path), rel,
                                              repo.head))
        else:
            rels.append(rel)

    if rels and repo_path(primary) in rels:
        up = OrderedDict()
        up["project"] = project
        up["url"] = url
        up["commit"] = repo.head
        up["path"] = repo_path(primary)
        if repo.ref:
            up["ref"] = repo.ref
        src["upstream"] = up

    raw = raws[primary]
    src["file"] = OrderedDict((
        ("name", os.path.basename(primary)),
        ("sha256", hashlib.sha256(raw).hexdigest()),
        ("bytes", len(raw)),
    ))
    src["license"] = OrderedDict((("spdx", LICENSE_SPDX),
                                  ("from", LICENSE_FROM),
                                  ("path", LICENSE_PATH)))

    if rels:
        authors, dates = git_authors_and_dates(repo, rels)
        if authors:
            src["authors"] = authors
        if dates:
            src["dates"] = dates
    src["converter"] = CONVERTER

    out = list(notes)
    if secondary is not None:
        # `source.file` names one file and this device was built from two.
        # The second is pinned here so the conversion stays reproducible.
        sraw = raws[secondary]
        out.append(
            "the note controls come from the sibling triggers file %s, sha256 "
            "%s, %d bytes, which the format's single source.file cannot name"
            % (os.path.basename(secondary),
               hashlib.sha256(sraw).hexdigest(), len(sraw)))
    out.extend(stale)
    out.append(README_NOTICE)
    out.extend(device.warnings)
    if out:
        src["notes"] = out
    return src


def convert(device, repo, project, url, warn):
    param_rows = None
    trigger_rows = None
    if device.param_path is not None:
        with open(device.param_path, "rb") as fh:
            param_rows = rows_of(fh.read(), "parameter_name")
        if param_rows is None:
            device.warn("%s: not a MIDI Guide parameter file, no "
                        "parameter_name column"
                        % os.path.basename(device.param_path))
            device.param_path = None
    if device.trigger_path is not None:
        with open(device.trigger_path, "rb") as fh:
            trigger_rows = rows_of(fh.read(), "sound_name")
        if trigger_rows is None:
            device.warn("%s: not a MIDI Guide triggers file, no sound_name "
                        "column" % os.path.basename(device.trigger_path))
            device.trigger_path = None

    notes = [NOTE_DIRECTION, NOTE_KIND, NOTE_IDENTITY]
    usage_prose = False
    if param_rows:
        notes.append(NOTE_CHANNEL_PARAM)
        prose, described = convert_parameters(device, param_rows)
        usage_prose |= prose
        if described:
            notes.append(NOTE_DESCRIPTION)
    if trigger_rows:
        prose, described = convert_triggers(device, trigger_rows)
        usage_prose |= prose
        if described:
            notes.append(NOTE_DESCRIPTION_TRIGGER)
    # Appended after the per-section notes the two converters queue up.
    notes.extend(device.notes)
    if usage_prose:
        notes.append(NOTE_USAGE)

    qualified = resolve_names(device)
    if qualified:
        notes.append(NOTE_NAME_QUALIFIER)
    # After the names are settled, so that what is compared for a clash is
    # what the document will actually carry.
    echoes, kept = strip_group_echo([c.doc for c in device.controls])
    device.stats["controls"] = len(device.controls)
    device.stats["qualified_names"] = qualified
    device.stats["group_echoes"] = echoes
    device.stats["echo_collisions"] = kept

    if device.param_path is None and device.trigger_path is None:
        return None

    doc = OrderedDict()
    doc["format"] = FORMAT_ID
    doc["manufacturer"] = device.manufacturer
    doc["model"] = device.model
    match = ["%s %s" % (device.manufacturer, device.model), device.model]
    doc["match"] = [m for n, m in enumerate(match) if m not in match[:n]]
    doc["source"] = build_source(device, repo, project, url, notes)
    doc["controls"] = [c.doc for c in device.controls]

    for text in device.warnings:
        warn("%s %s: %s" % (device.manufacturer, device.model, text))
    return doc


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------

def collect_devices(paths):
    """{(manufacturer, model): Device} keyed by the path, which is where the
    dataset states a device's identity."""
    files = []
    for p in paths:
        if os.path.isdir(p):
            for dirpath, dirnames, filenames in os.walk(p):
                dirnames[:] = sorted(d for d in dirnames
                                     if not d.startswith("."))
                for name in sorted(filenames):
                    if name.endswith(".csv"):
                        files.append(os.path.join(dirpath, name))
        else:
            files.append(p)

    devices = OrderedDict()
    for path in sorted(set(files)):
        base = os.path.basename(path)
        manufacturer = os.path.basename(os.path.dirname(os.path.abspath(path)))
        if base.endswith(".triggers.csv"):
            model = base[:-len(".triggers.csv")]
            slot = "trigger_path"
        else:
            model = base[:-len(".csv")]
            slot = "param_path"
        # `template.csv` and `template.triggers.csv` sit at the dataset root
        # and describe no device.
        if model == "template":
            continue
        key = (manufacturer, model)
        device = devices.get(key)
        if device is None:
            devices[key] = device = Device(manufacturer, model)
        setattr(device, slot, path)
    return devices


def dump(doc):
    return json.dumps(doc, indent=1, ensure_ascii=False,
                      separators=(",", ": ")) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="midiguide2midimap.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__.split("Usage\n-----\n", 1)[0].strip(),
        epilog=__doc__.split("How the mapping works\n", 1)[1].strip())
    ap.add_argument("inputs", nargs="+", metavar="INPUT",
                    help="MIDI Guide .csv files, or directories of them")
    ap.add_argument("-o", "--outdir", metavar="DIR",
                    help="write DIR/<Manufacturer>_<Device>.midimap.json for "
                         "each device")
    ap.add_argument("--stdout", action="store_true",
                    help="write the converted maps to stdout instead of files")
    ap.add_argument("--report", metavar="FILE",
                    help="write a JSON conversion report (counts, warnings)")
    ap.add_argument("--upstream-repo", metavar="DIR",
                    help="git checkout the inputs come from; enables "
                         "source.upstream, source.authors (git log --follow) "
                         "and source.dates. Without it those are omitted.")
    ap.add_argument("--upstream-project", default=DEFAULT_PROJECT,
                    metavar="NAME", help="default: %(default)s")
    ap.add_argument("--upstream-url", default=DEFAULT_URL, metavar="URL",
                    help="default: %(default)s")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="do not print per-row warnings")
    args = ap.parse_args(argv)

    if not args.outdir and not args.stdout:
        ap.error("one of -o/--outdir or --stdout is required")

    devices = collect_devices(args.inputs)
    if not devices:
        ap.error("no input files")
    if args.outdir:
        os.makedirs(args.outdir, exist_ok=True)

    def warn(msg):
        if not args.quiet:
            print("warning: " + msg, file=sys.stderr)

    repo = Repo(args.upstream_repo) if args.upstream_repo else None
    if repo is not None and repo.head is None:
        ap.error("--upstream-repo %r is not a git checkout"
                 % args.upstream_repo)

    written = {}
    all_stats = []
    for (manufacturer, model), device in devices.items():
        doc = convert(device, repo, args.upstream_project, args.upstream_url,
                      warn)
        stats = OrderedDict()
        stats["manufacturer"] = manufacturer
        stats["model"] = model
        stats.update(device.stats)
        stats["warnings"] = device.warnings
        if doc is None or not doc["controls"]:
            warn("%s %s: no convertible rows" % (manufacturer, model))
            all_stats.append(stats)
            continue
        blob = dump(doc)
        if args.stdout:
            sys.stdout.write(blob)
        if args.outdir:
            name = slug(manufacturer, model) + ".midimap.json"
            if name in written:
                warn("%s %s: output name %s is already taken by %s, skipped"
                     % (manufacturer, model, name, written[name]))
                all_stats.append(stats)
                continue
            written[name] = "%s/%s" % (manufacturer, model)
            with open(os.path.join(args.outdir, name), "w",
                      encoding="utf-8", newline="\n") as fh:
                fh.write(blob)
            stats["output"] = name
        all_stats.append(stats)

    if args.report:
        with open(args.report, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"devices": all_stats}, indent=1,
                                ensure_ascii=False) + "\n")
    if not args.quiet:
        print("converted %d device(s), %d control(s), %d row(s) dropped"
              % (sum(1 for s in all_stats if s["controls"]),
                 sum(s["controls"] for s in all_stats),
                 sum(s["dropped"] for s in all_stats)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
