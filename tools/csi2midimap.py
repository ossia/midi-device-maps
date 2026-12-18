#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Convert CSI surface templates into score MIDI device maps.

CSI -- the Control Surface Integrator, a REAPER extension -- splits its
configuration in two.  A **surface template** (``.mst``, renamed ``Surface.txt``
in CSI 3 and later) says what the hardware *is*: it names each physical control
and gives the MIDI bytes that control sends and the bytes that drive its
feedback.  A **zone file** (``.zon``) says what each control *does in REAPER*.
Only the template is converted here; the zone layer is the DAW binding layer
that ``spec/FORMAT.md`` rule 3 exists to undo, and it has no place in a device
description.

That split is why this source needs almost no undoing.  CSI's own
documentation puts it plainly: "the .mst file doesn't specify anything about
behavior, just surface capabilities", and "you are not controlling what the
surface does in your MST.  It is more accurate to say you are reflecting what
it does."  ``Widget Fader1 / Fader14Bit e0 7f 7f`` is a fader that sends pitch
bend on channel 1 -- a fact about the hardware, stated as one.

Usage
-----

    csi2midimap.py -o OUTDIR --repo /path/to/checkout INPUT [INPUT ...]

``INPUT`` may be a ``.mst`` file, a ``Surface.txt``, or a directory (every
``*.mst`` and ``[Ss]urface.txt`` under it is converted).  Each input produces
``OUTDIR/<stem>.midimap.json``, where the stem is the file's own name, or its
parent directory's name for a file called ``Surface.txt`` -- CSI 3+ names the
device with the folder and every file inside it ``Surface.txt``.

    csi2midimap.py --stdout one.mst            # print one map, convert nothing
    csi2midimap.py -o out --report r.json .    # machine-readable statistics

Warnings about widgets and processors that were dropped go to stderr;
``--quiet`` silences them, ``--report`` collects them.  Output is byte-for-byte
reproducible.

Licensing
---------

No CSI template repository states a licence -- not the install repository that
ships them, not the code repository, not the third-party collections.  So
``license.spdx`` is ``NOASSERTION`` and, under ``FORMAT.md`` rule 8, the
document is published only on a recorded determination that its content is
factual device documentation.  That determination is what
``license.redistribution: "factual-documentation"`` states, and it is what the
content supports: a template says which byte a fader sends, not what anyone
decided it should mean.  ``--quarantine-dir`` sends documents elsewhere when
the operator judges otherwise, and ``--no-redistribution`` withholds the
determination entirely.

The obligation to attribute does not go away with it.  ``authors`` carries
every author the source repository's history names, plus any the file declares
about itself -- "by Michael Bodenbach", "Files provided by Freex" -- verbatim.

How the mapping works
---------------------

*Message*.  The status byte says everything.  ``9x`` is ``note``, ``ax`` is
``poly_aftertouch``, ``bx`` is ``cc``, ``cx`` is ``program``, ``dx`` is
``aftertouch``, ``ex`` is ``pitchbend``; the channel is the low nibble plus
one.  A template carries no SysEx bytes at all, so rule 5 never has to drop a
message for being out of scope -- what it drops instead are the feedback
processors whose bytes CSI builds in C++ rather than reading from the file.

*Message generators*.

    Press        90 5e 7f 90 5e 00    a button, press and release
    Press        90 5e 7f             a button that sends nothing on release
    AnyPress     90 2e 7f             a button that alternates 7f / 00 itself
    Toggle       90 20 7f             an encoder's push switch
    Touch        90 68 7f 90 68 00    a fader's touch sensor
    Fader7Bit    b0 20 7f             absolute, one data byte
    Fader14Bit   e0 7f 7f             absolute, 14 bits
    Encoder      b0 10 7f [ ... ]     relative
    Encoder7Bit  b0 0a 7f             absolute (CSI derives the delta itself)
    EncoderPlain b0 10 7f             relative, one tick per message
    MFTEncoder   b0 00 7f [ ... ]     relative, MIDI Fighter Twister

``Toggle`` and ``Touch`` are separate physical controls that CSI writes inside
their neighbour's widget, so they become separate controls here, named
``<widget> Push`` and ``<widget> Touch``.  That is not an invention under rule
1: each has a MIDI address of its own that the file states outright.

*Encoders*.  This is the one place where reading the source wrong breaks a
control silently, so nothing here is assumed.  CSI's plain ``Encoder``
decodes ``(value & 0x3f)``, negated when ``value & 0x40`` is set --
``signed_bit``.  When a bracketed acceleration list is present the encoding is
read off the list itself rather than assumed: increments with bit 0x40 clear
and decrements with it set is ``signed_bit``, the reverse is ``signed_bit_2``,
and anything else is not an encoding this format has a name for, so the
control is dropped rather than guessed at.  A widget in ``RotaryWidgetClass``
or ``JogWheelWidgetClass`` with no list of its own is read the same way from
the file's ``AccelerationValues`` block.  ``EncoderPlain`` and ``MFTEncoder``
are ``signed_bit`` by the same test applied to the tables in CSI's own
``control_surface_midi_widgets.h``.  ``Encoder7Bit`` is **not** relative: the
wire carries an ordinary absolute 0-127 and CSI compares successive values
itself.

*Feedback*.  A feedback processor at the same address as the control's own
message makes the control ``both`` and adds no ``feedback`` field, which is
what the format asks for.  One at a different address becomes ``feedback``.
The comparison is on the address -- status and first data byte -- because a
template's third byte is a maximum, not a value: ``Fader7Bit b0 20 7f`` and
``FB_Fader7Bit b0 20 00`` are the same knob.

