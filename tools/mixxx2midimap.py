#!/usr/bin/env python3
"""Convert Mixxx MIDI controller mappings (*.midi.xml) to score MIDI device maps.

Source format
-------------
https://github.com/mixxxdj/mixxx/wiki/Midi-Controller-Mapping-File-Format

A Mixxx mapping binds a raw MIDI message (``<status>`` / ``<midino>``) to a
Mixxx control (``<group>`` + ``<key>``).  The right-hand side is *application*
semantics -- what the control does inside Mixxx -- and per rule 3 of the format
contract it is never used as the control's name.  The left-hand side is the
part we want: it is the physical message the hardware emits.

Hardware naming comes, in order of preference, from:

  1. the per-control ``<description>`` element, when it reads like a hardware
     label rather than a Mixxx control path;
  2. a generated ``Knob 3`` / ``Button 12`` name built from the inferred kind
     and a per-kind counter.

Mixxx ``<options>`` mapping
---------------------------
Honoured (they change the emitted map):

  fourteen-bit-msb / fourteen-bit-lsb
        the two halves are paired into one ``cc14`` control
  selectknob, diff, rot64, rot64inv, rot64fast, hercjog, hercjogfast, spread64
        ``value.mode = relative``.  These are *not* one encoding: the encoder
        each one names is read off Mixxx's own ``MidiController::computeValue``
        (``src/controllers/midi/midicontroller.cpp``), see RELATIVE_OPTS below.
  switch
        the control never sends a release -> ``value.momentary = false``
  button
        value 0 counts as a release -> ``value.momentary = true``
  script-binding
        recorded in ``description``; the message is still authoritative

Ignored, with the reason:

  normal        the default; carries no extra information
  soft-takeover host-side pickup behaviour, not a property of the hardware
  invert        host-side scaling (127 - value); the format has no inversion
                flag, and inverting the min/max would misdescribe the wire
                values the device actually sends

What is read out of the JavaScript
----------------------------------
A ``script-binding`` control's behaviour lives in the mapping's own JS, which is
not converted.  Two facts in it are nonetheless statements about the *hardware*,
so they are read rather than guessed, and every one is recorded in
``source.notes``:

  * a handler that decodes its ``value`` with the signed-bit idiom
    (``value & 0x40``) describes a relative encoder, and which of the two
    signed-bit conventions it is follows from what the set bit means -- a
    decrement is ``signed_bit``, an increment is ``signed_bit_2``.  A body that
    masks with 0x40 only to then subtract 0x80 is sign-extending, which is
    ``twos_complement``, not signed bit at all.
  * a literal SysEx sent from ``init()`` that puts the device into the mode the
    mapping assumes is ``preset.sysex``.  One that the script's own comment
    calls a query, a poll or a keep-alive is not, and neither is a Universal
    SysEx; those are recorded in ``source.notes`` and go no further.

What is dropped
---------------
Per rule 5 the test is the *message*, never what the binding does inside Mixxx:
sysex (0xF0), system common and system realtime (0xF1..0xFF), a garbage status
byte, and any binding with a missing or unparseable status or midino.  Every
drop is reported and recorded in the document's ``source.notes``.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

FORMAT = "score.midi-device/1"
SOURCE_FORMAT = "mixxx-controller-mapping"
CONVERTER = collections.OrderedDict([("name", "mixxx2midimap"), ("version", "2")])

# Mixxx is GPL-2.0-or-later as a project; every mapping in res/controllers is
# part of it, so a converted mapping is a derived work under the same licence.
DEFAULT_LICENSE_SPDX = "GPL-2.0-or-later"
DEFAULT_LICENSE_FROM = "upstream project"
# Mixxx keeps the licence text in LICENSE.  COPYING is a three-line pointer at
# it ("as described in the file LICENSE distributed with the program"), so it
# is LICENSE that establishes the grant and LICENSE that is checkable.
DEFAULT_LICENSE_PATH = "LICENSE"
DEFAULT_UPSTREAM_PROJECT = "Mixxx"
DEFAULT_UPSTREAM_URL = "https://github.com/mixxxdj/mixxx"

# <info> children that are documentation links rather than prose.  The source's
# own key names are kept.
LINK_TAGS = ("forums", "forum", "manual", "wiki")

COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S)
NOTICE_RE = re.compile(r"copyright|\(c\)|gnu |general public license|licen[sc]e|"
                       r"free software|warranty|redistribute", re.I)

# ---------------------------------------------------------------------------
# Mixxx <options> vocabulary
# ---------------------------------------------------------------------------

# Every one of these makes the control relative, but they are three different
# encodings, not one.  Read off MidiController::computeValue in
# src/controllers/midi/midicontroller.cpp:
#
#   rot64, rot64inv  diff = value - 64, added (rot64) or subtracted (rot64inv)
#   rot64fast        diff = (value - 64) * 1.5
#   spread64         value - 64
#         -> 64 is the no-motion value, above increments, below decrements:
#            binary_offset.
#   diff, selectknob  "Interpret 7-bit signed value using two's compliment":
#                     if value >= 64 then value - 128
#   hercjog, hercjogfast  if value > 64 then value - 128
#         -> 1..63 is +1..+63 and 64..127 is -64..-1: twos_complement.
#
# The multipliers (rot64fast's 1.5, hercjogfast's 3) are Mixxx-side
# sensitivity, not a property of the wire, so they change nothing here.
RELATIVE_OPTS = {
    "rot64": "binary_offset",
    "rot64inv": "binary_offset",
    "rot64fast": "binary_offset",
    "spread64": "binary_offset",
    "diff": "twos_complement",
    "selectknob": "twos_complement",
    "hercjog": "twos_complement",
    "hercjogfast": "twos_complement",
}
# rot64inv counts the same delta the opposite way round.  The format has an
# identifier for a sign-inverted signed_bit (signed_bit_2) but none for a
# sign-inverted binary_offset, so the inversion is stated in the control's
# description rather than silently folded into the encoding.
INVERTED_OPTS = {"rot64inv"}

# "snormal" is a typo for "normal" in Stanton-DJC-4.midi.xml.
IGNORED_OPTS = {"normal", "snormal", "soft-takeover", "invert"}
KNOWN_OPTS = set(RELATIVE_OPTS) | IGNORED_OPTS | {
    "fourteen-bit-msb",
    "fourteen-bit-lsb",
    "switch",
    "button",
    "script-binding",
}

# ---------------------------------------------------------------------------
# manufacturer table, built from the <info><name> values in res/controllers
# ---------------------------------------------------------------------------

MANUFACTURERS = [
    "Allen&Heath", "Allen and Heath", "American Audio", "Keith McMillen Instruments",
    "Native Instruments", "DJ TechTools", "DJ-Tech", "MixVibes", "Kontrol DJ",
    "Akai", "Arturia", "Behringer", "Denon", "Electrix", "Evolution", "FaderFox",
    "Gemini", "Hercules", "Icon", "Intech", "Ion", "Korg", "M-Audio", "M-Vave",
    "MidiTech", "Mixman", "Novation", "Numark", "Pioneer", "Reloop", "Roland",
    "Soundless", "Stanton", "Tascam", "TrakProDJ", "Vestax", "Yaeltex",
]

# ---------------------------------------------------------------------------
# kind inference -- ordered, first hit wins.  Conservative per rule 4.
# ---------------------------------------------------------------------------

KIND_HINTS = [
    (r"\b(jog|platter|scratch)\b", "wheel"),
    (r"\b(wheel)\b", "wheel"),
    (r"\b(crossfader|cross[- ]?fade|fader|slider)\b", "fader"),
    (r"\b(pad)\b", "pad"),
    (r"\b(encoder|rotary)\b", "encoder"),
    (r"\b(knob|pot|potentiometer|trim)\b", "knob"),
    (r"\b(ribbon|touch ?strip)\b", "ribbon"),
    (r"\b(x ?/? ?y|xy)\b", "xy"),
    (r"\b(button|btn|switch|pushbutton)\b", "button"),
    (r"\b(led|lamp|light|backlight)\b", "other"),
]

# Descriptions that are really Mixxx control paths, not hardware labels.
APP_NAME_RE = re.compile(
    r"(group_|\[Channel|\[Sampler|\[Effect|\[Master\]|\[Playlist\]|\[Library\]|\[QuickEffect|\[Preview)",
    re.I,
)

GROUP_RE_DECK = re.compile(r"^\[Channel(\d+)\]$", re.I)
GROUP_RE_SAMPLER = re.compile(r"^\[Sampler(\d+)\]$", re.I)
GROUP_RE_PREVIEW = re.compile(r"^\[PreviewDeck(\d+)\]$", re.I)

ENTITY_RE = re.compile(r"<!ENTITY\s+(\w+)\s+\"([^\"]*)\"\s*>")
DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>[]*(\[[^\]]*\])?\s*>", re.S)


GENERATED_NAME_RE = re.compile(
    r"^(Fader|Knob|Encoder|Button|Pad|Key|Wheel|Ribbon|XY|Parameter|Control) \d+"
    r"( \(\d+\))?$")


class Drop(Exception):
    pass


# ---------------------------------------------------------------------------
# parsing helpers
# ---------------------------------------------------------------------------

def read_xml(path):
    """Parse a Mixxx mapping, expanding the custom DOCTYPE entities first.

    A couple of mappings (Behringer CMD MM1) define ``<!ENTITY CC "0xB4">`` and
    then write ``<status>&CC;</status>``; ElementTree's parser rejects those.
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8", errors="replace")
    ents = dict(ENTITY_RE.findall(text))
    text = DOCTYPE_RE.sub("", text, count=1)
    for name, value in sorted(ents.items()):
        text = text.replace("&%s;" % name, value)
    return ET.fromstring(text)


