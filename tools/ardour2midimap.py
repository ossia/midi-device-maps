#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Convert Ardour "Generic MIDI" binding maps into score MIDI device maps.

Ardour binding maps (``<ArdourMIDIBindings>``, shipped under
``share/midi_maps/`` in the Ardour source tree) describe *what a control does
in Ardour*.  A score device map (``spec/FORMAT.md``, ``score.midi-device/1``)
describes *what the control is on the hardware*.  The interesting part of the
conversion is therefore the naming: ``uri="/route/gain B3"`` is not a control
called "route gain", it is fader 3.

Usage
-----

    ardour2midimap.py -o OUTDIR INPUT [INPUT ...]

``INPUT`` may be a ``.map`` file or a directory (every ``*.map`` in it is
converted).  Each input produces ``OUTDIR/<stem>.midimap.json``.

    ardour2midimap.py --stdout some.map        # print one map, convert nothing
    ardour2midimap.py -o out --report r.json .  # machine-readable statistics

Warnings about bindings that were dropped go to stderr; ``--quiet`` silences
them, ``--report`` collects them.  Output is byte-for-byte reproducible.

How the mapping works
---------------------

*Message*.  ``ctl``/``ctl-toggle``/``ctl-dial`` become ``cc``, ``note``
becomes ``note``, ``pgm`` becomes ``program``, ``pb`` becomes ``pitchbend``,
``rpn``/``nrpn`` become ``rpn``/``nrpn`` (the 14-bit parameter number is split
into ``number``/``lsb``).  ``msg`` is a raw hex message: it is decoded when it
is a channel-voice message and dropped otherwise.  ``sysex`` is always
dropped.  A System message -- SysEx, MIDI Start, MIDI Stop -- addresses no
control and is out of the format's scope, so what the binding was is recorded
in ``source.notes`` instead.

A program change addresses nothing either: its one data byte is the program
number, which is therefore the control's *value* and not a ``number``.  Two
buttons that send different program changes are told apart by ``value.sends``.

*Value bounds* are written only where the message type does not fix them.
0-127 for ``cc``, ``note`` velocity and ``program``, -8192..8191 for
``pitchbend``, and any range at all for a relative encoder are the format's
defaults, and repeating them says nothing.

*Encoders*.  Ardour's four encoder attributes are four different relative
encodings.  Read off ``libs/surfaces/generic_midi/midicontrollable.cc``:

    enc-l   value & 0x40 -> decrement by (value & 0x3f)      signed_bit
    enc-r   value & 0x40 -> increment by (value & 0x3f)      signed_bit_2
    enc-2   value > 0x40 -> decrement by (0x7f - value)      twos_complement
    enc-b   value > 0x40 -> increment, < 0x40 -> decrement   binary_offset

``rpn-delta``/``nrpn-delta`` carry a signed 14-bit delta: relative,
twos_complement.

*Controls*.  One physical control is one MIDI address: bindings that share
``(type, channel, number, lsb)`` are merged into a single control.  That is
what turns a press/release pair (``msg="b0 37 7f"`` + ``msg="b0 37 00"``) or a
knob bound to four plugin parameters at once into one control rather than two
or four.  A binding that pins a data byte contributes it to ``value.sends``;
a control that also carries a binding pinning nothing has no ``sends``, since
the set would not be complete.

*Kind* is inferred from the Ardour target: gain/trim -> fader, pan/plugin
parameter/EQ/send -> knob, solo/mute/rec/select/transport/bank/action ->
button.  Physical evidence then overrides it: a binding written with
``enc-*`` or ``*-delta`` is an endless ``encoder`` whatever it drives, and a
note binding is a ``pad`` when the map's own words or the target (a clip
trigger) say so, a ``key`` when they say "key".

*Names* come, in order of preference, from a trailing same-line comment (the
map author's own label for the control: ``<!-- Big Knob Push -->``, or just
the bracketed legend of ``<!-- [Button 3] transport Stop -->``); then from a
section comment that covers exactly one control, which is a label and not a
section; then from the kind plus a position, the ``B<n>``/``S<n>`` argument of
the Ardour URI being the physical position, so ``/route/gain B3`` is
"Fader 3".  Where those hints are absent or collide, the controls of a kind
are numbered sequentially in document order, taking the lowest free number.

*Groups* come from the map's own section comments (``<!-- solos -->``,
``<!-- Gain controls. -->``), which are the best available hint at the
hardware's layout.  Prose, attributions and instructions are filtered out.  A
heading that carries a colon of its own (``Bank B : Equalizer``) is written as
the array of its levels, so the split is not left to the reader.

*Preset* is extracted from the ``name`` attribute and the comments whenever
the map states that a device preset, program or mode is required -- most of
these maps are written against one preset and are useless without it.
*Requires* is its counterpart for a reconfiguration that is not a selectable
name ("set the Solo buttons to toggle in the Korg editor"): the sentence that
states it is lifted out of the comments verbatim, since the spec wants the
source's own words.

*Provenance*.  The converted document is a derived work of GPL data, so
``source`` carries the attribution: the upstream repository and the exact
commit converted, the sha256 and size of the bytes read, the licence, every
author (from ``git log --follow`` over the source file, plus any author the
file declares about itself, verbatim), and the first and last date the file
was touched.  Pass ``--upstream-repo`` to enable the git-derived half; without
it those fields are omitted rather than guessed.  No conversion timestamp is
ever written: re-running over unchanged inputs produces identical bytes.

*Notes*.  ``source.notes`` collects, in that order, what the source said and
has nowhere else to go; the ``DeviceInfo`` topology, which has no field;
System-message bindings that were dropped; and the two inferences the spec
asks a converter to declare -- how ``direction`` was derived, and how a
relative ``encoding`` was read off Ardour's attribute names.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import OrderedDict

FORMAT_ID = "score.midi-device/1"
SOURCE_FORMAT = "ardour-midi-binding-map"
SOURCE_LICENSE = "GPL-2.0-or-later"
# where the licence was established, relative to the upstream repository
SOURCE_LICENSE_PATH = "COPYING"
CONVERTER = OrderedDict((("name", "ardour2midimap"), ("version", "2")))
DEFAULT_PROJECT = "Ardour"
DEFAULT_URL = "https://github.com/Ardour/ardour"

DIRECTION_NOTE = (
    "direction is derived, not stated: an Ardour binding map describes what "
    "the hardware sends, so every control is \"in\"")
DIRECTION_NOTE_MOTORISED = (
    DIRECTION_NOTE + ", except the faders, which the DeviceInfo declares "
    "motorised and which are therefore \"both\"")
ENCODING_NOTE = (
    "value.encoding is inferred, not stated: Ardour's enc-l, enc-r, enc-2, "
    "enc-b and *-delta attributes are read as the encodings "
    "libs/surfaces/generic_midi/midicontrollable.cc decodes them as")