The display, meter and text processors -- ``FB_MCUDisplayUpper 3``,
``FB_MCUVUMeter 1``, ``FB_SCE24OLEDButton``, ``FB_FP16ScribbleLine2`` -- carry
a slot index rather than MIDI bytes, because CSI builds their SysEx in C++.
There is nothing in the file to convert, so they are dropped and counted in
``source.notes``.  A widget that holds only those produces no control.

*Kind*.  ``Encoder`` is an ``encoder``, or a ``wheel`` when the widget name
says jog or wheel.  ``Fader14Bit`` is a ``fader``.  ``Fader7Bit`` is whichever
of ``fader`` and ``knob`` the widget name indicates, and a ``knob`` when it
indicates neither -- CSI's own documentation says the generator covers both,
and every unhinted name in the corpus is a knob.  ``Press``, ``AnyPress`` and
``Toggle`` are ``button``, or ``pad`` when the name says so.

*Name*.  Rule 3 costs nothing here: CSI widget names are the hardware's own
legends -- ``Play``, ``Shift``, ``RecordArm5``, ``JogWheel`` -- rather than
anything about REAPER.  They are kept as written, with one space inserted
between a letter and a trailing digit so that ``Fader1`` reads ``Fader 1``.
No other reshaping: two names that differ are still two names.

*Group* comes from the template's own section comments (``/ TRANSPORT``,
``// Automation section``), which are the best available statement of the
hardware's layout.  Prose, version lines, attributions and instructions are
filtered out, and where the filter is unsure there is no group.

*Manufacturer and model* are not in the file.  A template states no device
name -- the folder does.  ``DEVICES`` below is an operator-supplied table
keyed by that folder or file stem; ``--no-device-table`` turns it off, and
``--manufacturer``/``--model``/``--preset``/``--requires`` override it for a
single run.  Every document says in ``source.notes`` when its identity came
from the table rather than from the file.

*Provenance*.  ``--repo`` points at the checkout an input came from and turns
on ``source.upstream``, ``source.authors`` (``git log --follow`` per file) and
``source.dates``.  Without it those fields are omitted rather than guessed.
No conversion timestamp is ever written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

CONVERTER_NAME = "csi2midimap"
CONVERTER_VERSION = "2"
SOURCE_FORMAT = "csi-surface-template"

# ---------------------------------------------------------------------------
# Operator-supplied device identity.
#
# A surface template names no device: the file is called Surface.txt and the
# folder around it carries the model.  These rows are the operator's reading of
# those folder names against the hardware they refer to, NOT anything the
# source states, and every document produced with them says so in
# source.notes.  A stem absent from this table yields a document with no
# manufacturer and no model, which FORMAT.md allows and prefers to a guess.
#
#   stem: (manufacturer, model, preset or None, requires or None)
# ---------------------------------------------------------------------------
DEVICES = {
    "AlphaTrack": ("Frontier Design Group", "AlphaTrack", None, None),
    "AsparionD700": ("Asparion", "D700", None, None),
    "BCF2000": ("Behringer", "BCF2000", None,
                "The template describes one user preset of a fully "
                "programmable surface; the surface must be sending the "
                "messages the template states."),
    "BCR2000": ("Behringer", "BCR2000", None,
                "The template describes one user preset of a fully "
                "programmable surface; load the BCR2000.bcr preset that CSI "
                "ships beside it."),
    "BCR2000EDIT": ("Behringer", "BCR2000", None,
                    "The template describes one user preset of a fully "
                    "programmable surface."),
    "BehringerXTouch": ("Behringer", "X-Touch", None, None),
    "BehringerXTouchExtender": ("Behringer", "X-Touch Extender", None, None),
    "C4": ("Mackie", "Control C4", None, None),
    "Console1": ("Softube", "Console 1", None, None),
    "Console1Fader": ("Softube", "Console 1 Fader", None, None),
    "Dicer": ("Novation", "Dicer", None, None),
    "FCB1010": ("Behringer", "FCB1010", None,
                "The template describes one user preset of a fully "
                "programmable pedalboard."),
    "FP16s1": ("PreSonus", "FaderPort 16", "Studio One mode", None),
    "FP8s1": ("PreSonus", "FaderPort 8", "Studio One mode", None),
    "FaderPort8_s1": ("PreSonus", "FaderPort 8", "Studio One mode", None),
    "Faderport16_s1": ("PreSonus", "FaderPort 16", "Studio One mode", None),
    "Faderport2": ("PreSonus", "FaderPort", "Studio One mode", None),
    "Faderportv2": ("PreSonus", "FaderPort", "Studio One mode", None),
    "FaderportClassic": ("PreSonus", "FaderPort", "Native mode", None),
    "IconPlatformNano_kab_1.0": ("Icon", "Platform Nano", None, None),
    "IconPlatformNano_v1_1": ("Icon", "Platform Nano", None, None),
    "IconV1M": ("Icon", "V1-M", None, None),
    "IconV1X": ("Icon", "V1-X", None, None),
    "Icon_P1M": ("Icon", "Platform M+", None, None),
    "LaunchPadMiniMK3": ("Novation", "Launchpad Mini MK3", None, None),
    "MCU": ("Mackie", "Control Universal", None, None),
    "MCU_XT": ("Mackie", "Control Universal XT", None, None),
    "MFTwister": ("DJ TechTools", "MIDI Fighter Twister", None,
                  "Use the MF_Utility to make the following changes on the MF "
                  "Twister: 1. Encoder MIDI Type: ENC 3FH/41H (all encoders) "
                  "2. Sensitivity: Velocity Sensitive (all encoders) "
                  "3. Switch Action Type: Shift Encoder Hold (all encoders)"),
    "Micro4k": ("Rocksolid", "Micro4k", None, None),
    "Nanokontrol2": ("Korg", "nanoKONTROL2", None, None),
    "QconPlatformB": ("Icon", "Platform B", None, None),
    "QconPlatformM": ("Icon", "Platform M", None, None),
    "QconProXNewFirm": ("Icon", "QCon Pro X", None, None),
    "RolandA800": ("Roland", "A-800PRO", None, None),
    "SSL_Nucleus_2": ("Solid State Logic", "Nucleus 2", None, None),
    "SSL_Nucleus_2XT": ("Solid State Logic", "Nucleus 2 XT", None, None),
    "SSL_UF8": ("Solid State Logic", "UF8", None, None),
    "Steinberg_CMC_QC": ("Steinberg", "CMC-QC", None, None),
    "Stienberg_CMC-QC-2": ("Steinberg", "CMC-QC", None, None),
    "X-Touch": ("Behringer", "X-Touch", None, None),
    "X-TouchXT": ("Behringer", "X-Touch Extender", None, None),
    "X-Touch_One": ("Behringer", "X-Touch One", None, None),
    "X_Touch": ("Behringer", "X-Touch", None, None),
    "X_Touch_One": ("Behringer", "X-Touch One", None, None),
    "X_Touch_ReaperBlog": ("Behringer", "X-Touch", None, None),
    "X_Touch_XT": ("Behringer", "X-Touch Extender", None, None),
}