def parse_int(text):
    if text is None:
        raise Drop("missing value")
    t = text.strip()
    if not t:
        raise Drop("empty value")
    try:
        if t.lower().startswith("0x"):
            return int(t, 16)
        return int(t, 10)
    except ValueError:
        raise Drop("unparseable number %r" % t)


def clean_text(text):
    if text is None:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def options_of(elem):
    opts = set()
    node = elem.find("options")
    if node is None:
        return opts
    for child in node:
        if not isinstance(child.tag, str):
            continue
        tag = child.tag.strip().lower()
        # Numark NS4FX puts the <on>/<off> LED values inside <options> rather
        # than beside it; they are values, not flags.
        if tag in ("on", "off"):
            continue
        opts.add(tag)
    return opts


# ---------------------------------------------------------------------------
# MIDI status decoding
# ---------------------------------------------------------------------------

def decode_status(status):
    """Return (type, channel, needs_number).  Raises Drop when unusable."""
    if status < 0x80 or status > 0xFF:
        raise Drop("status 0x%02X is not a MIDI status byte" % status)
    if status >= 0xF0:
        if status == 0xF0:
            raise Drop("sysex (0xF0) has no place in a device map")
        raise Drop("system message 0x%02X is not a control" % status)
    high = status & 0xF0
    channel = (status & 0x0F) + 1
    if high == 0x80:
        return "note", channel, True   # note off
    if high == 0x90:
        return "note", channel, True   # note on
    if high == 0xA0:
        return "poly_aftertouch", channel, True
    if high == 0xB0:
        return "cc", channel, True
    if high == 0xC0:
        return "program", channel, False
    if high == 0xD0:
        return "aftertouch", channel, False
    if high == 0xE0:
        return "pitchbend", channel, False
    raise Drop("status 0x%02X unrecognised" % status)


# The one natural range of each message type.  A Mixxx mapping never narrows
# any of them -- the XML has no field for it -- so these bounds are exactly the
# ones the format says to omit, and nothing here ever writes min/max.
NATURAL_RANGE = {
    "cc": (0, 127),
    "cc14": (0, 16383),
    "note": (0, 127),
    "poly_aftertouch": (0, 127),
    "aftertouch": (0, 127),
    "program": (0, 127),
    "pitchbend": (-8192, 8191),
}


# ---------------------------------------------------------------------------
# reading the mapping's JavaScript
#
# The JS is not converted; only two things in it are statements about the
# hardware rather than about Mixxx, and both are read from the text rather than
# assumed.  Everything found here is reported in source.notes.
# ---------------------------------------------------------------------------

SYSEX_CALL_RE = re.compile(r"sendSysexMsg\s*\(\s*\[([^\]]*)\]")
NUMBER_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|\d+)$")
SIGNED_BIT_RE = re.compile(r"\bvalue\s*&\s*(?:0[xX]40|64)\b")
SIGN_EXTEND_RE = re.compile(r"-=?\s*(?:0[xX]80|128)\b")
# A query, a poll or a keep-alive is not a configuration message.
QUERY_WORD_RE = re.compile(r"\b(quer(y|ies)|poll|keep.?alive|ping|heartbeat)\b", re.I)
CONFIG_WORD_RE = re.compile(r"\b(unlock|enable|switch|mode|configur\w*|put\s+the)\b", re.I)