# --------------------------------------------------------------------------
# scanning
#
# The maps are hand-written and not all of them are well-formed XML (one holds
# a stray base64 blob, several use "--" inside comments).  They are also
# line-oriented in a way that matters: a comment on the same line as a binding
# is that binding's label, a comment on its own line is a section heading.  So
# they are scanned rather than parsed as a tree.
# --------------------------------------------------------------------------

RE_COMMENT = re.compile(r"<!--.*?-->", re.S)
RE_ELEMENT = re.compile(r"<(ArdourMIDIBindings|DeviceInfo|Binding)\b([^>]*)>")
RE_ATTR = re.compile(r"([A-Za-z_][\w.-]*)\s*=\s*\"([^\"]*)\"")

# how many consecutive comment lines make a prose block rather than headings
PROSE_RUN = 4


class Item:
    __slots__ = ("tag", "attrs", "start", "end", "line", "label", "group", "raw")

    def __init__(self, tag, attrs, start, end, line, raw):
        self.tag = tag
        self.attrs = attrs
        self.start = start
        self.end = end
        self.line = line
        self.raw = raw
        self.label = None
        self.group = None


class Comment:
    __slots__ = ("start", "end", "raw", "line", "standalone", "heading",
                 "used", "inner")

    def __init__(self, start, end, raw, line, standalone):
        self.start = start
        self.end = end
        self.raw = raw
        self.inner = raw[4:-3]
        self.line = line
        self.standalone = standalone
        self.heading = None      # cleaned section heading, if it reads as one
        self.used = False        # consumed as a group, a label or an author


def scan(text):
    """Return (root_attrs, deviceinfo_attrs, [Item], [Comment])."""
    comments = [(m.start(), m.end(), m.group(0)) for m in RE_COMMENT.finditer(text)]
    cstarts = [c[0] for c in comments]

    def in_comment(pos):
        # comments never nest in these files
        for a, b, _ in comments:
            if a <= pos < b:
                return True
            if a > pos:
                break
        return False

    line_of = _line_indexer(text)

    root = {}
    devinfo = {}
    items = []
    for m in RE_ELEMENT.finditer(text):
        if in_comment(m.start()):
            continue
        attrs = OrderedDict(RE_ATTR.findall(m.group(2)))
        if m.group(1) == "ArdourMIDIBindings":
            if not root:
                root = attrs
            continue
        if m.group(1) == "DeviceInfo":
            if not devinfo:
                devinfo = attrs
            continue
        items.append(Item("Binding", attrs, m.start(), m.end(),
                          line_of(m.start()), m.group(0)))

    # attach labels (same-line trailing comment) and groups (preceding
    # standalone comment)
    for it in items:
        eol = text.find("\n", it.end)
        if eol < 0:
            eol = len(text)
        tail = text[it.end:eol]
        tm = re.match(r"\s*<!--(.*?)-->\s*$", tail)
        if tm:
            it.label = _clean_label(tm.group(1))

    crecs = []
    for a, b, raw in comments:
        bol = text.rfind("\n", 0, a) + 1
        standalone = text[bol:a].strip() == ""
        c = Comment(a, b, raw, line_of(a), standalone)
        if standalone:
            c.heading = _clean_group(raw)
        crecs.append(c)

    # a control's label is a trailing comment, which is never a heading
    for c in crecs:
        if not c.standalone:
            c.used = True

    # a run of consecutive comment lines with no binding between them is a
    # prose block (a preamble, an explanation), not a stack of section
    # headings; "page 4: send 3 level." must not become a group
    timeline = sorted([(it.start, 0, it) for it in items] +
                      [(c.start, 1, c) for c in crecs if c.standalone])
    run = []
    for _, what, obj in timeline + [(0, 0, None)]:
        if what == 1:
            run.append(obj)
            continue
        if len(run) >= PROSE_RUN:
            for c in run:
                c.heading = None
        run = []

    # group: the most recent standalone comment that reads like a heading
    heading = None
    ci = 0
    for it in items:
        while ci < len(crecs) and crecs[ci].start < it.start:
            if crecs[ci].heading:
                heading = crecs[ci].heading
                crecs[ci].used = True
            ci += 1
        it.group = heading
    return root, devinfo, items, crecs


def _line_indexer(text):
    starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            starts.append(i + 1)

    def line_of(pos):
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    return line_of


# --------------------------------------------------------------------------
# comment cleaning
# --------------------------------------------------------------------------

LABEL_REJECT = re.compile(
    r"(<|=|\bBinding\b|\bArdour\b|\bhttp|@|\bTODO\b|\bNOTE\b|\bvalue\b|"
    r"\bCC\s*\d|\bch\s*\d|\buri\b)", re.I)

GROUP_REJECT_WORDS = re.compile(
    r"^(the|note|notes|warning|todo|fixme|created|based|adapted|contributed|"
    r"intended|updated|map file|this map|this line|set |sets |make sure|"
    r"press |you |if |the keyboard|add |place |for this|where a|it will|"
    r"i'm |i |http|copied|ergo|some advice|standard|works with|use |uses )",
    re.I)

GROUP_TRUNCATE = re.compile(
    r"\s+(?:are|is)\s+mapped\b|\s+mapped\s+to\b|\s+mapped\b|\s*;\s|"
    r"\s+\(comment\b", re.I)


def _norm(s):
    return re.sub(r"\s+", " ", s.replace("\t", " ")).strip()


def _clean_label(s):
    s = _norm(s)
    if not s or "\n" in s or len(s) > 28:
        return None
    if LABEL_REJECT.search(s):
        return None
    s = s.strip(" .-:*")
    # "[Button 3] transport Stop": the bracket is the legend on the box, the
    # rest is what the map author made it do
    m = re.match(r"^\[([^\]]{1,20})\]\s*\S", s)
    if m:
        s = m.group(1).strip()
    if not re.search(r"[A-Za-z0-9]", s):
        return None
    if len(s) < 1 or len(s) > 28:
        return None
    return s


def group_value(s):
    """A group heading as the format wants it.

    The string form nests on ``:``; a heading that carries a colon of its own
    ("Bank B : Equalizer", "Group 1: ( Pan 1 / CH 1 )") is written as the
    array of its levels so the split and its whitespace are not left to the
    reader.
    """
    if ":" not in s:
        return s
    parts = [p.strip() for p in s.split(":")]
    parts = [p for p in parts if p]
    return parts if len(parts) > 1 else s