# ---------------------------------------------------------------------------
# Grammar
# ---------------------------------------------------------------------------

# Message generators: the name CSI uses -> whether it takes one or two messages.
GENERATORS = {
    "Press", "AnyPress", "Toggle", "Touch",
    "Fader7Bit", "Fader7bit", "Fader14Bit", "FaderportClassicFader14Bit",
    "Encoder", "Encoder7Bit", "EncoderPlain", "MFTEncoder",
    # OSC-only, and present only to be recognised as such
    "Control", "MotorizedFaderWithoutTouch",
}
# Generators that are a neighbour's control rather than the widget's own.
SATELLITE = {"Toggle": "Push", "Touch": "Touch"}
RELATIVE = {"Encoder", "EncoderPlain", "MFTEncoder"}

STATUS_TYPES = {
    0x8: "note", 0x9: "note", 0xA: "poly_aftertouch", 0xB: "cc",
    0xC: "program", 0xD: "aftertouch", 0xE: "pitchbend",
}
# Types whose first data byte is an address rather than a value.
ADDRESSED = {"note", "poly_aftertouch", "cc"}

# Feedback processors whose MIDI bytes go on the wire as the template states
# them.  Read off CSI's control_surface_midi_widgets.h: each of these sends
# the status and first data byte it was given, substituting only the value.
FB_LITERAL = {
    "FB_TwoState", "FB_Fader7Bit", "FB_Fader7bit", "FB_Fader14Bit",
    "FB_FaderportClassicFader14Bit",
    "FB_ConsoleOneGainReductionMeter", "FB_GainReductionMeter",
    "FB_ConsoleOneVUMeter", "FB_VUMeter",
}
# FB_Encoder drives an MCU-style LED ring, which sits 0x20 above the encoder's
# own CC: the processor sends midi_message[1] + 0x20.  Taking the stated
# address at face value would claim the ring answers on the encoder's CC.
FB_NUMBER_OFFSET = {"FB_Encoder": 0x20}
# Everything else -- every RGB processor, every display, every meter that is
# not one of the two above, the whole SCE24 and Asparion families -- builds
# SysEx or several messages in code.  The template's bytes are an argument to
# that code, not a message, so there is nothing here to convert.

#: The words a template line can begin with.  A comment that starts with one
#: is a commented-out directive, not a section heading: templates carry whole
#: blocks of them, and `AccelerationValuesEnd` alone reads exactly like a
#: heading -- one word, no punctuation, no bytes.
BLOCK_KEYWORDS = {"Widget", "WidgetEnd", "StepSize", "StepSizeEnd",
                  "AccelerationValues", "AccelerationValuesEnd", "Zone", "ZoneEnd"}
CSI_KEYWORDS = BLOCK_KEYWORDS | GENERATORS | FB_LITERAL | set(FB_NUMBER_OFFSET)

HEX2 = re.compile(r"^[0-9a-fA-F]{2}$")

KNOB_WORDS = ("rotary", "knob", "pot", "pan", "gain", "freq", "drawbar",
              "volume", "threshold", "ratio", "release", "attack", "drive",
              "cut", "shape", "sustain", "character", "filter", "eq")
FADER_WORDS = ("fader", "slider")
WHEEL_WORDS = ("jog", "wheel", "shuttle")
PAD_WORDS = ("pad", "squarebutton", "grid", "launch")


def is_hex(tok):
    return bool(HEX2.match(tok))


class Directive:
    __slots__ = ("kind", "args", "line")

    def __init__(self, kind, args, line):
        self.kind = kind
        self.args = args
        self.line = line


class Widget:
    __slots__ = ("name", "wclass", "directives", "group", "line")

    def __init__(self, name, wclass, line):
        self.name = name
        self.wclass = wclass
        self.directives = []
        self.group = None
        self.line = line


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def strip_comment(raw):
    """Return (code, comment).  A line whose first token starts with '/' is
    wholly a comment; a '//' later in the line comments out the rest."""
    s = raw.rstrip("\n").rstrip()
    stripped = s.lstrip()
    if stripped.startswith("/"):
        return "", stripped.lstrip("/").strip()
    idx = s.find("//")
    if idx >= 0:
        return s[:idx].rstrip(), s[idx + 2:].strip()
    return s, ""