def balanced_block(text, open_at):
    """The ``{...}`` starting at ``open_at``, braces balanced.  None if unclosed."""
    depth = 0
    for j in range(open_at, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[open_at:j + 1]
    return None


def _block_after(text, m):
    brace = text.find("{", m.end())
    return balanced_block(text, brace) if brace >= 0 else None


def find_handler(text, dotted):
    """The body of the JS function a ``<key>`` names, or None.

    Two shapes cover the corpus.  ``HercDJCompact.jog_wheel`` is written as a
    plain assignment and is found by its own name.  A components.js control is
    written ``this.valueEncoder = new components.Encoder({ input: function...`,
    where the key ``...valueEncoder.input`` names a member of an object literal
    that never appears as one identifier; that is found by the segment before
    ``.input``.
    """
    esc = re.escape(dotted)
    for m in re.finditer(r"(?:^|[^\w.$])" + esc + r"\s*[:=]\s*function\s*\([^)]*\)\s*",
                         text):
        body = _block_after(text, m)
        if body:
            return body
    parts = dotted.split(".")
    if len(parts) >= 2 and parts[-1] == "input":
        # `this.valueEncoder = new components.Encoder({ input: function ... })`:
        # the owner is a member, so a dot may precede it.
        owner = re.escape(parts[-2])
        for m in re.finditer(r"(?<![\w$])" + owner + r"\s*[:=]\s*", text):
            block = _block_after(text, m)
            if not block:
                continue
            inner = re.search(r"(?:^|[^\w.$])input\s*:\s*function\s*\([^)]*\)\s*", block)
            if inner:
                body = _block_after(block, inner)
                if body:
                    return body
    return None


def signed_bit_encoding(body):
    """(encoding, evidence) for a handler that decodes ``value & 0x40``, else None.

    Masking bit 6 and then subtracting 0x80 is a sign extension, which makes the
    byte two's complement rather than signed bit.  Otherwise bit 6 *is* the sign,
    and which convention it is follows from what the set bit means: the format's
    signed_bit decrements on a set bit, signed_bit_2 increments.
    """
    if not SIGNED_BIT_RE.search(body):
        return None
    if SIGN_EXTEND_RE.search(body):
        return ("twos_complement",
                "the handler masks bit 6 and then subtracts 0x80, which is a "
                "sign extension rather than a sign bit")
    m = re.search(r"if\s*\(\s*value\s*&\s*(?:0[xX]40|64)\s*\)\s*", body)
    if not m:
        return None
    taken = _block_after(body, m)
    if not taken:
        return None
    rest = body[body.index(taken) + len(taken):]
    else_m = re.match(r"\s*else\s*", rest)
    other = _block_after(rest, else_m) if else_m else None
    if other is None:
        return None
    up = re.compile(r"\+\+|\+\s*1\b|\(\s*1\s*\)")
    down = re.compile(r"--|-\s*1\b|\(\s*-\s*1\s*\)")
    taken_up = bool(up.search(taken)) and not down.search(taken)
    other_down = bool(down.search(other)) and not up.search(other)
    if taken_up and other_down:
        return ("signed_bit_2",
                "the handler treats bit 6 set as an increment, which is "
                "signed bit with the sign inverted")
    taken_down = bool(down.search(taken)) and not up.search(taken)
    other_up = bool(up.search(other)) and not down.search(other)
    if taken_down and other_up:
        return ("signed_bit",
                "the handler treats bit 6 set as a decrement")
    return None


def comment_before(text, pos, max_code_lines=2):
    """The ``//`` comment run above ``pos``, as one string.

    A couple of scripts wrap the call in ``engine.beginTimer(..., function() {``
    and put the explanation above the wrapper, so a small number of code lines
    may be stepped over; further than that and the comment is about something
    else.
    """
    head = text[:pos].rsplit("\n", 1)[0]
    lines, skipped = [], 0
    for line in reversed(head.splitlines()):
        s = line.strip()
        if s.startswith("//"):
            lines.append(s[2:].strip())
            continue
        if lines or not s:
            break
        skipped += 1
        if skipped > max_code_lines:
            break
    return " ".join(reversed(lines))


def init_sysex(text, prefix):
    """Literal SysEx messages sent from the mapping's ``init``.

    Returns ``[(bytes, comment, is_config)]`` in source order.  A Universal
    SysEx (0x7E non-real-time, 0x7F real-time) is an inquiry or a transport
    message, never a device configuration, and is excluded outright.
    """
    body = None
    for name in ([prefix + ".init"] if prefix else []) + ["init"]:
        body = find_handler(text, name)
        if body:
            break
    if not body:
        return []
    found = []
    for m in SYSEX_CALL_RE.finditer(body):
        items = [x.strip() for x in m.group(1).split(",") if x.strip()]
        if not items or not all(NUMBER_RE.match(x) for x in items):
            continue
        data = [int(x, 0) for x in items]
        if len(data) < 3 or data[0] != 0xF0 or data[-1] != 0xF7:
            continue
        if data[1] in (0x7E, 0x7F):
            continue
        note = comment_before(body, m.start())
        # Rule 2: a message is a configuration message only where the script
        # says it is.  Silence is not evidence, and neither is a comment that
        # calls the message a query.
        is_config = (bool(CONFIG_WORD_RE.search(note))
                     and not QUERY_WORD_RE.search(note))
        found.append((" ".join("%02x" % b for b in data), note, is_config))
    return found


# ---------------------------------------------------------------------------
# provenance
# ---------------------------------------------------------------------------

def file_facts(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return collections.OrderedDict([
        ("name", os.path.basename(path)),
        ("sha256", hashlib.sha256(raw).hexdigest()),
        ("bytes", len(raw)),
    ])


def extract_notices(text):
    """Copyright and permission lines from the file's XML comments, verbatim.

    Only the indentation the comment was wrapped in is removed; the words are
    never touched.  A comment qualifies as a notice if any of its lines mentions
    copyright or a licence, and then the whole comment is kept so a GPL header
    survives as the paragraph it is.
    """
    notices = []
    for body in COMMENT_RE.findall(text):
        if not NOTICE_RE.search(body):
            continue
        for line in body.splitlines():
            line = line.strip()
            if line:
                notices.append(line)
    return notices


def git_run(repo, args):
    try:
        out = subprocess.run(["git", "-C", repo] + args, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.decode("utf-8", errors="replace")


def git_history(repo, relpath):
    """Every author of a file, with commit counts and first/last dates.

    ``--follow`` so a rename does not truncate the history.  Rule 4: everyone
    who touched the file gets an entry, not just the last one.
    """
    out = git_run(repo, ["log", "--follow", "--format=%aN\x02%aE\x02%ad",
                         "--date=short", "--", relpath])
    if not out:
        return [], None
    people = collections.OrderedDict()
    dates = []
    for line in out.splitlines():
        parts = line.split("\x02")
        if len(parts) != 3:
            continue
        name, email, date = (p.strip() for p in parts)
        if not name:
            continue
        dates.append(date)
        key = (name, email)
        rec = people.setdefault(key, {"commits": 0, "dates": []})
        rec["commits"] += 1
        rec["dates"].append(date)
    authors = []
    for (name, email), rec in people.items():
        entry = collections.OrderedDict([("name", name)])
        if email:
            entry["email"] = email
        entry["commits"] = rec["commits"]
        entry["first"] = min(rec["dates"])
        entry["last"] = max(rec["dates"])
        entry["from"] = "git"
        authors.append(entry)
    # deterministic: oldest contribution first, then name
    authors.sort(key=lambda a: (a["first"], a["name"], a.get("email", "")))
    span = None
    if dates:
        span = collections.OrderedDict([("created", min(dates)),
                                        ("modified", max(dates))])
    return authors, span


def build_source(path, root, opts, notes):
    src = collections.OrderedDict()
    src["format"] = SOURCE_FORMAT

    relpath = None
    if opts.repo:
        relpath = os.path.relpath(os.path.abspath(path), os.path.abspath(opts.repo))
    if opts.repo and opts.commit:
        up = collections.OrderedDict()
        up["project"] = opts.upstream_project
        up["url"] = opts.upstream_url
        up["commit"] = opts.commit
        up["path"] = relpath.replace(os.sep, "/")
        if opts.ref:
            up["ref"] = opts.ref
        src["upstream"] = up

    src["file"] = file_facts(path)

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    lic = collections.OrderedDict()
    lic["spdx"] = opts.license_spdx
    lic["from"] = opts.license_from
    # Where the licence was established, so the claim is checkable.  A file
    # header carries its own evidence in `notices`, so it gets no path.
    if opts.license_from == "upstream project" and opts.license_path:
        lic["path"] = opts.license_path
    notices = extract_notices(text)
    if notices:
        lic["notices"] = notices
    src["license"] = lic

    authors = []
    declared = clean_text(root.findtext("info/author"))
    if declared:
        # Often several people in one free-text field ("Be, Michael Stahl
        # (DG3NEC)").  Kept whole: splitting on commas mangles names.
        authors.append(collections.OrderedDict([
            ("name", declared), ("from", "declared"), ("verbatim", declared)]))
    dates = None
    if opts.repo and relpath:
        git_authors, dates = git_history(opts.repo, relpath)
        authors.extend(git_authors)
    if authors:
        src["authors"] = authors
    if dates:
        src["dates"] = dates

    links = collections.OrderedDict()
    for tag in LINK_TAGS:
        val = clean_text(root.findtext("info/" + tag))
        if val:
            links[tag] = val
    if links:
        src["links"] = links

    src["converter"] = CONVERTER
    # One remark per entry: joining unrelated sentences into one string is not
    # what the source said.
    if notes:
        src["notes"] = list(notes)
    return src


# ---------------------------------------------------------------------------
# device identity
# ---------------------------------------------------------------------------

def split_manufacturer(name):
    for man in sorted(MANUFACTURERS, key=len, reverse=True):
        if name.lower().startswith(man.lower()):
            model = name[len(man):].strip(" -/")
            return man, (model or name)
    parts = name.split()
    if len(parts) >= 2:
        return parts[0], " ".join(parts[1:])
    return "Unknown", name or "Unknown"


PRESET_RE = re.compile(r"\b(CH\s?[0-9]+)\s*$", re.I)


def split_preset(model):
    """Pull a device-side channel/mode selection out of the model name.

    ``Pioneer CDJ-350 CH1`` is one CDJ set to MIDI channel 1: that is a device
    configuration, so per rule 2 it belongs in ``preset``.  Mapping variants
    such as ``Advanced`` or ``(Linux)`` are *not* device presets and are left
    in the model.
    """
    m = PRESET_RE.search(model)
    if not m:
        return model, None
    return model[: m.start()].strip(" -"), "Channel %s" % re.sub(r"\D", "", m.group(1))


# ---------------------------------------------------------------------------
# binding extraction
# ---------------------------------------------------------------------------

class Binding(object):
    __slots__ = ("order", "mtype", "channel", "number", "opts", "desc", "group",
                 "key", "status", "direction", "on", "off")

    def __init__(self, **kw):
        for slot in self.__slots__:
            setattr(self, slot, kw.get(slot))

    @property
    def addr(self):
        return (self.mtype, self.channel, self.number)


def extract(root, drops, path, bad_bytes):
    """Return (controls, outputs) as Binding lists, in document order.

    ``bad_bytes`` collects ``<on>``/``<off>`` values that no MIDI data byte can
    carry, so the caller can say in ``source.notes`` what the source claimed.
    """
    controls, outputs = [], []
    order = 0
    for section, sink, direction in (("controls/control", controls, "in"),
                                     ("outputs/output", outputs, "out")):
        for elem in root.iterfind(".//" + section):
            order += 1
            group = clean_text(elem.findtext("group"))
            key = clean_text(elem.findtext("key"))
            desc = clean_text(elem.findtext("description"))
            label = desc or ("%s %s" % (group, key)).strip() or "<unnamed>"
            try:
                status = parse_int(elem.findtext("status"))
                mtype, channel, needs_number = decode_status(status)
                number = None
                if needs_number:
                    number = parse_int(elem.findtext("midino"))
                    if not 0 <= number <= 127:
                        raise Drop("midino %d out of range 0..127" % number)
                else:
                    raw = elem.findtext("midino")
                    if raw is not None and raw.strip():
                        try:
                            extra = parse_int(raw)
                        except Drop:
                            extra = None
                        if extra:
                            # pitchbend/aftertouch carry no number in the format
                            pass
            except Drop as exc:
                drops.append((path, direction, label, str(exc)))
                continue
            opts = options_of(elem)
            b = Binding(order=order, mtype=mtype, channel=channel, number=number,
                        opts=opts, desc=desc, group=group, key=key, status=status,
                        direction=direction)
            if direction == "out":
                # Only what the source actually writes.  Mixxx's own defaults
                # for a missing <on>/<off> are host behaviour; inventing them
                # here would put bytes in `sends` that the mapping never named.
                for field in ("on", "off"):
                    raw = elem.findtext(field)
                    if raw is None:
                        raw = elem.findtext("options/" + field)
                    val = None
                    if raw and raw.strip():
                        try:
                            val = parse_int(raw)
                        except Drop:
                            val = None
                        if val is not None and not 0 <= val <= 127:
                            # The top bit marks a status byte, so this value
                            # cannot appear as data on the wire.  It is the
                            # source's error; dropping it keeps the document
                            # from asserting an impossible byte, and rewriting
                            # it would invent one the source never stated.
                            bad_bytes.append((key, field, raw.strip(), val))
                            val = None
                    setattr(b, field, val)
            sink.append(b)
    return controls, outputs


# ---------------------------------------------------------------------------
# merging
# ---------------------------------------------------------------------------

def pair_fourteen_bit(bindings, drops, path):
    """Fuse fourteen-bit-msb / fourteen-bit-lsb partners into one cc14."""
    msbs = [b for b in bindings if "fourteen-bit-msb" in b.opts]
    lsbs = [b for b in bindings if "fourteen-bit-lsb" in b.opts]
    used = set()
    fused = []
    for msb in msbs:
        partner = None
        for lsb in lsbs:
            if id(lsb) in used:
                continue
            if (lsb.group, lsb.key, lsb.channel) == (msb.group, msb.key, msb.channel):
                partner = lsb
                break
        if partner is None:
            continue
        used.add(id(partner))
        used.add(id(msb))
        fused.append((msb, partner))
    unpaired = [b for b in msbs + lsbs if id(b) not in used]
    for b in unpaired:
        drops.append((path, "note", b.desc or b.key,
                      "14-bit half with no partner; kept as plain cc"))
    return fused, used


def merge(bindings, outputs, drops, path):
    """Collapse a Mixxx binding list into physical controls.

    Several Mixxx bindings can describe the *same* physical control: a note-on
    and its note-off, shift layers that reuse an address for a second Mixxx
    control, the two halves of a 14-bit pair.  The hardware has one control, so
    the map gets one entry.
    """
    fused, consumed = pair_fourteen_bit(bindings, drops, path)

    merged = collections.OrderedDict()

    def slot(addr, b, mtype=None, number=None, lsb=None):
        key = (mtype or b.mtype, b.channel, number if number is not None else b.number, lsb)
        if key not in merged:
            merged[key] = {
                "order": b.order,
                "mtype": mtype or b.mtype,
                "channel": b.channel,
                "number": number if number is not None else b.number,
                "lsb": lsb,
                "opts": set(),
                "descs": [],
                "keys": [],
                "groups": [],
                "has_note_on": False,
                "has_note_off": False,
                "direction": set(),
                "on": None,
                "off": None,
            }
        return merged[key]

    for msb, lsb in fused:
        s = slot(None, msb, mtype="cc14", number=msb.number, lsb=lsb.number)
        s["opts"] |= (msb.opts | lsb.opts)
        for b in (msb, lsb):
            if b.desc:
                s["descs"].append(b.desc)
            s["keys"].append(b.key)
            s["groups"].append(b.group)
        s["direction"].add("in")

    for b in bindings:
        if id(b) in consumed:
            continue
        s = slot(b.addr, b)
        s["opts"] |= b.opts
        if b.desc:
            s["descs"].append(b.desc)
        s["keys"].append(b.key)
        s["groups"].append(b.group)
        s["direction"].add("in")
        if b.mtype == "note":
            if (b.status & 0xF0) == 0x90:
                s["has_note_on"] = True
            else:
                s["has_note_off"] = True

    for b in outputs:
        s = slot(b.addr, b)
        s["opts"] |= b.opts
        if b.desc:
            s["descs"].append(b.desc)
        s["keys"].append(b.key)
        s["groups"].append(b.group)
        s["direction"].add("out")
        if s["on"] is None:
            s["on"] = b.on
        if s["off"] is None:
            s["off"] = b.off

    return list(merged.values())


# ---------------------------------------------------------------------------
# control construction
# ---------------------------------------------------------------------------

def relative_encoding(slot):
    """(encoding, inverted, evidence) for a relative control, or None.

    The XML option is authoritative where there is one; failing that, a
    script-binding whose JS handler decodes the byte with the signed-bit idiom
    says so itself.
    """
    for opt in sorted(slot["opts"] & set(RELATIVE_OPTS)):
        return (RELATIVE_OPTS[opt], opt in INVERTED_OPTS,
                "Mixxx's <%s> option" % opt)
    js = slot.get("js_encoding")
    if js:
        return (js[0], False, js[1])
    return None


def infer_kind(slot):
    text = " ".join(slot["descs"]).lower()
    if relative_encoding(slot):
        # An endless encoder, whatever the label says; a jog wheel is still a
        # wheel though, and Mixxx labels those clearly.
        for pat, kind in KIND_HINTS[:2]:
            if re.search(pat, text):
                return "wheel"
        return "encoder"
    for pat, kind in KIND_HINTS:
        if re.search(pat, text):
            return kind
    if slot["mtype"] == "note":
        return "button"
    if slot["mtype"] == "cc" and (slot["opts"] & {"switch", "button"}):
        return "button"
    if slot["mtype"] == "cc14":
        return "fader"
    # A plain CC could be a knob, a fader or a button.  Rule 4: fall back.
    return "other"


def build_group(slot):
    """Only deck-like Mixxx groups become a tree level.

    ``[Channel1]`` is the left deck, which on a DJ controller is a physical
    half of the surface.  ``[EffectRack1_EffectUnit2]`` is not a place on the
    hardware, so it gets no group.

    A level whose own name held a colon would have to be written as an array,
    since the string form nests on ``:``.  None of the names below can, but the
    split is done rather than assumed.
    """
    name = None
    for g in slot["groups"]:
        if not g:
            continue
        m = GROUP_RE_DECK.match(g)
        if m:
            name = "Deck %s" % m.group(1)
            break
        m = GROUP_RE_SAMPLER.match(g)
        if m:
            name = "Sampler %s" % m.group(1)
            break
        m = GROUP_RE_PREVIEW.match(g)
        if m:
            name = "Preview Deck %s" % m.group(1)
            break
    return name


def group_field(name):
    """``group`` as the format wants it: an array when a level's name has a colon."""
    if name and ":" in name:
        return [name]
    return name


# --------------------------------------------------------------------------
# names that restate their group
#
# A name and its group are both levels of one address, so a name that opens
# with its own group says the same thing twice: "AMP Lfo2amt" in group "Amp"
# is /Amp/AMP Lfo2amt.  FORMAT.md rule 3 asks for the address to be written as
# one, and the group is already saying that part of it.
# --------------------------------------------------------------------------

ECHO_SEPARATORS = " \t-_:;,./|"
ECHO_DECK_RE = re.compile(r"^(Deck|Sampler|Preview Deck) (\d+)$")


def echo_levels(group):
    """A group as its levels, whichever of the two forms it was written in."""
    if group is None:
        return ()
    if isinstance(group, list):
        return tuple(group)
    return tuple(part.strip() for part in group.split(":"))


def echo_prefixes(level):
    """The ways a name can open by restating this group level.

    The group levels are this converter's own words for what Mixxx called
    ``[ChannelN]`` and ``[SamplerN]``, and a mapping's labels rarely use them:
    a DJ map says ``Ch1``, ``Channel 1`` or ``Deck1`` for the deck that is
    ``Deck 1`` here.  Those say the same thing about the same half of the
    surface, so they restate the group just as literally.  The number has to
    be the group's own -- ``Sampler 1`` in group ``Deck 1`` names a different
    thing, not the same one twice.
    """
    m = ECHO_DECK_RE.match(level)
    if not m:
        return (level,)
    what, n = m.group(1), m.group(2)
    out = [level, what.replace(" ", "") + n]
    if what == "Deck":
        out += ["Channel " + n, "Channel" + n, "Chan " + n, "Chan" + n,
                "Ch " + n, "Ch" + n]
    return tuple(out)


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
        levels = echo_levels(control.get("group"))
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


def build_name(slot):
    for d in slot["descs"]:
        if not d or len(d) > 60:
            continue
        if APP_NAME_RE.search(d):
            continue
        return d
    return None


def build_value(slot, kind):
    value = collections.OrderedDict()
    rel = relative_encoding(slot)
    if rel:
        value["mode"] = "relative"
        value["encoding"] = rel[0]
    else:
        value["mode"] = "absolute"
    # No min/max: a delta's range is fixed by its encoding, and a Mixxx mapping
    # never narrows the natural range of an absolute message either.
    both = (slot["on"] is not None and slot["off"] is not None
            and slot["on"] != slot["off"])
    if both:
        # The two bytes the mapping pins for this address, and nothing else:
        # the complete set it is known to carry.  With only one of the pair
        # stated -- or one of them discarded as unwireable -- the set is not
        # complete, so none is claimed.
        value["sends"] = sorted({slot["off"], slot["on"]})
    if slot["mtype"] == "pitchbend":
        value["orientation"] = "bipolar"
    if slot["on"] != slot["off"]:
        # A label for each byte the source does state, named the way the source
        # names it.  A value the source gave but that cannot exist on the wire
        # has already been discarded and names nothing.
        labels = []
        for val, name in ((slot["off"], "Off"), (slot["on"], "On")):
            if val is not None:
                labels.append(collections.OrderedDict(
                    [("from", val), ("to", val), ("name", name)]))
        if labels:
            value["labels"] = labels
    if kind in ("button", "pad"):
        if "switch" in slot["opts"]:
            value["momentary"] = False
        elif "button" in slot["opts"]:
            value["momentary"] = True
        elif slot["mtype"] == "note":
            # note-on plus note-off, or note-on with a zero-velocity release:
            # either way the hardware reports the release.
            value["momentary"] = True
    return value


def build_description(slot):
    bits = []
    seen = set()
    for d in slot["descs"]:
        if d and d not in seen:
            seen.add(d)
            bits.append(d)
    text = "; ".join(bits)
    rel = relative_encoding(slot)
    if rel and rel[1]:
        # The format names no sign-inverted binary_offset, so the inversion is
        # said out loud rather than folded into the encoding.
        note = ("The encoder counts the delta in the opposite direction: the "
                "same %s bytes mean the reverse of what they usually do."
                % rel[0])
        text = (text + " -- " + note) if text else note
    if "script-binding" in slot["opts"]:
        keys = [k for k in slot["keys"] if k]
        js = keys[0] if keys else "a script handler"
        note = ("Behaviour is defined by the mapping's JavaScript (%s); "
                "the message above is what the hardware sends." % js)
        text = (text + " -- " + note) if text else note
    return re.sub(r"\s+", " ", text).strip() or None


def make_control(slot, counters, used_names):
    kind = infer_kind(slot)
    group = build_group(slot)
    name = build_name(slot)
    if not name:
        counters[(group, kind)] += 1
        label = {"other": "Control", "xy": "XY"}.get(kind, kind.capitalize())
        name = "%s %d" % (label, counters[(group, kind)])
    base, n = name, 1
    while (group, name) in used_names:
        n += 1
        name = "%s (%d)" % (base, n)
    used_names.add((group, name))

    direction = slot["direction"]
    if direction == {"in", "out"}:
        d = "both"
    elif direction == {"out"}:
        d = "out"
    else:
        d = "in"

    message = collections.OrderedDict()
    message["type"] = slot["mtype"]
    message["channel"] = slot["channel"]
    if slot["number"] is not None:
        message["number"] = slot["number"]
    if slot["lsb"] is not None:
        message["lsb"] = slot["lsb"]

    ctl = collections.OrderedDict()
    ctl["name"] = name
    ctl["kind"] = kind
    if group:
        ctl["group"] = group_field(group)
    ctl["direction"] = d
    ctl["message"] = message
    # Mixxx feedback always reuses the control's own status and midino, so a
    # separate `feedback` object would duplicate `message`; the spec says omit.
    ctl["value"] = build_value(slot, kind)
    desc = build_description(slot)
    if desc:
        ctl["description"] = desc
    return ctl


# ---------------------------------------------------------------------------
# document
# ---------------------------------------------------------------------------

# A <description> sentence that states a *device* reconfiguration the map
# depends on.  `requires` is prose in the source's own words, so the sentence is
# carried whole rather than mined for a name: "Assumes "Post EQ" mode." names a
# mode, but deciding that "Post EQ" is the selectable part of it is a guess.
REQUIRES_RE = re.compile(
    r"^(?=.*\b(you must|you need to|must be|needs? to be|has to be|assumes?|"
    r"make sure|be sure to|set the|switch the|load the)\b)", re.I)
# The same words about Mixxx, a script version or an operating system are not a
# statement about the hardware at all.
REQUIRES_EXCLUDE_RE = re.compile(
    r"\b(script|mixxx|wiki|forum|version|driver|alsa|hss1394|os ?x|windows|"
    r"linux|github|download)\b", re.I)


def find_requires(description):
    """The sentences of ``<description>`` that state a device reconfiguration."""
    if not description:
        return None
    keep = []
    for s in re.split(r"(?<=[.!?])\s+", description):
        s = s.strip()
        if not s or len(s) > 200:
            continue
        if REQUIRES_RE.match(s) and not REQUIRES_EXCLUDE_RE.search(s):
            keep.append(s)
    return " ".join(keep) or None


def read_scripts(path, root):
    """The mapping's own JavaScript: file names, source text, function prefix."""
    names, prefix, text = [], None, ""
    for elem in root.iterfind(".//scriptfiles/file"):
        fn = clean_text(elem.get("filename"))
        if not fn or fn in names:
            continue
        names.append(fn)
        pfx = clean_text(elem.get("functionprefix"))
        if pfx and prefix is None:
            prefix = pfx
        full = os.path.join(os.path.dirname(path), fn)
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                text += fh.read() + "\n"
        except OSError:
            pass
    return names, prefix, text


def convert(path, drops, stats, opts):
    root = read_xml(path)
    info_name = clean_text(root.findtext("info/name")) or \
        os.path.basename(path).replace(".midi.xml", "")
    manufacturer, model = split_manufacturer(info_name)
    model, preset_name = split_preset(model)

    my_drops = []
    bad_bytes = []
    controls_raw, outputs_raw = extract(root, my_drops, path, bad_bytes)
    drops.extend(my_drops)
    stats["bad_bytes"] += len(bad_bytes)
    if bad_bytes:
        stats["bad_byte_files"].add(os.path.basename(path))
    stats["bindings"] += len(controls_raw) + len(outputs_raw)
    stats["js"] += sum(1 for b in controls_raw + outputs_raw
                       if "script-binding" in b.opts)
    for b in controls_raw + outputs_raw:
        stats["unknown_opts"].update(b.opts - KNOWN_OPTS)

    # merge() reports 14-bit halves whose partner is missing.  Those are kept,
    # as plain cc, so they are a warning about the pairing rather than a drop.
    merge_warnings = []
    slots = merge(controls_raw, outputs_raw, merge_warnings, path)
    drops.extend(merge_warnings)

    scripts, prefix, js_text = read_scripts(path, root)

    # Encoders whose convention only the mapping's JavaScript states.
    js_evidence = collections.OrderedDict()
    if js_text:
        for slot in slots:
            if "script-binding" not in slot["opts"]:
                continue
            for key in slot["keys"]:
                if not key:
                    continue
                body = find_handler(js_text, key)
                found = signed_bit_encoding(body) if body else None
                if found:
                    slot["js_encoding"] = found
                    js_evidence.setdefault(
                        (found[0], found[1]), []).append(key)
                    break

    counters = collections.Counter()
    used_names = set()
    controls = [make_control(s, counters, used_names) for s in slots]
    if not controls:
        raise Drop("no usable controls")
    # After make_control, so that what is compared for a clash is what the
    # document will actually carry.
    echoes, echo_kept = strip_group_echo(controls)
    stats["group_echoes"] += echoes
    stats["echo_collisions"] += echo_kept
    stats["js_controls"] += sum(1 for s in slots if "script-binding" in s["opts"])
    stats["named"] += sum(1 for c in controls if not GENERATED_NAME_RE.match(c["name"]))
    stats["sends"] += sum(1 for c in controls if "sends" in c["value"])
    for c in controls:
        if c["value"].get("encoding"):
            stats["encodings"][c["value"]["encoding"]] += 1

    match = []
    for elem in root.iterfind(".//controller"):
        cid = clean_text(elem.get("id"))
        if cid and cid not in match:
            match.append(cid)
    if info_name and info_name not in match:
        match.append(info_name)

    # ---- source.notes: one remark per entry, in a fixed order --------------
    notes = []
    notes.append("Mixxx states no direction; a controller mapping describes "
                 "what the hardware sends, so `in` is derived from that, and "
                 "`out` from the mapping's own <outputs> section.")
    if any(isinstance(c.get("group"), (str, list)) for c in controls):
        notes.append("`group` is derived from the mapping's Mixxx group names: "
                     "[ChannelN] is one deck, which on a DJ controller is a "
                     "physical half of the surface. On two-deck hardware "
                     "[Channel3] and [Channel4] may instead be a shift layer "
                     "of the same two decks, in which case those groups are "
                     "wrong; every other Mixxx group is left ungrouped.")
    opt_encoders = sorted({
        "<%s>" % o for s in slots for o in (s["opts"] & set(RELATIVE_OPTS))})
    if opt_encoders:
        notes.append("`value.encoding` for %s is read from Mixxx's own "
                     "MidiController::computeValue, not inferred."
                     % ", ".join(opt_encoders))
    for (enc, why), keys in js_evidence.items():
        notes.append("`value.encoding` %s is inferred for %s: the XML gives "
                     "those bindings no encoder option, and %s."
                     % (enc, ", ".join(sorted(set(keys))), why))
    # Grouped so four identical declarations are one remark, not four.
    seen_bad = collections.OrderedDict()
    for key, field, raw, _val in bad_bytes:
        seen_bad.setdefault((field, raw, key), None)
    for field, raw, key in seen_bad:
        notes.append("%s declares <%s>%s</%s> for %s, which is not a valid MIDI "
                     "data byte; the value is dropped from `value.sends` and "
                     "from the labels rather than rewritten to one the source "
                     "never stated."
                     % (os.path.basename(path), field, raw, field,
                        key or "an output"))
    if any("sends" in c["value"] for c in controls):
        notes.append("`value.sends` holds the <on> and <off> bytes the "
                     "mapping's <output> pins for that address; where it states "
                     "only one of the two the set is not complete and none is "
                     "written.")
    if scripts:
        notes.append("Part of this mapping's behaviour is implemented in the "
                     "accompanying Mixxx JavaScript (%s), which is not "
                     "converted; only the MIDI messages are."
                     % ", ".join(scripts))

    preset_sysex = None
    if js_text:
        msgs = init_sysex(js_text, prefix)
        config = [m for m in msgs if m[2]]
        for data, comment, is_config in msgs:
            notes.append("The mapping's JavaScript sends SysEx %s at startup%s. "
                         "SysEx is not a control and is not converted."
                         % (data, ("; the script calls it \"%s\"" % comment)
                            if comment else ", saying nothing about what it does"))
        if len(config) == 1:
            preset_sysex = config[0][0]
        elif len(config) > 1:
            notes.append("%d of those establish the configuration this map "
                         "assumes; `preset.sysex` holds one message, so none is "
                         "written rather than half the sequence." % len(config))

    for _p, section, label, why in my_drops:
        notes.append("Dropped a <%s> binding (%s): %s."
                     % ("control" if section == "in" else "output", label, why))
    for _p, _s, label, why in merge_warnings:
        notes.append("Kept as a plain cc rather than half of a cc14 (%s): %s."
                     % (label, why))

    doc = collections.OrderedDict()
    doc["format"] = FORMAT
    doc["manufacturer"] = manufacturer
    doc["model"] = model
    if preset_name and preset_sysex:
        doc["preset"] = collections.OrderedDict(
            [("name", preset_name), ("sysex", preset_sysex)])
    elif preset_sysex:
        doc["preset"] = collections.OrderedDict([("sysex", preset_sysex)])
    elif preset_name:
        doc["preset"] = preset_name
    desc = clean_text(root.findtext("info/description"))
    requires = find_requires(desc)
    if requires:
        doc["requires"] = requires
    if desc:
        doc["description"] = desc
    if match:
        doc["match"] = match
    doc["source"] = build_source(path, root, opts, notes)
    doc["controls"] = controls
    return doc


def slugify(text):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return s or "device"


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="mixxx2midimap.py",
        description="Convert Mixxx MIDI controller mappings (*.midi.xml) into "
                    "score MIDI device maps (*.midimap.json).",
        epilog="Mixxx mappings are GPL-2.0-or-later; that licence is recorded "
               "in each output's source.license.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", metavar="PATH",
                    help="*.midi.xml files, or directories to scan for them")
    ap.add_argument("-o", "--out-dir", default=".", metavar="DIR",
                    help="where to write the .midimap.json files (default: .)")
    ap.add_argument("--report", metavar="FILE",
                    help="write the drop list and statistics here as JSON")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="do not print per-file progress")
    prov = ap.add_argument_group("provenance")
    prov.add_argument("--repo", metavar="DIR",
                      help="git checkout the inputs live in; enables source."
                           "upstream, source.authors (from git) and source.dates")
    prov.add_argument("--upstream-project", default=DEFAULT_UPSTREAM_PROJECT)
    prov.add_argument("--upstream-url", default=DEFAULT_UPSTREAM_URL)
    prov.add_argument("--upstream-ref", dest="ref", default=None, metavar="REF",
                      help="branch the checkout came from (default: detected)")
    prov.add_argument("--license-spdx", default=DEFAULT_LICENSE_SPDX,
                      metavar="ID", help="SPDX id of the source data")
    prov.add_argument("--license-from", default=DEFAULT_LICENSE_FROM,
                      choices=("upstream project", "file header", "declared"),
                      help="how the licence was established")
    prov.add_argument("--license-path", default=DEFAULT_LICENSE_PATH,
                      metavar="PATH",
                      help="repository-relative path of the licence file, for "
                           "--license-from 'upstream project' (default: %s)"
                           % DEFAULT_LICENSE_PATH)
    args = ap.parse_args(argv)

    args.commit = None
    if args.repo:
        head = git_run(args.repo, ["rev-parse", "HEAD"])
        args.commit = head.strip() if head else None
        if not args.commit:
            print("warning: %s is not a git checkout; upstream/authors/dates "
                  "will be omitted" % args.repo, file=sys.stderr)
        if args.ref is None:
            ref = git_run(args.repo, ["rev-parse", "--abbrev-ref", "origin/HEAD"])
            if ref and "/" in ref:
                args.ref = ref.strip().split("/", 1)[1]

    paths = []
    for item in args.inputs:
        if os.path.isdir(item):
            for name in os.listdir(item):
                if name.endswith(".midi.xml"):
                    paths.append(os.path.join(item, name))
        else:
            paths.append(item)
    paths.sort()

    os.makedirs(args.out_dir, exist_ok=True)

    drops = []
    stats = collections.Counter()
    stats["unknown_opts"] = set()
    stats["declared_authors"] = set()
    stats["git_authors"] = set()
    stats["no_author"] = []
    stats["no_license"] = []
    stats["encodings"] = collections.Counter()
    stats["bad_byte_files"] = set()
    stats["requires"] = []
    stats["preset_sysex"] = []
    written = 0
    failed = []
    kinds = collections.Counter()
    directions = collections.Counter()
    modes = collections.Counter()

    for path in paths:
        try:
            doc = convert(path, drops, stats, args)
        except Drop as exc:
            failed.append((path, str(exc)))
            drops.append((path, "-", "<whole file>", str(exc)))
            continue
        except ET.ParseError as exc:
            failed.append((path, "XML parse error: %s" % exc))
            drops.append((path, "-", "<whole file>", "XML parse error: %s" % exc))
            continue
        for a in doc["source"].get("authors", []):
            if a["from"] == "declared":
                stats["declared_authors"].add(a["verbatim"])
            else:
                stats["git_authors"].add((a["name"], a.get("email", "")))
        if not doc["source"].get("authors"):
            stats["no_author"].append(os.path.basename(path))
        if doc["source"]["license"]["spdx"] == "NOASSERTION":
            stats["no_license"].append(os.path.basename(path))
        if doc.get("requires"):
            stats["requires"].append(os.path.basename(path))
        if isinstance(doc.get("preset"), dict) and doc["preset"].get("sysex"):
            stats["preset_sysex"].append(os.path.basename(path))
        for c in doc["controls"]:
            kinds[c["kind"]] += 1
            directions[c["direction"]] += 1
            modes[c["value"]["mode"]] += 1
        stem = os.path.basename(path)[: -len(".midi.xml")]
        out = os.path.join(args.out_dir, slugify(stem) + ".midimap.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        written += 1
        if not args.quiet:
            print("%-52s -> %-46s %4d controls"
                  % (os.path.basename(path), os.path.basename(out),
                     len(doc["controls"])))

    total = sum(kinds.values())
    print("\n%d files read, %d written, %d failed" % (len(paths), written, len(failed)))
    print("%d source bindings -> %d controls (%d JS-dependent bindings, "
          "%d JS-dependent controls)"
          % (stats["bindings"], total, stats["js"], stats["js_controls"]))
    if total:
        print("%d of %d controls (%.1f%%) carry a name taken from the source; "
              "the rest are generated from kind and position"
              % (stats["named"], total, 100.0 * stats["named"] / total))
    print("%d distinct declared authors, %d distinct git authors"
          % (len(stats["declared_authors"]), len(stats["git_authors"])))
    print("kind:      " + ", ".join("%s=%d" % kv for kv in sorted(kinds.items())))
    print("direction: " + ", ".join("%s=%d" % kv for kv in sorted(directions.items())))
    print("value.mode:" + ", ".join(" %s=%d" % kv for kv in sorted(modes.items())))
    print("encoding:  " + (", ".join("%s=%d" % kv
                                     for kv in sorted(stats["encodings"].items()))
                           or "(none)"))
    print("%d controls carry value.sends" % stats["sends"])
    print("%d names lost the group they restated, %d kept theirs to stay "
          "distinct" % (stats["group_echoes"], stats["echo_collisions"]))
    print("%d <on>/<off> values outside 0..127 discarded%s"
          % (stats["bad_bytes"],
             (", in " + ", ".join(sorted(stats["bad_byte_files"])))
             if stats["bad_byte_files"] else ""))
    print("%d documents state `requires`%s"
          % (len(stats["requires"]),
             (": " + ", ".join(stats["requires"])) if stats["requires"] else ""))
    print("%d documents carry a preset object with an init SysEx%s"
          % (len(stats["preset_sysex"]),
             (": " + ", ".join(stats["preset_sysex"]))
             if stats["preset_sysex"] else ""))
    print("%d dropped bindings" % len(drops))
    if stats["unknown_opts"]:
        print("unrecognised <options>: %s" % ", ".join(sorted(stats["unknown_opts"])))
    for path, direction, label, why in drops:
        print("  DROP %s [%s] %s: %s" % (os.path.basename(path), direction, label, why))

    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump({
                "files_read": len(paths),
                "files_written": written,
                "bindings": stats["bindings"],
                "controls": total,
                "js_dependent_bindings": stats["js"],
                "js_dependent_controls": stats["js_controls"],
                "controls_named_from_source": stats["named"],
                "declared_authors": sorted(stats["declared_authors"]),
                "git_authors": sorted("%s <%s>" % a for a in stats["git_authors"]),
                "files_without_author": sorted(stats["no_author"]),
                "files_without_license": sorted(stats["no_license"]),
                "kind": dict(sorted(kinds.items())),
                "direction": dict(sorted(directions.items())),
                "value_mode": dict(sorted(modes.items())),
                "value_encoding": dict(sorted(stats["encodings"].items())),
                "controls_with_sends": stats["sends"],
                "unwireable_on_off_values": stats["bad_bytes"],
                "files_with_unwireable_values": sorted(stats["bad_byte_files"]),
                "documents_with_requires": sorted(stats["requires"]),
                "documents_with_preset_sysex": sorted(stats["preset_sysex"]),
                "unknown_options": sorted(stats["unknown_opts"]),
                "drops": [{"file": os.path.basename(p), "section": d,
                           "label": l, "reason": w} for p, d, l, w in drops],
            }, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