def _clean_group(raw):
    if "\n" in raw:
        return None
    inner = raw[4:-3].strip()
    if inner[:1] in ("-", "*", "•", "+"):
        return None                     # a bullet inside a prose block
    s = _norm(inner)
    if not s or len(s) > 90:
        return None
    if "<" in s or "=" in s or "http" in s or "@" in s:
        return None
    # first sentence only: "Gain controls. Faders are mapped to faders."
    s = re.split(r"\.\s|\.$|:\s*$", s, maxsplit=1)[0]
    s = GROUP_TRUNCATE.split(s, maxsplit=1)[0]
    s = s.strip(" .-:*!_/")
    s = _norm(s)
    # "Set faders", "Set mute buttons beneath faders": an imperative heading,
    # still a heading -- but "Set the BCF2000 to factory preset 2" is not
    m = re.match(r"(?i)^sets?\s+(.{3,40})$", s)
    if m and len(m.group(1).split()) <= 4:
        s = m.group(1)
    if not s or len(s) > 44:
        return None
    if not re.search(r"[A-Za-z]", s):
        return None
    if GROUP_REJECT_WORDS.match(s):
        return None
    if re.match(r"^\d{4}[-/]\d", s):
        return None
    # a continuation line of a prose block, not a heading: real headings are
    # short, or capitalised, or both ("solos", "Gain controls")
    if s[0].islower() and len(s.split()) > 2:
        return None
    return s[0].upper() + s[1:]


# --------------------------------------------------------------------------
# the Ardour binding -> score message mapping
# --------------------------------------------------------------------------

ENCODERS = {
    # attribute -> (FORMAT encoding, note for description or None)
    "enc-l": ("signed_bit", None),
    # enc-r is signed bit with the sign inverted, which the format spells
    # signed_bit_2
    "enc-r": ("signed_bit_2", None),
    "enc-2": ("twos_complement", None),
    "enc-b": ("binary_offset", None),
}

KIND_LABEL = {
    "fader": "Fader",
    "knob": "Knob",
    "encoder": "Encoder",
    "button": "Button",
    "pad": "Pad",
    "key": "Key",
    "wheel": "Wheel",
    "ribbon": "Ribbon",
    "xy": "XY",
    "parameter": "Parameter",
    "other": "Control",
}