PROSE_START = re.compile(
    r"^(by|version|use|uses|if|when|thanks|note|notes|see|this|these|the file|"
    r"files|for best|i |we |you |add |change|upgrade|previous|abusing|a quick|"
    r"and |mode |in |to )", re.I)
DATE_LINE = re.compile(r"^\d{1,2}[./]\d{1,2}[./]\d{2,4}")


def heading_text(text):
    """A comment line with its decoration removed, which is the name a heading
    goes into the tree under.  ``## FADERS ##`` is the section FADERS, not a
    section whose name has hashes in it."""
    return text.strip().strip(" /#").strip()


def looks_like_heading(text):
    """A comment line is a section heading when it is short, is not prose, is
    not decoration, and is not a commented-out directive.  When it is not
    obviously one, it is not one."""
    t = heading_text(text)
    if not t or len(t) > 40:
        return False
    if set(t) <= set("/-=*_ #"):
        return False
    words = t.split()
    if not (1 <= len(words) <= 5):
        return False
    if DATE_LINE.match(t) or PROSE_START.match(t):
        return False
    if "http" in t.lower() or ":" in t or "." in t:
        return False
    # A line with MIDI bytes in it is a directive whatever its length: the
    # length cap this used to carry let `Toggle 90 53 7f` through.
    if any(is_hex(w) for w in words):
        return False
    head = words[0]
    if head in CSI_KEYWORDS or head.startswith("FB_") or head.startswith("WidgetEnd"):
        return False
    return True


def parse_mst(text):
    """Parse a surface template.

    Returns (header, widgets, accel, is_osc, malformed) where ``header`` is the
    list of comment lines before the first block, ``accel`` maps a widget class
    to (increments, decrements), and ``is_osc`` is true for an OSC surface,
    whose controls are addresses rather than MIDI bytes."""
    header = []
    widgets = []
    accel = {}
    malformed = []
    osc_generators = 0
    midi_generators = 0
    seen_block = False
    pending_comment = None
    cur = None
    block = None  # "StepSize" | "AccelerationValues"

    for n, raw in enumerate(text.splitlines(), 1):
        code, comment = strip_comment(raw)
        toks = code.split()

        if not toks:
            if comment:
                if not seen_block:
                    header.append(comment)
                elif looks_like_heading(comment):
                    pending_comment = heading_text(comment)
            continue

        head = toks[0]

        if block == "StepSize":
            if head == "StepSizeEnd":
                block = None
                pending_comment = None
            continue
        if block == "AccelerationValues":
            if head == "AccelerationValuesEnd":
                block = None
                pending_comment = None
            elif len(toks) >= 3 and toks[1] in ("Inc", "Dec"):
                vals = [int(t, 16) for t in toks[2:] if is_hex(t)]
                inc, dec = accel.get(toks[0], ([], []))
                if toks[1] == "Inc":
                    inc = inc + vals
                else:
                    dec = dec + vals
                accel[toks[0]] = (inc, dec)
            continue

        if head in ("StepSize", "AccelerationValues"):
            seen_block = True
            block = head
            pending_comment = None
            continue
        if head in ("StepSizeEnd", "AccelerationValuesEnd"):
            pending_comment = None
            continue

        if head == "Widget":
            seen_block = True
            if cur is not None:
                malformed.append((cur.line, "widget %r has no WidgetEnd" % cur.name))
                widgets.append(cur)
            if len(toks) < 2:
                malformed.append((n, "Widget line names no widget"))
                cur = None
                continue
            cur = Widget(toks[1], toks[2] if len(toks) > 2 else None, n)
            cur.group = pending_comment
            continue

        if head == "WidgetEnd":
            # pending_comment deliberately survives: one heading covers the run
            # of widgets written under it, which is the only reason to read it.
            if cur is not None:
                widgets.append(cur)
                cur = None
            continue
        if head.startswith("WidgetEnd"):
            # "WidgetEndRotary", "WidgetEndWidget" -- a missing newline upstream.
            malformed.append((n, "%r runs WidgetEnd into the next token" % head))
            if cur is not None:
                widgets.append(cur)
                cur = None
            continue

        if cur is None:
            continue

        if head in GENERATORS:
            if len(toks) > 1 and toks[1].startswith("/"):
                osc_generators += 1
            else:
                midi_generators += 1
        cur.directives.append(Directive(head, toks[1:], n))

    if cur is not None:
        malformed.append((cur.line, "widget %r has no WidgetEnd" % cur.name))
        widgets.append(cur)
    # A surface is OSC when it addresses its controls only by OSC path.  A MIDI
    # surface may still carry a few -- CSI's virtual widgets and placeholder
    # displays are written that way -- and those are dropped one by one.
    is_osc = osc_generators > 0 and midi_generators == 0
    return header, widgets, accel, is_osc, malformed


def parse_messages(args):
    """Read the leading hex bytes of a directive as one or two 3-byte messages.
    Returns (messages, extra) where extra is whatever followed them."""
    hexes = []
    i = 0
    while i < len(args) and is_hex(args[i]):
        hexes.append(int(args[i], 16))
        i += 1
    msgs = [tuple(hexes[j:j + 3]) for j in range(0, len(hexes) - 2, 3)]
    return msgs, args[i:]


def parse_accel_brackets(extra):
    """Read ``[ > 01-0f < 41-4f ]`` into (increments, decrements)."""
    if not extra or extra[0] != "[":
        return None
    inc, dec, cur = [], [], None
    for tok in extra[1:]:
        if tok == "]":
            break
        if tok == ">":
            cur = inc
        elif tok == "<":
            cur = dec
        elif cur is None:
            continue
        elif is_hex(tok):
            cur.append(int(tok, 16))
        elif re.match(r"^[0-9a-fA-F]{2}-[0-9a-fA-F]{2}$", tok):
            a, b = tok.split("-")
            a, b = int(a, 16), int(b, 16)
            cur.extend(range(min(a, b), max(a, b) + 1))
    return inc, dec


def encoding_from_lists(inc, dec):
    """Name the relative encoding a pair of acceleration lists describes.

    The sign bit is 0x40.  Increments below it and decrements above it is
    signed_bit; the other way round is signed_bit_2.  Anything else -- a list
    that straddles the bit, or an empty one -- has no name in this format."""
    if not inc or not dec:
        return None
    inc_hi = {bool(v & 0x40) for v in inc}
    dec_hi = {bool(v & 0x40) for v in dec}
    if len(inc_hi) != 1 or len(dec_hi) != 1 or inc_hi == dec_hi:
        return None
    return "signed_bit" if dec_hi == {True} else "signed_bit_2"


# ---------------------------------------------------------------------------
# Message conversion
# ---------------------------------------------------------------------------

def message_of(msg):
    """A 3-byte template message -> (message dict, address key, data value)."""
    status, d1, d2 = msg
    high = status >> 4
    mtype = STATUS_TYPES.get(high)
    if mtype is None:
        return None, None, None
    channel = (status & 0x0F) + 1
    out = {"type": mtype, "channel": channel}
    if mtype in ADDRESSED:
        out["number"] = d1
        value = d2
    elif mtype == "program":
        value = d1
    elif mtype == "pitchbend":
        value = (d2 << 7) | d1
    else:  # aftertouch
        value = d1
    key = (mtype, channel, out.get("number"))
    return out, key, value


def split_name(name):
    """``Fader1`` -> ``Fader 1``.  One space before a trailing digit run, and
    nothing else: a name that differs from another must keep differing."""
    return re.sub(r"(?<=[A-Za-z])(\d+[A-Za-z]?)$", r" \1", name)


def kind_of(generator, widget_name):
    low = widget_name.lower()
    if generator in ("Press", "AnyPress", "Toggle"):
        if any(w in low for w in PAD_WORDS):
            return "pad"
        return "button"
    if generator == "Touch":
        return "other"
    if generator in RELATIVE:
        if any(w in low for w in WHEEL_WORDS):
            return "wheel"
        return "encoder"
    if generator == "Encoder7Bit":
        return "knob"
    if generator in ("Fader14Bit", "FaderportClassicFader14Bit"):
        if any(w in low for w in KNOB_WORDS):
            return "knob"
        return "fader"
    # Fader7Bit: CSI's own documentation says it covers faders and knobs alike.
    if any(w in low for w in FADER_WORDS):
        return "fader"
    if any(w in low for w in WHEEL_WORDS):
        return "wheel"
    return "knob"


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------

class Warnings(list):
    def add(self, path, line, text):
        self.append({"file": path, "line": line, "message": text})