class Dropped(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def parse_int(s):
    s = s.strip()
    try:
        if s.lower().startswith("0x"):
            return int(s, 16)
        return int(s, 10)
    except ValueError:
        raise Dropped("unparseable number %r" % s)


def parse_channel(attrs):
    if "channel" not in attrs or attrs["channel"].strip() == "":
        return None
    ch = parse_int(attrs["channel"])
    if not 1 <= ch <= 16:
        raise Dropped("channel %d out of range" % ch)
    return ch


def decode_msg(hexstr):
    """Decode a raw ``msg=`` hex string into (message, data-values)."""
    toks = hexstr.split()
    try:
        b = [int(t, 16) for t in toks]
    except ValueError:
        raise Dropped("msg= is not hex: %r" % hexstr)
    if not b:
        raise Dropped("empty msg=")
    if b[0] == 0xF0:
        raise Dropped("msg= carries a sysex message")
    status = b[0] & 0xF0
    chan = (b[0] & 0x0F) + 1
    if status not in (0x80, 0x90, 0xA0, 0xB0, 0xC0, 0xD0, 0xE0):
        raise Dropped("msg= is not a channel-voice message: %r" % hexstr)
    if status in (0x80, 0x90):
        need, typ, has_num = 3, "note", True
    elif status == 0xA0:
        need, typ, has_num = 3, "poly_aftertouch", True
    elif status == 0xB0:
        need, typ, has_num = 3, "cc", True
    elif status == 0xC0:
        need, typ, has_num = 2, "program", False
    elif status == 0xD0:
        need, typ, has_num = 2, "aftertouch", False
    else:
        need, typ, has_num = 3, "pitchbend", False
    if len(b) < need:
        raise Dropped("truncated msg=: %r" % hexstr)
    msg = OrderedDict((("type", typ), ("channel", chan)))
    if has_num:
        msg["number"] = b[1]
    if typ == "program":
        # a program change addresses nothing: its one data byte is the value
        data = b[1]
    else:
        data = b[2] if need == 3 and has_num else None
    return msg, data


def build_message(attrs):
    """Return (message, value, extra_description, data_value).

    Raises Dropped for anything the format cannot express.
    """
    ch = parse_channel(attrs)

    def cc(num):
        if not 0 <= num <= 127:
            raise Dropped("CC number %d out of range" % num)
        return OrderedDict((("type", "cc"), ("channel", ch), ("number", num)))

    for enc, (encoding, note) in ENCODERS.items():
        if enc in attrs:
            msg = cc(parse_int(attrs[enc]))
            val = OrderedDict((("mode", "relative"), ("encoding", encoding)))
            return msg, val, note, None

    if "ctl" in attrs or "ctl-toggle" in attrs or "ctl-dial" in attrs:
        key = "ctl" if "ctl" in attrs else (
            "ctl-toggle" if "ctl-toggle" in attrs else "ctl-dial")
        msg = cc(parse_int(attrs[key]))
        val = OrderedDict((("mode", "absolute"),))
        note = None
        if key == "ctl-toggle":
            val["momentary"] = False
            note = ("Ardour ctl-toggle: the control latches rather than "
                    "sending a release")
        elif key == "ctl-dial":
            note = "dial; Ardour toggles on a change of rotation direction"
        return msg, val, note, None

    if "note" in attrs:
        num = parse_int(attrs["note"])
        if not 0 <= num <= 127:
            raise Dropped("note number %d out of range" % num)
        msg = OrderedDict((("type", "note"), ("channel", ch), ("number", num)))
        val = OrderedDict((("mode", "absolute"),))
        return msg, val, None, None

    if "pgm" in attrs:
        num = parse_int(attrs["pgm"])
        if not 0 <= num <= 127:
            raise Dropped("program number %d out of range" % num)
        # a program change addresses nothing, so the program number is the
        # control's value and not a `number`
        msg = OrderedDict((("type", "program"), ("channel", ch)))
        val = OrderedDict((("mode", "absolute"),))
        return msg, val, None, num

    if "pb" in attrs:
        msg = OrderedDict((("type", "pitchbend"), ("channel", ch)))
        val = OrderedDict((("mode", "absolute"),))
        return msg, val, None, None

    for key, typ in (("rpn", "rpn"), ("nrpn", "nrpn")):
        if key in attrs:
            p = parse_int(attrs[key])
            if not 0 <= p <= 16383:
                raise Dropped("%s parameter %d out of range" % (key, p))
            msg = OrderedDict((("type", typ), ("channel", ch),
                               ("number", p >> 7), ("lsb", p & 0x7F)))
            val = OrderedDict((("mode", "absolute"),))
            # an RPN is the one 14-bit type whose range the format does not
            # take for granted, so it is spelled out
            if typ == "rpn":
                val["min"] = 0
                val["max"] = 16383
            return msg, val, None, None

    for key, typ in (("rpn-delta", "rpn"), ("nrpn-delta", "nrpn")):
        if key in attrs:
            p = parse_int(attrs[key])
            if not 0 <= p <= 16383:
                raise Dropped("%s parameter %d out of range" % (key, p))
            msg = OrderedDict((("type", typ), ("channel", ch),
                               ("number", p >> 7), ("lsb", p & 0x7F)))
            val = OrderedDict((("mode", "relative"),
                               ("encoding", "twos_complement")))
            return msg, val, "signed 14-bit delta (Ardour %s)" % key, None

    if "sysex" in attrs:
        raise Dropped("sysex binding")
    if "msg" in attrs:
        msg, data = decode_msg(attrs["msg"])
        val = OrderedDict((("mode", "absolute"),))
        return msg, val, None, data

    raise Dropped("no recognised message attribute")


# --------------------------------------------------------------------------
# kind inference
# --------------------------------------------------------------------------

def target_of(attrs):
    for k in ("uri", "function", "action"):
        if k in attrs and attrs[k].strip():
            return k, attrs[k].strip()
    for k in ("uri", "function", "action"):
        if k in attrs:
            return k, ""
    return None, None


def split_uri(uri):
    """'/route/plugin/parameter B1 1 2' -> ('/route/plugin/parameter', 'B1 1 2')"""
    parts = uri.strip().split()
    path = parts[0] if parts else ""
    if path and not path.startswith("/"):
        path = "/" + path          # one map writes uri="route/gain S1"
    return path, " ".join(parts[1:])


def kind_from_target(kind_key, target):
    t = target.lower()
    if kind_key == "uri":
        if "/send/" in t:
            return "knob"
        if "/gain" in t or "/trim" in t:
            return "fader"
        if "pan" in t:
            return "knob"
        if ("plugin/parameter" in t or "/eq/" in t or "/filter/" in t
                or "/compressor/" in t):
            return "knob"
        if any(w in t for w in ("solo", "mute", "recenable", "rec-enable",
                                "select")):
            return "button"
        return "other"
    # function= and action= always sit under a button on the surface
    return "button"


# --------------------------------------------------------------------------
# provenance: git history, declared authorship, licence notices
#
# Rules (FORMAT.md "Rules for metadata"): verbatim, never normalised; omit what
# is unknown rather than writing a placeholder; no conversion timestamp.
# --------------------------------------------------------------------------

US = "\x1f"


class Repo:
    """A git checkout the sources were read from. Results are memoised so a
    run over a whole directory queries each file once."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self._log = {}
        self._head = None
        self._ref = None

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

    def relpath(self, path):
        rel = os.path.relpath(os.path.abspath(path), self.root)
        return None if rel.startswith("..") else rel.replace(os.sep, "/")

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


def git_authors_and_dates(repo, relpath):
    rows = repo.history(relpath)
    if not rows:
        return [], None
    agg = OrderedDict()
    for name, email, date in reversed(rows):        # oldest first
        key = (name, email)
        e = agg.get(key)
        if e is None:
            agg[key] = e = {"commits": 0, "first": date, "last": date}
        e["commits"] += 1
        if date < e["first"]:
            e["first"] = date
        if date > e["last"]:
            e["last"] = date
    authors = []
    for (name, email), e in agg.items():
        a = OrderedDict()
        a["name"] = name
        if email:
            a["email"] = email
        a["commits"] = e["commits"]
        a["first"] = e["first"]
        a["last"] = e["last"]
        a["from"] = "git"
        authors.append(a)
    authors.sort(key=lambda a: (a["first"], a["name"], a.get("email", "")))
    dates = OrderedDict((("created", min(r[2] for r in rows)),
                         ("modified", max(r[2] for r in rows))))
    return authors, dates


RE_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")

DECLARED_PATTERNS = [
    # "2015-01-23 Robert Schneider (robert.schneider@aramar.de)"
    # "2012-6-25 James Roberts: Map file creation"
    re.compile(r"^\s*\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\s+"
               r"(?P<name>[^:(,]{3,48}?)\s*(?:[:(]|$)"),
    # "01-29-2018 Shawn Doherty"
    re.compile(r"^\s*(?P<name>[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,3})\s+"
               r"(?:January|February|March|April|May|June|July|August|"
               r"September|October|November|December)\s+\d"),
    # "Contributed by GMaq", "Map built by Quentin Harley for ...",
    # "Adapted by Carl Hetherington", "contributed by ardour@iokm.uk"
    re.compile(r"\b(?:contributed|created|written|built|adapted|based on file|"
               r"map file)(?:\s+(?:on|at|in)?\s*[\d][\d./-]{3,11})?\s+by\s+"
               r"(?P<name>(?:[A-Z]\.\s*)*[^,.;]{2,48}?)"
               r"(?=\s*[,.;]|\s+for\b|\s+in\b|\s*$)", re.I),
    re.compile(r"\b(?:simplified and updated|updated|modified|adapted)\s+by\s+"
               r"(?P<name>[^,.;]{2,48}?)(?=\s*[,.;]|\s+in\b|\s*$)", re.I),
    # "Based on Nathan Stewart's Alesis_QX25 map"
    re.compile(r"\bbased on\s+(?P<name>[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,2})"
               r"['’]s\b"),
]

DECLARED_REJECT = re.compile(
    r"^(the|this|a|an|it|map|file|midi|ardour|note|preset|version|use|using)\b"
    r"|^\W*$", re.I)


def declared_authors(comments):
    """Authors a map states about itself. `verbatim` is the source line."""
    out = []
    seen = set()
    for c in comments:
        for raw_line in c.inner.splitlines():
            line = raw_line.strip()
            if not line or len(line) > 200:
                continue
            for rx in DECLARED_PATTERNS:
                m = rx.search(line)
                if not m:
                    continue
                name = m.group("name").strip().strip("-–—:,'\"")
                name = re.sub(r"\s+", " ", name).rstrip(".") \
                    if not re.search(r"\b[A-Z]\.$", name) else name
                email = None
                em = RE_EMAIL.search(line)
                if em:
                    email = em.group(0)
                    # "contributed by ardour@iokm.uk": the address is the name
                    if email.startswith(name) or DECLARED_REJECT.match(name):
                        name = email
                if not name or (name != email and DECLARED_REJECT.match(name)):
                    continue
                if not re.search(r"[A-Za-z]", name):
                    continue
                if name.lower() in seen:
                    break
                seen.add(name.lower())
                a = OrderedDict()
                a["name"] = name
                if email:
                    a["email"] = email
                a["from"] = "declared"
                a["verbatim"] = line
                out.append(a)
                break
    return out


# --------------------------------------------------------------------------
# requires: a reconfiguration the map depends on that is not a selectable
# preset ("set the Solo buttons to toggle in the Korg editor").  The spec
# wants it in the source's own words, so a matching sentence is lifted out
# verbatim rather than summarised.
# --------------------------------------------------------------------------

REQUIRES_TRIGGERS = re.compile(
    r"\byou (?:have|need) to\b|\byou must set\b|"
    r"\bin order for this map to work\b|\bmust be set to\b|\breconfigure\b|"
    r"\bfor this map to function properly\b|\bI'?d recommend\b|"
    r"\bpress the\b[^.]{0,40}\bto switch\b|\bset\b[^.]{0,80}\bto toggle\b",
    re.I)

# a line that starts a new remark rather than continuing the previous one
RE_DATED_LINE = re.compile(r"^\s*\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}\b")

_TERMINATORS = ".!?"
MAX_LEAD_IN = 3
MAX_TAIL = 6


def _requires_lines(crecs):
    """[(comment index, line index, text)] over standalone comment lines.

    `None` text marks a break: a blank line, a commented-out element, a URL,
    or a gap in the file.  A requirement never runs across one.  These maps
    hard-wrap a remark over several consecutive one-line comments, so two
    comments on adjacent lines are one piece of prose.
    """
    out = []
    prev_end = None
    for ci, c in enumerate(crecs):
        if not c.standalone:
            continue
        if prev_end is not None and c.line != prev_end + 1:
            out.append((ci, -1, None))
        prev_end = c.line + c.raw.count("\n")
        for li, raw in enumerate(c.inner.splitlines()):
            s = _norm(raw)
            if (not s or not re.search(r"[A-Za-z]", s) or "<" in s
                    or "http" in s.lower() or "@" in s):
                s = None
            out.append((ci, li, s))
    return out


def _ends_sentence(text):
    if text.endswith("..."):
        return False       # "as in ..." is a continuation, not a full stop
    return text[-1:] in _TERMINATORS


RE_BULLET = re.compile(r"^[-*•+]\s")


def join_remarks(lines):
    """Group hard-wrapped comment lines back into whole remarks.

    These maps wrap one remark over several comment lines, and `source.notes`
    wants a remark per entry, not a fragment per line.  A line continues the
    previous one unless the previous one finished a sentence; a bullet, a
    changelog date and a `None` (a break) each start a new remark.
    """
    out = []
    cur = []
    for s in lines:
        if s is None or (cur and (_ends_sentence(cur[-1]) or RE_BULLET.match(s)
                                  or RE_DATED_LINE.match(s))):
            if cur:
                out.append(" ".join(cur))
                cur = []
        if s is not None:
            cur.append(s)
    if cur:
        out.append(" ".join(cur))
    return out


def extract_requires(crecs):
    """Return (requires string or None, {comment index: {line index}})."""
    lines = _requires_lines(crecs)
    spans = []
    for i, (_, _, s) in enumerate(lines):
        if s is None or not REQUIRES_TRIGGERS.search(s):
            continue
        if any(a <= i <= b for a, b in spans):
            continue

        lo = i
        # a lead-in the requirement hangs off: "Some advice: ... :", "To fix
        # them:", or a line the trigger line simply continues
        for _ in range(MAX_LEAD_IN):
            prev = lines[lo - 1][2] if lo > 0 else None
            if prev is None or RE_DATED_LINE.match(prev):
                break
            if prev.endswith((":", ",")):
                lo -= 1
                continue
            if lines[lo][2][:1].islower():
                lo -= 1                 # the trigger line is a continuation
                continue
            break

        hi = i
        text = " ".join(lines[j][2] for j in range(lo, hi + 1))
        skipped_blank = False
        while not _ends_sentence(text) and hi - i < MAX_TAIL:
            nxt = lines[hi + 1][2] if hi + 1 < len(lines) else None
            if nxt is None:
                # a hard-wrapped remark may be split over two comment blocks
                after = lines[hi + 2][2] if hi + 2 < len(lines) else None
                if (skipped_blank or after is None
                        or not re.match(r"^(?:[a-z]|And\b)", after)):
                    break
                skipped_blank = True
                hi += 2
            else:
                if RE_DATED_LINE.match(nxt):
                    break
                hi += 1
            text = " ".join(lines[j][2] for j in range(lo, hi + 1)
                            if lines[j][2])
        spans.append((lo, hi))

    if not spans:
        return None, {}

    out = []
    consumed = {}
    for lo, hi in spans:
        text = " ".join(lines[j][2] for j in range(lo, hi + 1) if lines[j][2])
        # the requirement starts at its own sentence, not at whatever shared
        # the line with it
        trig = REQUIRES_TRIGGERS.search(text)
        head = text[:trig.start()] if trig else text
        cut = max(head.rfind(". "), head.rfind("! "), head.rfind("? "))
        if cut >= 0:
            text = text[cut + 2:]
        text = _norm(text)
        if text and text not in out:
            out.append(text)
            for j in range(lo, hi + 1):
                ci, li, s = lines[j]
                if s is not None:
                    consumed.setdefault(ci, set()).add(li)
    return (" ".join(out) or None), consumed


RE_NOTICE = re.compile(
    r"(copyright|\(c\)\s*\d{4}|©|SPDX-License-Identifier|"
    r"GNU General Public License|free software|licen[cs]e[ds]? under|"
    r"all rights reserved)", re.I)


def license_notices(text):
    """Copyright and permission lines found in the source file, verbatim."""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or len(s) > 300:
            continue
        if RE_NOTICE.search(s):
            s = re.sub(r"^<!--\s?|\s?-->$", "", s).rstrip()
            if s and s not in out:
                out.append(s)
    return out


def build_source(path, raw_bytes, comments, repo, project, url):
    src = OrderedDict()
    src["format"] = SOURCE_FORMAT
    rel = repo.relpath(path) if repo else None
    if repo and repo.head and rel:
        up = OrderedDict()
        up["project"] = project
        up["url"] = url
        up["commit"] = repo.head
        up["path"] = rel
        if repo.ref:
            up["ref"] = repo.ref
        src["upstream"] = up
    src["file"] = OrderedDict((
        ("name", os.path.basename(path)),
        ("sha256", hashlib.sha256(raw_bytes).hexdigest()),
        ("bytes", len(raw_bytes)),
    ))
    lic = OrderedDict((("spdx", SOURCE_LICENSE), ("from", "upstream project"),
                       ("path", SOURCE_LICENSE_PATH)))
    notices = license_notices(raw_bytes.decode("utf-8", "replace"))
    if notices:
        lic["notices"] = notices
    src["license"] = lic

    authors = []
    dates = None
    if repo and rel:
        authors, dates = git_authors_and_dates(repo, rel)
    authors = list(authors) + declared_authors(comments)
    if authors:
        src["authors"] = authors
    if dates:
        src["dates"] = dates
    src["converter"] = CONVERTER
    return src, bool(authors), notices


# --------------------------------------------------------------------------
# per-file conversion
# --------------------------------------------------------------------------

PRESET_PATTERNS = [
    (re.compile(r"factory settings,\s*(\d+)\s*\(([^)]+)\)", re.I),
     lambda m: "Factory preset %s (%s)" % (m.group(1), m.group(2).strip())),
    (re.compile(r"factory preset\s*(?:number\s*)?(\d+)", re.I),
     lambda m: "Factory preset %s" % m.group(1)),
    (re.compile(r"\buse\s+preset\s*#?\s*(\d+)", re.I),
     lambda m: "Preset %s" % m.group(1)),
    (re.compile(r"\bpreset(?:\s*/\s*\w+)?\s*#?\s*(\d+)", re.I),
     lambda m: "Preset %s" % m.group(1)),
    (re.compile(r"\(\s*preset\s*#?\s*(\d+)\s*\)", re.I),
     lambda m: "Preset %s" % m.group(1)),
    (re.compile(r"\bpreset that you need to send\b", re.I),
     lambda m: "Custom preset (the source file carries the sysex dump)"),
    (re.compile(r"'P\.(\d+)'", re.I),
     lambda m: "Program %s" % m.group(1)),
    (re.compile(r"\bprogram\s*#?\s*(\d+)", re.I),
     lambda m: "Program %s" % m.group(1)),
    (re.compile(r"\bmode\s*#\s*(\d+)", re.I),
     lambda m: "Mode %s" % m.group(1)),
    (re.compile(r"\bmode\s+(\d+)\b", re.I),
     lambda m: "Mode %s" % m.group(1)),
    (re.compile(r"relies on the ([\w \-]+?) preset", re.I),
     lambda m: "%s preset" % m.group(1).strip()),
    (re.compile(r"intended to be used with the preset\s*(\d+)", re.I),
     lambda m: "Preset %s" % m.group(1)),
    (re.compile(r"\bauto-?map should be on\b", re.I),
     lambda m: "Auto-map on"),
    # "... the Behringer BCF2000 in Mackie Control emulation mode"
    (re.compile(r"\b(?:in|using|set to)\s+"
                r"(?P<m>(?:[A-Z][\w-]*\s+){1,3}(?:emulation\s+)?mode)\b"),
     lambda m: m.group("m")[0].upper() + m.group("m")[1:]),
]

# A qualifier carried by the name attribute is a device configuration only when
# it says so; "(2015 Model)" and "(3rd Gen)" are part of the model name.
PRESET_WORDS = re.compile(
    r"\b(preset|mode|program|bank|patch|scene|generic|factory|default|"
    r"analog lab|mcu|normal|eq)\b", re.I)

MODEL_STRIP = [
    re.compile(r"\s*:\s*preset\s*\d+\s*$", re.I),
    re.compile(r"\s*\bfactory preset\s*(?:number\s*)?\d+\s*$", re.I),
    re.compile(r"\s*\(([^)]*)\)\s*$"),
    re.compile(r"\s*\bby\s+\w+\s*$", re.I),
    re.compile(r"\s*-?\s*Transport Controls?\s*$", re.I),
    re.compile(r"\s*\b((?:EQ|Normal|Analog Lab|MCU)(?:\s+\w+)?\s+Mode)\s*$", re.I),
]


def extract_preset_and_model(name, comments):
    """Return (model, preset or None)."""
    model = _norm(name)
    bits = []

    # qualifiers carried by the name attribute itself
    trailing = []
    changed = True
    while changed:
        changed = False
        for rx in MODEL_STRIP:
            m = rx.search(model)
            if m:
                grp = _norm(m.group(1)) if m.re.groups else None
                if grp is not None and not PRESET_WORDS.search(grp):
                    continue          # a model variant, not a configuration
                if grp:
                    trailing.insert(0, grp)
                model = model[:m.start()].rstrip()
                changed = True
    model = model.strip(" -:")

    haystack = [name] + comments
    preset_num = None
    for text in haystack:
        for rx, fmt in PRESET_PATTERNS:
            m = rx.search(text)
            if m:
                preset_num = fmt(m)
                break
        if preset_num:
            break

    if preset_num:
        bits.append(preset_num)
    for t in trailing:
        if not t:
            continue
        if re.fullmatch(r"(?i)factory default|generic|default", t):
            continue          # "factory default" is what an absent preset means
        if preset_num and re.search(r"\d", t) and t.lower() in preset_num.lower():
            continue
        bits.append(t)

    # de-duplicate while preserving order
    seen = set()
    out = []
    for b in bits:
        k = b.lower()
        if k not in seen:
            seen.add(k)
            out.append(b)
    preset = ", ".join(out) if out else None
    return (model or _norm(name)), preset


class Control:
    def __init__(self, key, order):
        self.key = key
        self.order = order
        self.message = None
        self.value = None
        self.kind = None
        self.group = None
        self.labels = []
        self.hint = None
        self.targets = []
        self.notes = []
        self.data_values = []
        self.unpinned = False
        self.momentary = None
        self.line = None
        self.name = None


def convert(path, raw_bytes, comment_names=True, warn=None, repo=None,
            project=DEFAULT_PROJECT, url=DEFAULT_URL):
    text = raw_bytes.decode("utf-8", "replace")
    root, devinfo, items, crecs = scan(text)
    warnings = []

    def warn_(line, msg):
        w = "%s:%s: %s" % (os.path.basename(path), line, msg)
        warnings.append(w)
        if warn:
            warn(w)

    # a required preset is stated in the file header, not in a remark next to
    # binding 90 ("switch to user mode 1" is a description, not a requirement)
    first_start = items[0].start if items else None
    comments = [_norm(c.inner) for c in crecs
                if first_start is None or c.start < first_start]

    name = root.get("name") or os.path.splitext(os.path.basename(path))[0]
    manufacturer = root.get("manufacturer")
    if not manufacturer:
        base = os.path.basename(path)
        manufacturer = re.split(r"[_\- ]", base)[0]
        warn_(1, "no manufacturer attribute; inferred %r from the file name"
              % manufacturer)
    model, preset = extract_preset_and_model(name, comments)

    motorised = str(devinfo.get("motorised", devinfo.get("motorized", "")))
    motorised = motorised.strip().lower() in ("yes", "true", "1")

    requires, requires_lines = extract_requires(crecs)

    controls = OrderedDict()
    n_bindings = 0
    dropped_system = []
    for it in items:
        n_bindings += 1
        kind_key, target = target_of(it.attrs)
        if kind_key is None:
            warn_(it.line, "dropped: binding has no uri=, function= or action=")
            continue
        if not target:
            warn_(it.line, "dropped: binding has an empty %s= (unassigned "
                           "control)" % kind_key)
            continue
        try:
            message, value, note, data = build_message(it.attrs)
        except Dropped as d:
            warn_(it.line, "dropped: %s (%s=%r)" % (d.reason, kind_key, target))
            # a System message addresses no control, so the format has nothing
            # for it to become; the spec asks for what it was in source.notes
            for a in ("sysex", "msg"):
                if a in it.attrs and d.reason.startswith(
                        ("sysex binding", "msg= carries",
                         "msg= is not a channel-voice")):
                    dropped_system.append(
                        "dropped, a System message addresses no control: "
                        "%s=\"%s\" %s=\"%s\""
                        % (a, it.attrs[a], kind_key, target))
                    break
            continue

        if kind_key == "uri":
            tpath, targ = split_uri(target)
        else:
            tpath, targ = target, ""

        kind = kind_from_target(kind_key, tpath)
        if value.get("mode") == "relative":
            kind = "encoder"
        elif message["type"] == "note":
            # a note says nothing on its own: pads, keys and the transport
            # buttons of an MCU-style surface all send notes.  Only call it a
            # pad when the map says so or when it fires a clip.
            ctx = " ".join(filter(None, [it.group or "", it.label or ""]))
            if re.search(r"\bkeys?\b|\bkeyboard\b", ctx, re.I):
                kind = "key"
            elif re.search(r"\bpads?\b|\bgrid\b|\bslots?\b", ctx, re.I):
                kind = "pad"
            elif re.match(r"Cues/trigger", tpath):
                kind = "pad"
        elif "ctl-dial" in it.attrs:
            kind = "knob"

        # one physical control is one MIDI address -- except a program change,
        # which has no address: there the value is what tells two buttons apart
        key = (message["type"], message.get("channel"),
               message.get("number"), message.get("lsb"),
               data if message["type"] == "program" else None)
        c = controls.get(key)
        if c is None:
            c = Control(key, len(controls))
            c.message = message
            c.value = value
            c.kind = kind
            c.group = it.group
            c.line = it.line
            controls[key] = c
        else:
            if c.value.get("mode") != value.get("mode"):
                warn_(it.line, "dropped: %s=%r uses %s on address already "
                               "bound as %s" % (kind_key, target,
                                                value.get("mode"),
                                                c.value.get("mode")))
                continue
        if it.label and it.label not in c.labels:
            c.labels.append(it.label)
        if note and note not in c.notes:
            c.notes.append(note)
        t = tpath + ((" " + targ) if targ else "")
        if t not in c.targets:
            c.targets.append(t)
        if data is None:
            c.unpinned = True            # this binding pins no data value
        elif data not in c.data_values:
            c.data_values.append(data)
        if str(it.attrs.get("momentary", "")).lower() in ("yes", "true", "1"):
            c.momentary = True
        m = re.match(r"([BS])(\d+)\b", targ)
        if m and c.hint is None:
            c.hint = int(m.group(2))

    # -- numbering, per kind, over the whole file -----------------------
    by_kind = OrderedDict()
    for c in controls.values():
        by_kind.setdefault(c.kind, []).append(c)
    for kind, bucket in by_kind.items():
        hints = [c.hint for c in bucket if c.hint is not None]
        usable = len(hints) == len(set(hints))
        used = {}
        if usable:
            for c in bucket:
                if c.hint is not None and c.hint not in used:
                    used[c.hint] = c
                    c.number = c.hint
        nxt = 1
        for c in bucket:
            if getattr(c, "number", None) is None:
                while nxt in used:
                    nxt += 1
                used[nxt] = c
                c.number = nxt
        for c in bucket:
            if c.number is None:
                c.number = 0

    # -- a heading over a single control is that control's label, not a
    #    section: "<!-- Volume knob -->", "<!-- B + left -->", "<!-- Sustain
    #    Pedal -->".  Promote it to the name and leave the control ungrouped
    #    rather than asserting a section it may not belong to.
    per_group = OrderedDict()
    for c in controls.values():
        if c.group:
            per_group.setdefault(c.group, []).append(c)
    for g, members in per_group.items():
        if len(members) == 1 and comment_names:
            members[0].heading_name = g
            members[0].group = None

    # -- names ----------------------------------------------------------
    taken = {}
    for c in controls.values():
        generated = "%s %d" % (KIND_LABEL[c.kind], c.number)
        name_ = None
        if comment_names and c.labels:
            cand = _merge_labels(c.labels)
            if cand:
                name_ = cand
        if name_ is None:
            name_ = getattr(c, "heading_name", None)
        if name_ is None:
            name_ = generated
        slot = (c.group or "", name_.lower())
        if slot in taken:
            name_ = generated
            slot = (c.group or "", name_.lower())
            i = 2
            while slot in taken:
                name_ = "%s (%d)" % (generated, i)
                slot = (c.group or "", name_.lower())
                i += 1
        taken[slot] = c
        c.name = name_

    # -- emit -----------------------------------------------------------
    out_controls = []
    has_relative = False
    for c in controls.values():
        sends = sorted(c.data_values) if (c.data_values and not c.unpinned) \
            else None
        if c.momentary is None and sends and len(sends) > 1 and \
                0 in sends and any(sends):
            c.momentary = True
        if sends is not None:
            c.value["sends"] = sends
        if c.momentary is not None and c.kind in ("button", "pad", "key"):
            c.value["momentary"] = bool(c.momentary)
        if c.value.get("mode") == "relative":
            has_relative = True
        direction = "both" if (motorised and c.kind == "fader") else "in"
        desc = []
        if c.targets:
            desc.append("Ardour: " + "; ".join(c.targets))
        desc.extend(c.notes)
        if motorised and c.kind == "fader":
            desc.append("motorised")
        entry = OrderedDict()
        entry["name"] = c.name
        entry["kind"] = c.kind
        if c.group:
            entry["group"] = group_value(c.group)
        entry["direction"] = direction
        entry["message"] = c.message
        entry["value"] = c.value
        if desc:
            entry["description"] = _norm(" - ".join(desc))
        out_controls.append(entry)

    # -- provenance (marks the comments it consumes as used) -------------
    source, has_authors, notices = build_source(
        path, raw_bytes, crecs, repo, project, url)
    if repo is None:
        warn_(1, "no --upstream-repo: upstream, authors and dates omitted")
    elif not has_authors:
        warn_(1, "no author could be established (not in the repository "
                 "history and the file declares none)")

    # -- what the file says about itself ---------------------------------
    first_binding = items[0].start if items else None
    verbatims = {a.get("verbatim") for a in source.get("authors", ())
                 if a.get("verbatim")}
    description = None
    first_comment = crecs[0] if crecs else None
    # slots are note lines in file order; None breaks a remark in two, so a
    # rejected line, a gap between comments or a line spent elsewhere never
    # welds two unrelated remarks together
    slots = []
    prev_end = None
    for ci, c in enumerate(crecs):
        if not c.standalone:
            continue
        if prev_end is not None and c.line != prev_end + 1:
            slots.append(None)
        prev_end = c.line + c.raw.count("\n")
        header = first_binding is not None and c.start < first_binding
        if c.used and not (header and description is None and c is first_comment):
            slots.append(None)
            continue
        for li, raw_line in enumerate(c.inner.splitlines()):
            line = raw_line.strip()
            if li in requires_lines.get(ci, ()):
                slots.append(None)       # already said, in `requires`
                continue
            if not line or "<Binding" in line or "Binding " in line:
                slots.append(None)
                continue
            if not re.search(r"[A-Za-z]{3}", line):
                slots.append(None)
                continue
            if (description is None and header and " " in line
                    and len(line) >= 12
                    and not (c.used and len(line.split()) < 4)
                    and not _attribution_only(line, verbatims)):
                description = line
                slots.append(None)
                continue
            slots.append(line if not c.used else None)
    notes = join_remarks(slots)

    doc = OrderedDict()
    doc["format"] = FORMAT_ID
    doc["manufacturer"] = manufacturer
    doc["model"] = model
    if preset:
        doc["preset"] = preset
    if requires:
        doc["requires"] = requires
    if description:
        doc["description"] = description
    match = []
    for cand in (("%s %s" % (manufacturer, model)).strip(), model, name):
        cand = _norm(cand)
        if cand and cand not in match:
            match.append(cand)
    if match:
        doc["match"] = match

    # what the source said, then the hardware facts with no field of their
    # own, then what the converter inferred
    if devinfo:
        notes.append("DeviceInfo " + " ".join(
            "%s=%s" % (k, v) for k, v in devinfo.items()) + ".")
    notes.extend(dropped_system)
    notes.append(DIRECTION_NOTE_MOTORISED if motorised else DIRECTION_NOTE)
    if has_relative:
        notes.append(ENCODING_NOTE)
    if notes:
        source["notes"] = notes[0] if len(notes) == 1 else notes
    doc["source"] = source
    doc["controls"] = out_controls

    stats = {
        "file": os.path.basename(path),
        "bindings": n_bindings,
        "controls": len(out_controls),
        "dropped": len([w for w in warnings if ": dropped:" in w]),
        "preset": preset,
        "requires": requires,
        "sends": len([c for c in out_controls if "sends" in c["value"]]),
        "authors": len(source.get("authors", [])),
        "author_names": [a["name"] for a in source.get("authors", [])],
        "git_authors": [a["name"] for a in source.get("authors", [])
                        if a.get("from") == "git"],
        "notices": notices,
        "license": source["license"]["spdx"],
        "warnings": warnings,
    }
    return doc, stats


def _attribution_only(line, verbatims):
    """A line that is nothing but "when, by whom" is credit, not description."""
    words = line.split()
    # a line that opens with a date is a changelog entry: who touched the file
    # and when, never what the device is
    if re.match(r"^\d{1,4}[-/. ]\d{1,2}[-/. ]\d{1,4}\b", line):
        return True
    if line in verbatims and len(words) <= 6:
        return True
    return False


def _merge_labels(labels):
    """One address, several labels ("Big Knob Rotate Left"/"... Right")."""
    if len(labels) == 1:
        return labels[0]
    words = [l.split() for l in labels]
    pref = []
    for i in range(min(len(w) for w in words)):
        col = {w[i] for w in words}
        if len(col) == 1:
            pref.append(words[0][i])
        else:
            break
    if pref:
        return " ".join(pref)
    return labels[0]


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------

def dump(doc):
    return json.dumps(doc, indent=2, ensure_ascii=False,
                      separators=(",", ": ")) + "\n"


def collect_inputs(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for f in sorted(os.listdir(p)):
                if f.endswith(".map"):
                    out.append(os.path.join(p, f))
        else:
            out.append(p)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="ardour2midimap.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__.split("Usage\n-----\n", 1)[0].strip(),
        epilog=__doc__.split("How the mapping works\n", 1)[1].strip())
    ap.add_argument("inputs", nargs="+", metavar="INPUT",
                    help="Ardour .map files, or directories of them")
    ap.add_argument("-o", "--outdir", metavar="DIR",
                    help="write DIR/<stem>.midimap.json for each input")
    ap.add_argument("--stdout", action="store_true",
                    help="write the converted map to stdout instead of a file")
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
    ap.add_argument("--no-comment-names", action="store_true",
                    help="ignore trailing same-line comments as control names; "
                         "name every control <Kind> <n>")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="do not print per-binding warnings")
    args = ap.parse_args(argv)

    if not args.outdir and not args.stdout:
        ap.error("one of -o/--outdir or --stdout is required")

    inputs = collect_inputs(args.inputs)
    if not inputs:
        ap.error("no input files")
    if args.outdir:
        os.makedirs(args.outdir, exist_ok=True)

    def warn(msg):
        if not args.quiet:
            print("warning: " + msg, file=sys.stderr)

    repo = Repo(args.upstream_repo) if args.upstream_repo else None
    if repo is not None and repo.head is None:
        ap.error("--upstream-repo %r is not a git checkout" % args.upstream_repo)

    all_stats = []
    for path in inputs:
        with open(path, "rb") as fh:
            raw = fh.read()
        doc, stats = convert(path, raw,
                             comment_names=not args.no_comment_names,
                             warn=warn, repo=repo,
                             project=args.upstream_project,
                             url=args.upstream_url)
        if not doc["controls"]:
            warn("%s: no convertible bindings" % os.path.basename(path))
        blob = dump(doc)
        if args.stdout:
            sys.stdout.write(blob)
        if args.outdir:
            stem = os.path.splitext(os.path.basename(path))[0]
            out = os.path.join(args.outdir, stem + ".midimap.json")
            with open(out, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(blob)
            stats["output"] = os.path.basename(out)
        all_stats.append(stats)

    if args.report:
        with open(args.report, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"maps": all_stats}, indent=2,
                                ensure_ascii=False) + "\n")
    if not args.quiet:
        print("converted %d file(s), %d control(s), %d binding(s) dropped"
              % (len(all_stats), sum(s["controls"] for s in all_stats),
                 sum(s["dropped"] for s in all_stats)), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