def convert_widget(w, accel, warn, path, dropped_fb):
    """One widget -> the controls it describes, in document order."""
    controls = []
    used_addresses = {}

    gens = [d for d in w.directives if d.kind in GENERATORS]
    fbs = [d for d in w.directives if d.kind.startswith("FB_")]

    primary = [d for d in gens if d.kind not in SATELLITE]

    for d in gens:
        if d.args and d.args[0].startswith("/"):
            dropped_fb[d.kind + " (OSC address)"] = dropped_fb.get(
                d.kind + " (OSC address)", 0) + 1
            continue
        msgs, extra = parse_messages(d.args)
        if not msgs:
            warn.add(path, d.line, "%s %s carries no MIDI message: dropped"
                     % (w.name, d.kind))
            continue

        message, key, _ = message_of(msgs[0])
        if message is None:
            warn.add(path, d.line, "%s %s has status %02x, which addresses no "
                     "control: dropped" % (w.name, d.kind, msgs[0][0]))
            continue

        name = split_name(w.name)
        if d.kind in SATELLITE and primary:
            name = "%s %s" % (name, SATELLITE[d.kind])

        value = {}
        if d.kind in RELATIVE:
            lists = parse_accel_brackets(extra)
            source = "the widget's own acceleration list"
            if lists is None and w.wclass and w.wclass in accel:
                lists = accel[w.wclass]
                source = "the file's AccelerationValues for " + w.wclass
            if lists is None:
                encoding = "signed_bit"
            else:
                encoding = encoding_from_lists(*lists)
                if encoding is None:
                    warn.add(path, d.line,
                             "%s %s: %s names no encoding this format has "
                             "(increments and decrements do not split on bit "
                             "0x40): dropped" % (w.name, d.kind, source))
                    continue
            value = {"mode": "relative", "encoding": encoding}
        else:
            value = {"mode": "absolute"}
            values = set()
            for m in msgs:
                mm, kk, vv = message_of(m)
                if kk == key and vv is not None:
                    values.add(vv)
            if d.kind in ("Press", "AnyPress", "Toggle", "Touch"):
                value["sends"] = sorted(values)

        control = {"name": name, "kind": kind_of(d.kind, w.name)}
        # momentary is a statement about a button or a pad; a fader's touch
        # sensor is neither, whatever it sends.
        if control["kind"] in ("button", "pad"):
            if d.kind == "AnyPress":
                value["momentary"] = False
            elif d.kind in ("Press", "Toggle") and len(msgs) >= 2:
                value["momentary"] = True
        if w.group:
            control["group"] = w.group
        control["direction"] = "in"
        control["message"] = message
        control["value"] = value
        if d.kind == "FaderportClassicFader14Bit" and len(msgs) >= 2:
            # Two CCs, coarse then fine: that is a cc14 and not two controls.
            m2, _, _ = message_of(msgs[1])
            if (message["type"] == "cc" and m2 and m2["type"] == "cc"
                    and m2["channel"] == message["channel"]):
                message["type"] = "cc14"
                message["lsb"] = m2["number"]
        if d.kind == "Encoder7Bit":
            control["description"] = ("Absolute 0-127; the encoder keeps "
                                      "sending 00 and 7f past its ends.")
        elif d.kind == "Touch":
            control["description"] = "Touch sensor of %s." % split_name(w.name)

        used_addresses.setdefault(key, []).append(control)
        controls.append(control)

    # Feedback.
    leftover = []
    for d in fbs:
        if d.kind not in FB_LITERAL and d.kind not in FB_NUMBER_OFFSET:
            dropped_fb[d.kind] = dropped_fb.get(d.kind, 0) + 1
            continue
        msgs, _ = parse_messages(d.args)
        if not msgs:
            dropped_fb[d.kind] = dropped_fb.get(d.kind, 0) + 1
            continue
        message, key, _ = message_of(msgs[0])
        if message is None:
            dropped_fb[d.kind] = dropped_fb.get(d.kind, 0) + 1
            continue
        offset = FB_NUMBER_OFFSET.get(d.kind)
        if offset is not None:
            if "number" not in message or message["number"] + offset > 127:
                dropped_fb[d.kind] = dropped_fb.get(d.kind, 0) + 1
                continue
            message["number"] += offset
            key = (message["type"], message["channel"], message["number"])
        if key in used_addresses:
            for c in used_addresses[key]:
                c["direction"] = "both"
            continue
        leftover.append((d, message))

    if leftover:
        if len(controls) == 1 and len(leftover) == 1:
            controls[0]["direction"] = "both"
            value = controls[0].pop("value")
            controls[0]["feedback"] = leftover[0][1]
            controls[0]["value"] = value
        elif not controls and all(d.kind in FB_LITERAL for d, _ in leftover):
            for i, (d, message) in enumerate(leftover):
                name = split_name(w.name)
                if len(leftover) > 1:
                    name = "%s %d" % (name, i + 1)
                c = {"name": name, "kind": "other"}
                if w.group:
                    c["group"] = w.group
                c["direction"] = "out"
                c["message"] = message
                c["value"] = {"mode": "absolute"}
                controls.append(c)
        else:
            for d, _ in leftover:
                dropped_fb[d.kind] = dropped_fb.get(d.kind, 0) + 1

    return controls


# --------------------------------------------------------------------------
# names that restate their group
#
# A name and its group are both levels of one address, so a name that opens
# with its own group says the same thing twice: "AMP Lfo2amt" in group "Amp"
# is /Amp/AMP Lfo2amt.  FORMAT.md rule 3 asks for the address to be written as
# one, and the group is already saying that part of it.
# --------------------------------------------------------------------------

ECHO_SEPARATORS = " \t-_:;,./|"


def echo_levels(group):
    """A group as its levels, whichever of the two forms it was written in."""
    if group is None:
        return ()
    if isinstance(group, list):
        return tuple(group)
    return tuple(part.strip() for part in group.split(":"))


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


def unique_names(controls, warn, path):
    """Names must be distinct within a group.  A collision means two widgets
    were named the same thing; number them rather than lose one."""
    seen = {}
    for c in controls:
        key = (json.dumps(c.get("group"), sort_keys=True), c["name"])
        if key in seen:
            seen[key] += 1
            c["name"] = "%s (%d)" % (c["name"], seen[key])
        else:
            seen[key] = 1
    return controls


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------

def git(repo, *args):
    try:
        out = subprocess.run(["git", "-C", repo] + list(args),
                             capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return out.stdout


def repo_identity(repo):
    url = (git(repo, "config", "--get", "remote.origin.url") or "").strip()
    if url.endswith(".git"):
        url = url[:-4]
    if url.startswith("git@github.com:"):
        url = "https://github.com/" + url[len("git@github.com:"):]
    commit = (git(repo, "rev-parse", "HEAD") or "").strip()
    ref = (git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    project = url.rstrip("/").rsplit("/", 1)[-1] if url else os.path.basename(
        os.path.abspath(repo))
    return url, commit, ref, project


def file_history(repo, relpath):
    out = git(repo, "log", "--follow", "--date=short",
              "--format=%an%x1f%ae%x1f%ad", "--", relpath)
    if not out:
        return [], None, None
    rows = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 3:
            rows.append(parts)
    if not rows:
        return [], None, None
    by_person = {}
    for name, email, date in rows:
        e = by_person.setdefault((name, email),
                                 {"name": name, "email": email, "commits": 0,
                                  "first": date, "last": date, "from": "git"})
        e["commits"] += 1
        e["first"] = min(e["first"], date)
        e["last"] = max(e["last"], date)
    authors = sorted(by_person.values(), key=lambda a: (a["first"], a["name"]))
    dates = {"created": min(a["first"] for a in authors),
             "modified": max(a["last"] for a in authors)}
    return authors, dates, rows


DECLARED_AUTHOR = re.compile(
    r"^(by\s+.+|.*\bprovided by\b.*|.*\bcourtesy of\b.*)$", re.I)


# ---------------------------------------------------------------------------
# Document
# ---------------------------------------------------------------------------

def build_document(path, text, data, opts, warn):
    header, widgets, accel, is_osc, malformed = parse_mst(text)
    for line, message in malformed:
        warn.add(path, line, message)

    if is_osc:
        warn.add(path, 0, "OSC surface: its controls are addresses, not MIDI "
                          "messages, and this format describes MIDI: skipped")
        return None
    if not widgets:
        warn.add(path, 0, "no Widget blocks: skipped")
        return None

    dropped_fb = {}
    controls = []
    for w in widgets:
        controls.extend(convert_widget(w, accel, warn, path, dropped_fb))
    if not controls:
        warn.add(path, 0, "no widget describes a MIDI message: skipped")
        return None
    unique_names(controls, warn, path)
    # After unique_names, so that what is compared for a clash is what the
    # document will actually carry.
    strip_group_echo(controls)

    stem = opts["stem"]
    doc = {"format": "score.midi-device/1"}

    manufacturer = opts.get("manufacturer")
    model = opts.get("model")
    preset = opts.get("preset")
    requires = opts.get("requires")
    from_table = False
    if opts.get("use_table") and stem in DEVICES:
        t_man, t_mod, t_pre, t_req = DEVICES[stem]
        manufacturer = manufacturer or t_man
        model = model or t_mod
        preset = preset or t_pre
        requires = requires or t_req
        from_table = True

    if manufacturer:
        doc["manufacturer"] = manufacturer
    if model:
        doc["model"] = model
    if preset:
        doc["preset"] = preset
    if requires:
        doc["requires"] = requires

    match = []
    if manufacturer and model:
        match.append("%s %s" % (manufacturer, model))
        match.append(model)
    else:
        match.append(stem.replace("_", " "))
    doc["match"] = match

    # ---- source -----------------------------------------------------------
    source = {"format": SOURCE_FORMAT}
    notes = []

    if opts.get("repo"):
        url, commit, ref, project = repo_identity(opts["repo"])
        upstream = {}
        if opts.get("upstream_project") or project:
            upstream["project"] = opts.get("upstream_project") or project
        if opts.get("upstream_url") or url:
            upstream["url"] = opts.get("upstream_url") or url
        if commit:
            upstream["commit"] = commit
        rel = opts.get("upstream_path") or os.path.relpath(
            os.path.abspath(path), os.path.abspath(opts["repo"]))
        upstream["path"] = rel.replace(os.sep, "/")
        if opts.get("upstream_ref") or ref:
            upstream["ref"] = opts.get("upstream_ref") or ref
        if upstream:
            source["upstream"] = upstream

    source["file"] = {
        "name": os.path.basename(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }

    license_obj = {"spdx": opts.get("license_spdx", "NOASSERTION")}
    if license_obj["spdx"] == "NOASSERTION" and opts.get("redistribution"):
        license_obj["redistribution"] = "factual-documentation"
    if opts.get("license_from"):
        license_obj["from"] = opts["license_from"]
    if opts.get("license_url"):
        license_obj["url"] = opts["license_url"]
    if opts.get("license_path"):
        license_obj["path"] = opts["license_path"]
    if "path" not in license_obj and "url" not in license_obj:
        # The claim has to be checkable, and for NOASSERTION what there is to
        # check is the repository: that it states no licence anywhere.
        repo_url = source.get("upstream", {}).get("url")
        if repo_url:
            license_obj["url"] = repo_url
    source["license"] = license_obj

    authors = []
    if opts.get("repo"):
        # --upstream-path names the tracked file when the input was extracted
        # from an archive the repository ships; its history is the archive's.
        rel = opts.get("upstream_path") or os.path.relpath(
            os.path.abspath(path), os.path.abspath(opts["repo"]))
        git_authors, dates, _ = file_history(opts["repo"], rel)
        authors.extend(git_authors)
        if dates:
            source_dates = dates
        else:
            source_dates = None
    else:
        source_dates = None

    for line in header:
        t = line.strip().strip("/").strip()
        if t and DECLARED_AUTHOR.match(t) and len(t) <= 80:
            authors.append({"from": "declared", "verbatim": t})
    if authors:
        source["authors"] = authors
    if source_dates:
        source["dates"] = source_dates

    source["converter"] = {"name": CONVERTER_NAME,
                           "version": CONVERTER_VERSION}

    for line in header:
        t = line.strip().strip("/").strip()
        if t:
            notes.append(t)
    if from_table:
        notes.append("manufacturer and model are supplied by the converter's "
                     "device table, keyed by the template's folder name; a "
                     "surface template states no device name of its own")
    notes.append("direction is derived, not stated: a surface template "
                 "describes what the hardware sends, so a control is \"in\" "
                 "unless the template gives it a feedback processor, which "
                 "makes it \"both\"")
    if any(c["value"].get("mode") == "relative" for c in controls):
        notes.append("value.encoding is read off each encoder's own "
                     "acceleration list -- increments clear of bit 0x40 and "
                     "decrements above it is signed_bit, the reverse is "
                     "signed_bit_2 -- and where a template states no list, "
                     "from CSI's own Encoder_Midi_CSIMessageGenerator, which "
                     "negates (value & 0x3f) when value & 0x40 is set")
    if any("feedback" in c or c["direction"] == "both" for c in controls):
        if any(c.get("feedback", {}).get("type") == "cc" for c in controls):
            notes.append("an FB_Encoder LED ring is written at the encoder's "
                         "CC number plus 0x20, which is where CSI's "
                         "Encoder_Midi_FeedbackProcessor sends it, not at the "
                         "number the template states")
    if dropped_fb:
        parts = ", ".join("%s x%d" % (k, v) for k, v in sorted(dropped_fb.items()))
        notes.append("feedback processors whose MIDI bytes CSI builds in code "
                     "rather than putting on the wire as the template states "
                     "them -- SysEx displays, RGB LEDs written as several "
                     "messages, meters addressed by slot -- were dropped: "
                     + parts)
    if opts.get("notes"):
        notes.extend(opts["notes"])
    if notes:
        source["notes"] = notes

    doc["source"] = source
    doc["controls"] = controls
    return doc


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def is_template(name):
    low = name.lower()
    return low.endswith(".mst") or low == "surface.txt"


def collect(inputs):
    found = []
    for item in inputs:
        if os.path.isdir(item):
            for root, dirs, files in os.walk(item):
                dirs[:] = sorted(d for d in dirs
                                 if d not in (".git", "__MACOSX"))
                for f in sorted(files):
                    if is_template(f):
                        found.append(os.path.join(root, f))
        elif os.path.isfile(item):
            found.append(item)
    return sorted(set(found))


def stem_of(path):
    base = os.path.basename(path)
    if base.lower() == "surface.txt":
        return os.path.basename(os.path.dirname(os.path.abspath(path)))
    return os.path.splitext(base)[0]


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Convert CSI surface templates (.mst / Surface.txt) into "
                    "score MIDI device maps.")
    p.add_argument("inputs", nargs="+", metavar="INPUT")
    p.add_argument("-o", "--output", help="directory for the documents")
    p.add_argument("--stdout", action="store_true",
                   help="print one document and write nothing")
    p.add_argument("--report", help="write statistics and drops as JSON")
    p.add_argument("-q", "--quiet", action="store_true")
    p.add_argument("--repo", help="the checkout an input came from; enables "
                                  "upstream, authors and dates")
    p.add_argument("--upstream-project")
    p.add_argument("--upstream-url")
    p.add_argument("--upstream-ref")
    p.add_argument("--upstream-path",
                   help="override the repository-relative path, for inputs "
                        "extracted from an archive the repository tracks")
    p.add_argument("--manufacturer")
    p.add_argument("--model")
    p.add_argument("--preset")
    p.add_argument("--requires")
    p.add_argument("--no-device-table", action="store_true",
                   help="do not supply manufacturer and model from the "
                        "converter's table")
    p.add_argument("--license-spdx", default="NOASSERTION")
    p.add_argument("--license-from", default="upstream project")
    p.add_argument("--license-url")
    p.add_argument("--license-path")
    p.add_argument("--no-redistribution", action="store_true",
                   help="withhold the rule 8 factual-documentation "
                        "determination from NOASSERTION documents")
    p.add_argument("--quarantine-dir",
                   help="send documents that carry no redistribution "
                        "determination here instead of to --output")
    p.add_argument("--note", action="append", default=[],
                   help="append a line to source.notes (repeatable)")
    args = p.parse_args(argv)

    if not args.stdout and not args.output:
        p.error("one of -o/--output and --stdout is required")

    files = collect(args.inputs)
    if not files:
        print("csi2midimap: no surface template found", file=sys.stderr)
        return 1

    warn = Warnings()
    written = []
    skipped = []
    by_digest = {}
    for path in files:
        with open(path, "rb") as fh:
            data = fh.read()
        digest = hashlib.sha256(data).hexdigest()
        if digest in by_digest:
            warn.add(path, 0, "byte-identical to %s: two devices cannot have "
                              "the same template, so this copy is skipped "
                              "rather than published under a name its bytes "
                              "do not describe" % by_digest[digest])
            skipped.append(path)
            continue
        by_digest[digest] = path
        text = data.decode("utf-8", errors="replace")
        opts = {
            "stem": stem_of(path),
            "repo": args.repo,
            "upstream_project": args.upstream_project,
            "upstream_url": args.upstream_url,
            "upstream_ref": args.upstream_ref,
            "upstream_path": args.upstream_path,
            "manufacturer": args.manufacturer,
            "model": args.model,
            "preset": args.preset,
            "requires": args.requires,
            "use_table": not args.no_device_table,
            "license_spdx": args.license_spdx,
            "license_from": args.license_from,
            "license_url": args.license_url,
            "license_path": args.license_path,
            "redistribution": not args.no_redistribution,
            "notes": args.note,
        }
        doc = build_document(path, text, data, opts, warn)
        if doc is None:
            skipped.append(path)
            continue
        if args.stdout:
            json.dump(doc, sys.stdout, indent=1, ensure_ascii=False)
            sys.stdout.write("\n")
            continue
        quarantined = (args.quarantine_dir
                       and doc["source"]["license"]["spdx"] == "NOASSERTION"
                       and "redistribution" not in doc["source"]["license"])
        outdir = args.quarantine_dir if quarantined else args.output
        os.makedirs(outdir, exist_ok=True)
        out = os.path.join(outdir, opts["stem"] + ".midimap.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
        written.append((out, len(doc["controls"])))
        if not args.quiet:
            print("%s: %d controls" % (out, len(doc["controls"])),
                  file=sys.stderr)

    if not args.quiet:
        for w in warn:
            print("%s:%d: %s" % (w["file"], w["line"], w["message"]),
                  file=sys.stderr)
        print("csi2midimap: %d documents, %d skipped, %d warnings"
              % (len(written), len(skipped), len(warn)), file=sys.stderr)

    if args.report:
        report = {
            "documents": [{"path": p, "controls": n} for p, n in written],
            "skipped": skipped,
            "warnings": list(warn),
        }
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=1, ensure_ascii=False)
            fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
