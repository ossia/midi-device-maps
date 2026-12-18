#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check .midimap.json documents against spec/FORMAT.md.

Usage
-----

    validate.py FILE_OR_DIR [FILE_OR_DIR ...]

A directory is searched, recursively, for ``*.midimap.json``.  Every problem is
printed as ``path: where: what``, where ``where`` is the JSON path of the
offending value; the exit status is 1 if any error was found, 0 otherwise.
``--strict`` also turns warnings into errors, ``--quiet`` prints only the
summary, ``--errors-only`` hides warnings but still counts them.

Errors are documents the spec forbids.  Warnings are documents the spec allows
but that are worth a second look -- an unverifiable licence claim, a one-element
channel array, a device that can never be matched to a port.

What is checked
---------------

Document: ``format`` is exactly ``score.midi-device/1``; ``source`` and
``controls`` are present; ``manufacturer`` and ``model`` are non-empty when
present (a source may genuinely not name the device, so their absence is only a
warning); ``preset`` is a string or a ``{name, sysex}`` object with at least one
member, and a ``sysex`` -- one message or an array of them -- is lowercase hex
bytes from ``f0`` to ``f7``, ``??`` for a per-unit device ID, with no data byte
above 0x7f; ``requires``, ``description`` and ``match`` are well
formed when present.

Control: ``name``, ``kind``, ``direction``, ``message`` and ``value`` present;
``kind`` and ``direction`` from their enumerations; ``group`` a string that
nests on ``:``, or an array whose members are levels taken literally; ``when``
naming a program 0-127 and optionally a bank, or an array of such conditions;
names distinct within a group,
compared exactly.

message: ``type`` from its enumeration; ``channel`` 1-16, an ascending duplicate
free array of channels, or null; ``number`` absent for ``pitchbend``,
``aftertouch`` and ``program``, present for the types that address something;
``range`` only on a ``note``, and exclusive with ``number`` there; ``bank`` only
on a ``program``.

value: ``mode`` is ``absolute`` or ``relative``; ``encoding`` is present, and
valid, exactly when the mode is relative; ``min`` and ``max`` are absent when it
is; ``sends`` is ascending, duplicate free and within the message type's natural
range; ``labels`` do not overlap, and lie within 0-127 on a ``program``;
``momentary`` only on buttons, pads and keys.

Source (the provenance obligations of "Rules for metadata"): ``format``,
``file``, ``license`` and ``converter`` present; ``file.sha256`` is 64 hex
characters and ``file.bytes`` a non-negative integer; ``license.spdx`` is a
plausible SPDX identifier or ``NOASSERTION``, with at most one of ``path`` and
``url`` and the one the ``from`` calls for; ``upstream`` carries a 40-hex
``commit`` with ``project``, ``url`` and ``path``; every git author entry
carries ``name``, ``commits``, ``first`` and ``last``, every declared entry
carries ``verbatim``; dates are ISO ``YYYY-MM-DD``; and no field anywhere holds
a timestamp of the conversion itself, which would make re-runs differ.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

FORMAT_ID = "score.midi-device/1"

KINDS = {"fader", "knob", "encoder", "button", "pad", "key", "wheel",
         "ribbon", "xy", "parameter", "other"}
DIRECTIONS = {"in", "out", "both"}
MSG_TYPES = {"cc", "cc14", "nrpn", "rpn", "note", "pitchbend", "aftertouch",
             "poly_aftertouch", "program"}
MODES = {"absolute", "relative"}
ENCODINGS = {"twos_complement", "signed_bit", "signed_bit_2", "binary_offset"}
ORIENTATIONS = {"unipolar", "bipolar"}
#: Kinds that can report a contact that ends. A touch-sensitive jog wheel
#: and a ribbon say when the finger leaves, which is the same fact a
#: button's release states.
MOMENTARY_KINDS = {"button", "pad", "key", "wheel", "ribbon"}

# "An *address*, never a value": the types that address nothing carry no number.
NO_NUMBER = {"pitchbend", "aftertouch", "program"}
# the types whose number is mandatory; `note` is conditional (see check_message)
NEEDS_NUMBER = {"cc", "cc14", "nrpn", "rpn", "poly_aftertouch"}
# where a second CC / parameter LSB means anything
LSB_TYPES = {"cc14", "nrpn", "rpn"}

# the range a data value has when min/max are omitted
NATURAL_RANGE = {
    "cc": (0, 127),
    "note": (0, 127),
    "aftertouch": (0, 127),
    "poly_aftertouch": (0, 127),
    "program": (0, 127),
    "cc14": (0, 16383),
    "nrpn": (0, 16383),
    "rpn": (0, 16383),
    "pitchbend": (0, 16383),
}

SOURCE_FORMATS = {"ardour-midi-binding-map", "mixxx-controller-mapping",
                  "csi-surface-template",
                  "midnam", "cubase-generic-remote", "midi-guide-csv",
    "manufacturer-midi-implementation",
}
#: Source formats that come out of a version-controlled repository, and so
#: must pin the commit they were converted from.
REPOSITORY_SOURCES = {"ardour-midi-binding-map", "mixxx-controller-mapping",
                      "midnam", "csi-surface-template"}

LICENSE_FROM = {"upstream project", "file header", "declared"}
KNOWN_SPDX = {
    "GPL-2.0-or-later", "GPL-2.0-only", "GPL-3.0-or-later", "GPL-3.0-only",
    "LGPL-2.1-or-later", "LGPL-3.0-or-later", "MIT", "BSD-2-Clause",
    "BSD-3-Clause", "Apache-2.0", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0",
    "ISC", "Zlib", "Unlicense", "NOASSERTION",
}

DOC_FIELDS = ("format", "manufacturer", "model", "preset", "requires",
              "description", "match", "source", "controls")
CONTROL_FIELDS = ("name", "kind", "group", "direction", "message", "feedback",
                  "value", "when", "layer", "description")
MESSAGE_FIELDS = ("type", "channel", "number", "lsb", "bank", "range")
VALUE_FIELDS = ("mode", "encoding", "min", "max", "default", "sends",
                "orientation", "scale", "labels", "momentary", "inverted", "pickup")
SOURCE_FIELDS = ("format", "upstream", "file", "license", "authors", "dates",
                 "links", "converter", "notes")

RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
RE_SHA1 = re.compile(r"^[0-9a-f]{40}$")
RE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RE_SPDX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]*$")
RE_SYSEX = re.compile(r"^f0(?: (?:[0-9a-f]{2}|\?\?))* f7$")
# a wall-clock timestamp: a date with a time of day next to it
RE_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}|\d{2}:\d{2}:\d{2}")
STAMP_KEYS = re.compile(
    r"^(generated|generated_at|converted|converted_at|timestamp|created_at|"
    r"run_at|date|now|time)$", re.I)
# verbatim text is copied from the source, so a timestamp inside it is the
# source's, not ours; rule 1 outranks rule 3 there.
VERBATIM_PATHS = (".verbatim", ".notes", ".notices", ".description",
                  ".requires")

MISSING = object()


class Report:
    def __init__(self, path):
        self.path = path
        self.errors = []
        self.warnings = []

    def err(self, where, what):
        self.errors.append("%s: %s: %s" % (self.path, where, what))

    def warn(self, where, what):
        self.warnings.append("%s: %s: %s" % (self.path, where, what))


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _int(rep, where, value, lo, hi, field):
    if not is_int(value):
        rep.err(where, "%s must be an integer, got %r" % (field, value))
        return False
    if not lo <= value <= hi:
        rep.err(where, "%s %d is outside %d..%d" % (field, value, lo, hi))
        return False
    return True


def _nonempty_str(rep, where, value, field, fatal=True):
    if not isinstance(value, str) or not value.strip():
        (rep.err if fatal else rep.warn)(
            where, "%s must be a non-empty string, got %r" % (field, value))
        return False
    return True


# --------------------------------------------------------------------------
# document


def check_sysex(rep, where, sysex):
    """f0 .. f7, lowercase, single-space separated, no data byte above 0x7f.

    ``??`` stands for a byte that depends on the individual unit rather than
    the model -- a SysEx device ID the host fills in before sending.  It is a
    byte anywhere but at the ends, which are f0 and f7, and being unknown it
    cannot be checked against 0x80.
    """
    if not isinstance(sysex, str) or not sysex:
        rep.err(where, "sysex must be a non-empty string, got %r" % (sysex,))
        return
    if not RE_SYSEX.match(sysex):
        rep.err(where, "sysex must be lowercase two-digit hex bytes, or ?? for "
                       "a per-unit device ID, separated by single spaces, "
                       "starting f0 and ending f7, got %r" % (sysex,))
        return
    for i, byte in enumerate(sysex.split(" ")[1:-1], start=1):
        if byte == "??":
            continue
        if int(byte, 16) > 0x7f:
            rep.err(where, "sysex byte %d (%s) is a status byte; everything "
                           "between f0 and f7 must be below 0x80" % (i, byte))


def check_sysex_field(rep, where, sysex):
    """One message, or a sequence of them when one does not enter the mode."""
    if not isinstance(sysex, list):
        check_sysex(rep, where, sysex)
        return
    if not sysex:
        rep.err(where, "sysex must be a non-empty array when it is one")
        return
    if len(sysex) == 1:
        rep.warn(where, "sysex is a one-element array; write the string")
    for i, msg in enumerate(sysex):
        check_sysex(rep, "%s[%d]" % (where, i), msg)


def check_preset(rep, preset):
    if isinstance(preset, str):
        if not preset.strip():
            rep.err("preset", "must be a non-empty string when it is a string")
        return
    if not isinstance(preset, dict):
        rep.err("preset", "must be a string or an object with name and/or "
                          "sysex, got %r" % (preset,))
        return
    if not preset:
        rep.err("preset", "object form must carry at least one of name, sysex")
        return
    if "name" in preset:
        _nonempty_str(rep, "preset.name", preset["name"], "preset.name")
    if "sysex" in preset:
        check_sysex_field(rep, "preset.sysex", preset["sysex"])
    unknown = [k for k in preset if k not in ("name", "sysex")]
    for k in unknown:
        rep.warn("preset", "unknown field preset.%s" % k)
    if not any(k in preset for k in ("name", "sysex")):
        rep.err("preset", "object form must carry at least one of name, sysex")


# --------------------------------------------------------------------------
# message


def check_bank(rep, where, bank, field):
    """message.bank and when.bank have the same shape."""
    if not isinstance(bank, dict):
        rep.err(where, "%s must be an object with msb and/or lsb, got %r"
                % (field, bank))
        return
    if not bank:
        rep.err(where, "%s must carry at least one of msb, lsb" % field)
        return
    for k in ("msb", "lsb"):
        if k in bank:
            _int(rep, where, bank[k], 0, 127, "%s.%s" % (field, k))
    for k in bank:
        if k not in ("msb", "lsb"):
            rep.warn(where, "unknown field %s.%s" % (field, k))
    if not any(k in bank for k in ("msb", "lsb")):
        rep.err(where, "%s must carry at least one of msb, lsb" % field)


def check_channel(rep, where, msg, label):
    ch = msg.get("channel", MISSING)
    if ch is MISSING:
        rep.warn(where, "%s.channel is absent; use null for \"whichever "
                        "channel the device is set to\"" % label)
        return
    if ch is None:
        return
    if isinstance(ch, list):
        if not ch:
            rep.err(where, "%s.channel must be a non-empty array" % label)
            return
        ok = True
        for i, c in enumerate(ch):
            if not _int(rep, where, c, 1, 16, "%s.channel[%d]" % (label, i)):
                ok = False
        if not ok:
            return
        if len(set(ch)) != len(ch):
            rep.err(where, "%s.channel has duplicate channels: %r"
                    % (label, ch))
        elif ch != sorted(ch):
            rep.err(where, "%s.channel must be sorted ascending, got %r "
                           "(output has to be deterministic)" % (label, ch))
        if len(ch) == 1:
            rep.warn(where, "%s.channel is a one-element array; write the "
                            "integer %d" % (label, ch[0]))
        return
    _int(rep, where, ch, 1, 16, "%s.channel" % label)


def check_message(rep, where, msg, label="message"):
    if not isinstance(msg, dict):
        rep.err(where, "%s must be an object" % label)
        return None
    typ = msg.get("type")
    if typ not in MSG_TYPES:
        rep.err(where, "%s.type %r is not one of %s"
                % (label, typ, ", ".join(sorted(MSG_TYPES))))
        typ = None

    check_channel(rep, where, msg, label)

    num = msg.get("number", MISSING)
    rng = msg.get("range", MISSING)

    if typ == "note":
        # "A control cannot say both": with a number the note is the address,
        # with a range the note is the value.
        if num is not MISSING and rng is not MISSING:
            rep.err(where, "%s has both number and range; a note control is "
                           "addressed by one note or covers a range of them, "
                           "not both" % label)
        elif num is MISSING and rng is MISSING:
            rep.err(where, "%s needs either number or range on a note" % label)
    elif typ in NO_NUMBER:
        if num is not MISSING and num is not None:
            rep.err(where, "%s.number must be absent for %s, which addresses "
                           "nothing" % (label, typ))
    elif typ in NEEDS_NUMBER and (num is MISSING or num is None):
        rep.err(where, "%s.number is required for %s" % (label, typ))

    if num is not MISSING and num is not None:
        _int(rep, where, num, 0, 127, "%s.number" % label)

    if rng is not MISSING:
        if typ is not None and typ != "note":
            rep.err(where, "%s.range is only for a note control, not %s"
                    % (label, typ))
        if not isinstance(rng, dict) or "from" not in rng or "to" not in rng:
            rep.err(where, "%s.range needs from and to" % label)
        else:
            lo_ok = _int(rep, where, rng["from"], 0, 127,
                         "%s.range.from" % label)
            hi_ok = _int(rep, where, rng["to"], 0, 127, "%s.range.to" % label)
            if lo_ok and hi_ok and rng["from"] > rng["to"]:
                rep.err(where, "%s.range.from %d is greater than range.to %d"
                        % (label, rng["from"], rng["to"]))
            for k in rng:
                if k not in ("from", "to"):
                    rep.warn(where, "unknown field %s.range.%s" % (label, k))

    if "lsb" in msg and msg["lsb"] is not None:
        _int(rep, where, msg["lsb"], 0, 127, "%s.lsb" % label)
        if typ is not None and typ not in LSB_TYPES:
            rep.warn(where, "%s.lsb means nothing for %s" % (label, typ))

    if "bank" in msg:
        if typ is not None and typ != "program":
            rep.err(where, "%s.bank is for a program change only, not %s"
                    % (label, typ))
        check_bank(rep, where, msg["bank"], "%s.bank" % label)

    for k in msg:
        if k not in MESSAGE_FIELDS:
            rep.warn(where, "unknown field %s.%s" % (label, k))
    return typ


# --------------------------------------------------------------------------
# value


def check_labels(rep, where, labels, typ):
    if not isinstance(labels, list):
        rep.err(where, "value.labels must be an array")
        return
    if not labels:
        rep.err(where, "value.labels must be a non-empty array when present")
        return
    spans = []
    for i, lab in enumerate(labels):
        if not isinstance(lab, dict):
            rep.err(where, "value.labels[%d] must be an object" % i)
            continue
        if not isinstance(lab.get("name"), str) or not lab["name"]:
            rep.err(where, "value.labels[%d] has no name" % i)
        lo_ok = _int(rep, where, lab.get("from"), 0, 16383,
                     "value.labels[%d].from" % i)
        hi_ok = _int(rep, where, lab.get("to"), 0, 16383,
                     "value.labels[%d].to" % i)
        if not (lo_ok and hi_ok):
            continue
        lo, hi = lab["from"], lab["to"]
        if lo > hi:
            rep.err(where, "value.labels[%d].from %d is greater than .to %d"
                    % (i, lo, hi))
            continue
        if typ == "program" and (lo > 127 or hi > 127):
            rep.err(where, "value.labels[%d] spans %d..%d; a program number is "
                           "0..127" % (i, lo, hi))
        else:
            nat = NATURAL_RANGE.get(typ)
            if nat is not None and (lo < nat[0] or hi > nat[1]):
                rep.warn(where, "value.labels[%d] spans %d..%d, outside the "
                                "natural range of a %s (%d..%d)"
                         % (i, lo, hi, typ, nat[0], nat[1]))
        spans.append((lo, hi, i))
    spans.sort()
    for (lo, hi, i), (nlo, nhi, j) in zip(spans, spans[1:]):
        if nlo <= hi:
            rep.err(where, "value.labels[%d] (%d..%d) overlaps labels[%d] "
                           "(%d..%d)" % (i, lo, hi, j, nlo, nhi))


def check_sends(rep, where, sends, typ):
    if not isinstance(sends, list):
        rep.err(where, "value.sends must be an array")
        return
    if not sends:
        rep.err(where, "value.sends must be a non-empty array when present")
        return
    nat = NATURAL_RANGE.get(typ, (0, 16383))
    ok = True
    for i, v in enumerate(sends):
        if not _int(rep, where, v, nat[0], nat[1], "value.sends[%d]" % i):
            ok = False
    if not ok:
        return
    if len(set(sends)) != len(sends):
        rep.err(where, "value.sends has duplicate values: %r" % (sends,))
    elif sends != sorted(sends):
        rep.err(where, "value.sends must be sorted ascending, got %r "
                       "(output has to be deterministic)" % (sends,))


def check_value(rep, where, val, kind, typ):
    if not isinstance(val, dict):
        rep.err(where, "value must be an object")
        return
    mode = val.get("mode")
    if mode not in MODES:
        rep.err(where, "value.mode %r is not absolute or relative" % (mode,))
    enc = val.get("encoding")
    if mode == "relative":
        if enc is None:
            rep.err(where, "value.encoding is required when mode is relative")
        elif enc not in ENCODINGS:
            rep.err(where, "value.encoding %r is not one of %s"
                    % (enc, ", ".join(sorted(ENCODINGS))))
    elif enc is not None:
        rep.err(where, "value.encoding is only meaningful when mode is "
                       "relative")

    lo = val.get("min", MISSING)
    hi = val.get("max", MISSING)
    default = val.get("default", MISSING)
    if mode == "relative":
        for f, v in (("min", lo), ("max", hi)):
            if v is not MISSING:
                rep.err(where, "value.%s must be absent when mode is relative; "
                               "a delta's range is fixed by the encoding" % f)
        if default is not MISSING:
            rep.warn(where, "value.default means nothing when mode is relative")

    for f, v in (("min", lo), ("max", hi), ("default", default)):
        if v is not MISSING and not is_int(v):
            rep.err(where, "value.%s must be an integer, got %r" % (f, v))
    nat = NATURAL_RANGE.get(typ)
    if nat is not None and mode != "relative":
        for f, v in (("min", lo), ("max", hi), ("default", default)):
            if is_int(v) and not nat[0] <= v <= nat[1]:
                rep.warn(where, "value.%s %d is outside the natural range of a "
                                "%s (%d..%d)" % (f, v, typ, nat[0], nat[1]))
    if is_int(lo) and is_int(hi) and lo > hi:
        rep.err(where, "value.min %d is greater than value.max %d" % (lo, hi))
    if is_int(default) and is_int(lo) and is_int(hi) and not lo <= default <= hi:
        rep.err(where, "value.default %d is outside min..max" % default)

    if "sends" in val:
        check_sends(rep, where, val["sends"], typ)
        if lo is not MISSING or hi is not MISSING:
            rep.warn(where, "value.sends together with min/max says two "
                            "different things about the same control")

    orient = val.get("orientation")
    if orient is not None and orient not in ORIENTATIONS:
        rep.err(where, "value.orientation %r is not unipolar or bipolar"
                % (orient,))
    if "scale" in val:
        check_scale(rep, where + ".value.scale", val["scale"])
        # labels name every value; scale describes a continuum. A control that
        # has both is saying the values are named and not named at once.
        if val.get("labels"):
            rep.warn(where + ".value",
                     "has both labels and a scale; labels name values, a scale "
                     "describes a continuum")

    if "momentary" in val:
        if not isinstance(val["momentary"], bool):
            rep.err(where, "value.momentary must be a boolean")
        elif kind not in MOMENTARY_KINDS:
            rep.err(where, "value.momentary is for buttons, pads and keys, "
                           "not %r" % (kind,))
    for f in ("inverted", "pickup"):
        if f in val and not isinstance(val[f], bool):
            rep.err(where, "value.%s must be a boolean" % f)
    if "labels" in val:
        check_labels(rep, where, val["labels"], typ)
    for k in val:
        if k not in VALUE_FIELDS:
            rep.warn(where, "unknown field value.%s" % k)


# --------------------------------------------------------------------------
# control


def check_group(rep, where, group):
    """Returns the canonical group path, or None when it is unusable.

    The string form nests on ``:``; the array form states the levels outright
    and each member is taken literally, which is the only way to write a level
    whose own name contains a colon.
    """
    if isinstance(group, str):
        if not group.strip():
            rep.err(where, "group must be a non-empty string when present")
            return None
        return tuple(p.strip() for p in group.split(":"))
    if isinstance(group, list):
        if not group:
            rep.err(where, "group must be a non-empty array when it is one")
            return None
        path = []
        ok = True
        for i, level in enumerate(group):
            if not isinstance(level, str) or not level.strip():
                rep.err(where, "group[%d] must be a non-empty string, got %r"
                        % (i, level))
                ok = False
                continue
            path.append(level)
        return tuple(path) if ok else None
    rep.err(where, "group must be a string or an array of strings, got %r"
            % (group,))
    return None


def check_one_condition(rep, where, cond, label):
    if not isinstance(cond, dict):
        rep.err(where, "%s must be an object" % label)
        return
    if "program" not in cond:
        rep.err(where, "%s.program is required" % label)
    else:
        _int(rep, where, cond["program"], 0, 127, "%s.program" % label)
    if "bank" in cond:
        check_bank(rep, where, cond["bank"], "%s.bank" % label)
    for k in cond:
        if k not in ("program", "bank"):
            rep.warn(where, "unknown field %s.%s" % (label, k))


def check_when(rep, where, when):
    """One condition, or an array of them: the control exists while any holds.

    A drum kit's note names are shared by dozens of patches, so the array is
    what keeps one control from being written once per patch.
    """
    if not isinstance(when, list):
        check_one_condition(rep, where, when, "when")
        return
    if not when:
        rep.err(where, "when must be a non-empty array when it is one")
        return
    if len(when) == 1:
        rep.warn(where, "when is a one-element array; write the object")
    seen = {}
    for i, cond in enumerate(when):
        label = "when[%d]" % i
        check_one_condition(rep, where, cond, label)
        if not isinstance(cond, dict):
            continue
        key = json.dumps(cond, sort_keys=True)
        if key in seen:
            rep.err(where, "%s repeats the condition already given in %s"
                    % (label, seen[key]))
        else:
            seen[key] = label


def check_controls(rep, controls):
    if not isinstance(controls, list):
        rep.err("controls", "must be an array")
        return
    if not controls:
        rep.warn("controls", "is empty; the document describes no control at "
                             "all")
    # Every control's address, so that a layer naming its base can be checked
    # against something rather than taken on trust.
    known_paths = set()
    for c in controls:
        if isinstance(c, dict) and isinstance(c.get("name"), str):
            g = c.get("group")
            levels = g if isinstance(g, list) else (
                [p.strip() for p in g.split(":")] if isinstance(g, str) else [])
            known_paths.add("/".join([str(x) for x in levels] + [c["name"]]))

    # Two controls on one address is the silent-wrong-note failure: a host
    # moves both at once and one can never be reached alone. Legitimate only
    # when something separates them -- a `when` naming different programs, or a
    # `layer` saying they are one piece of hardware under a modifier.
    addressed = {}
    for i, c in enumerate(controls):
        if not isinstance(c, dict):
            continue
        m = c.get("message")
        if not isinstance(m, dict):
            continue
        # A program change addresses only its bank; the value is the program
        # number. One bank's patches are routinely split across groups by
        # instrument family, which shares the address on purpose.
        if m.get("type") == "program":
            continue
        # Built from values this function has not type-checked yet, so
        # everything goes through a representation that any JSON can take: a
        # malformed control must be reported by the checks below, not kill the
        # run before they happen.
        ch = m.get("channel")
        key = (
            json.dumps(
                [m.get("type"), ch, m.get("number"), m.get("lsb"),
                 c.get("direction"), m.get("bank"), c.get("when"), c.get("layer")],
                sort_keys=True, default=repr))
        addressed.setdefault(key, []).append((i, c.get("name")))

    for key, holders in addressed.items():
        if len(holders) < 2:
            continue
        first = controls[holders[0][0]].get("message", {})
        rep.warn("controls[%d]" % holders[0][0],
                 "%d controls claim one address (%s ch %s #%s) with nothing to "
                 "tell them apart: %s"
                 % (len(holders), first.get("type"), first.get("channel"),
                    first.get("number"),
                    ", ".join(repr(n) for _, n in holders[:4])))

    seen = {}
    for i, c in enumerate(controls):
        where = "controls[%d]" % i
        if not isinstance(c, dict):
            rep.err(where, "must be an object")
            continue
        name = c.get("name")
        if not isinstance(name, str) or not name.strip():
            rep.err(where, "name is required and must be a non-empty string")
            name = None
        kind = c.get("kind")
        if kind not in KINDS:
            rep.err(where, "kind %r is not one of %s"
                    % (kind, ", ".join(sorted(KINDS))))
        group = None
        if "group" in c:
            group = check_group(rep, where, c["group"])
        if c.get("direction") not in DIRECTIONS:
            rep.err(where, "direction %r is not in, out or both"
                    % (c.get("direction"),))
        if name is not None:
            # compared exactly: WoodblockL and WoodBlockL are two pads
            key = (group or (), name)
            if key in seen:
                rep.err(where, "duplicate control name %r in group %r (also "
                               "%s)" % (name, ":".join(group or ()), seen[key]))
            else:
                seen[key] = where

        typ = None
        if "message" not in c:
            rep.err(where, "message is required")
        else:
            typ = check_message(rep, where, c["message"])
        if "feedback" in c:
            check_message(rep, where, c["feedback"], "feedback")
        if "value" not in c:
            rep.err(where, "value is required")
        else:
            check_value(rep, where, c["value"], kind, typ)
        if "when" in c:
            check_when(rep, where, c["when"])
        if "layer" in c:
            check_layer(rep, where + ".layer", c["layer"], known_paths)
        desc = c.get("description")
        if desc is not None:
            if not isinstance(desc, str):
                rep.err(where, "description must be a string")
            elif "\n" in desc:
                rep.err(where, "description must be one line")
        for k in c:
            if k not in CONTROL_FIELDS:
                rep.warn(where, "unknown field %s" % k)


# --------------------------------------------------------------------------
# source


def check_authors(rep, authors):
    if not isinstance(authors, list) or not authors:
        rep.err("source.authors", "must be a non-empty array when present")
        return
    for i, a in enumerate(authors):
        where = "source.authors[%d]" % i
        if not isinstance(a, dict):
            rep.err(where, "must be an object")
            continue
        origin = a.get("from")
        if origin not in ("git", "declared"):
            rep.err(where, "from %r is not git or declared" % (origin,))
        if origin == "git":
            if not isinstance(a.get("name"), str) or not a["name"].strip():
                rep.err(where, "a git author must carry a name")
            for f in ("commits", "first", "last"):
                if f not in a:
                    rep.err(where, "a git author must carry %s" % f)
            if "commits" in a and (isinstance(a["commits"], bool) or
                                   not isinstance(a["commits"], int) or
                                   a["commits"] < 1):
                rep.err(where, "commits must be a positive integer")
            for f in ("first", "last"):
                v = a.get(f)
                if isinstance(v, str) and not RE_DATE.match(v):
                    rep.err(where, "%s %r is not an ISO YYYY-MM-DD date"
                            % (f, v))
            if isinstance(a.get("first"), str) and \
                    isinstance(a.get("last"), str) and a["first"] > a["last"]:
                rep.err(where, "first is later than last")
        elif origin == "declared":
            # a declared string may name several parties, and picking one
            # drops the others: name is optional, verbatim is not.
            if not isinstance(a.get("verbatim"), str) or not a["verbatim"]:
                rep.err(where, "a declared author must carry the verbatim "
                               "string it came from")
            if "name" in a and (not isinstance(a["name"], str) or
                                not a["name"].strip()):
                rep.err(where, "name must be a non-empty string when present")
        if "email" in a and not isinstance(a["email"], str):
            rep.err(where, "email must be a string")


#: The determinations rule 8 defines. A NOASSERTION document is published only
#: when it carries one of these, so the set is closed on purpose.
REDISTRIBUTION_DETERMINATIONS = frozenset({"factual-documentation"})


def _not_json(token):
    raise ValueError("%s is not valid JSON" % token)


def check_scale(rep, where, scale):
    if not isinstance(scale, dict):
        rep.err(where, "must be an object")
        return

    numeric = [k for k in ("min", "max") if k in scale]
    named = [k for k in ("from", "to") if k in scale]
    if not numeric and not named:
        rep.err(where, "must carry min/max or from/to")
    if len(numeric) == 1:
        rep.err(where, "has %s without its counterpart" % numeric[0])
    if len(named) == 1:
        rep.err(where, "has %s without its counterpart" % named[0])
    if numeric and named:
        rep.warn(where, "states both a numeric range and named ends; one or "
                        "the other says what the scale is")

    for k in ("min", "max"):
        v = scale.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
            rep.err(where + "." + k, "must be a number")
    for k in ("from", "to", "unit"):
        v = scale.get(k)
        if v is not None and (not isinstance(v, str) or not v):
            rep.err(where + "." + k, "must be a non-empty string")

    # A scale that maps the range onto itself says nothing.
    if (isinstance(scale.get("min"), (int, float))
            and not isinstance(scale.get("min"), bool)
            and scale.get("min") == scale.get("max")):
        rep.err(where, "min and max are equal, so the scale has no extent")

    for k in scale:
        if k not in ("min", "max", "from", "to", "unit"):
            rep.warn(where, "unknown field scale.%s" % k)


def check_layer(rep, where, layer, known_paths):
    if not isinstance(layer, dict):
        rep.err(where, "must be an object")
        return
    name = layer.get("name")
    if not isinstance(name, str) or not name:
        rep.err(where + ".name", "is required and must be a non-empty string")
    of = layer.get("of")
    if of is not None:
        if not isinstance(of, str) or not of:
            rep.err(where + ".of", "must be a non-empty control path")
        elif of not in known_paths:
            rep.err(where + ".of", "names no control in this document: %r" % (of,))
    for k in layer:
        if k not in ("name", "of"):
            rep.warn(where, "unknown field layer.%s" % k)


def check_license(rep, lic):
    if not isinstance(lic, dict):
        rep.err("source.license", "is required and must be an object")
        return
    spdx = lic.get("spdx")
    if not isinstance(spdx, str) or not spdx:
        rep.err("source.license.spdx", "is required (or \"NOASSERTION\")")
    elif not RE_SPDX.match(spdx):
        rep.err("source.license.spdx",
                "%r is not a plausible SPDX identifier" % (spdx,))
    elif spdx not in KNOWN_SPDX:
        rep.warn("source.license.spdx",
                 "%r is not a licence this validator knows" % (spdx,))

    origin = lic.get("from")
    if "from" in lic and origin not in LICENSE_FROM:
        rep.warn("source.license.from", "%r is not one of %s"
                 % (origin, ", ".join(sorted(LICENSE_FROM))))

    for f in ("path", "url"):
        if f in lic:
            _nonempty_str(rep, "source.license." + f, lic[f],
                          "source.license." + f)
    if "path" in lic and "url" in lic:
        rep.err("source.license", "carries both path and url; the licence "
                                  "lives in one place, so give at most one")

    notices = lic.get("notices")
    if notices is not None:
        if not isinstance(notices, list) or not notices:
            rep.err("source.license.notices",
                    "must be a non-empty array when present")
        else:
            for i, n in enumerate(notices):
                if not isinstance(n, str) or not n.strip():
                    rep.err("source.license.notices[%d]" % i,
                            "must be a non-empty string")

    # An unverifiable licence claim is a quality problem, not a malformed
    # document, so these are warnings.
    where = "source.license"
    if origin == "upstream project" and "path" not in lic and "url" not in lic:
        rep.warn(where, "from is \"upstream project\" but neither path nor url "
                        "says where the licence file is, so the claim cannot "
                        "be checked")
    if origin == "file header":
        if "path" in lic or "url" in lic:
            rep.warn(where, "from is \"file header\", where the evidence is "
                            "notices; path and url belong to a licence file "
                            "elsewhere")
        # A document that states no notice at all is the ordinary case for a
        # manufacturer's implementation chart, and is exactly what the
        # factual-documentation determination is about; absence there is the
        # finding, not an omission.
        if not notices and not lic.get("redistribution"):
            rep.warn(where, "from is \"file header\" but no notices carry the "
                            "header it was read from")

    for k in lic:
        if k not in ("spdx", "from", "path", "url", "notices", "redistribution"):
            rep.warn(where, "unknown field source.license.%s" % k)

    # rule 8: the field that decides whether a NOASSERTION document is
    # published, so a typo in it must not read as a determination.
    redist = lic.get("redistribution")
    if lic.get("spdx") == "NOASSERTION" and redist is None:
        # Rule 8: absence is what says "not published", so a document that
        # reaches the published set without one is the case with consequences.
        rep.err(where,
                "spdx is NOASSERTION with no redistribution determination, so "
                "no grant covers this document")
    if redist is not None:
        if redist not in REDISTRIBUTION_DETERMINATIONS:
            rep.err(
                where,
                "source.license.redistribution %r is not a determination the format "
                "defines (%s)"
                % (redist, ", ".join(sorted(REDISTRIBUTION_DETERMINATIONS))))
        elif lic.get("spdx") != "NOASSERTION":
            rep.warn(
                where,
                "source.license.redistribution is only meaningful on a NOASSERTION "
                "document; this one names %r" % lic.get("spdx"))


def check_source(rep, src):
    if not isinstance(src, dict):
        rep.err("source", "must be an object")
        return
    fmt = src.get("format")
    if not isinstance(fmt, str) or not fmt:
        rep.err("source.format", "is required")
    elif fmt not in SOURCE_FORMATS:
        rep.warn("source.format", "%r is not one of the formats FORMAT.md "
                                  "lists" % (fmt,))

    f = src.get("file")
    if not isinstance(f, dict):
        rep.err("source.file", "is required and must be an object")
    else:
        if not isinstance(f.get("name"), str) or not f["name"]:
            rep.err("source.file.name", "is required")
        sha = f.get("sha256")
        if not isinstance(sha, str) or not RE_SHA256.match(sha):
            rep.err("source.file.sha256", "must be 64 hex characters, got %r"
                    % (sha,))
        n = f.get("bytes")
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            rep.err("source.file.bytes", "must be a non-negative integer, "
                                         "got %r" % (n,))

    if "license" not in src:
        rep.err("source.license", "is required")
    else:
        check_license(rep, src["license"])

    up = src.get("upstream")
    if up is not None:
        if not isinstance(up, dict):
            rep.err("source.upstream", "must be an object")
        else:
            for fld in ("project", "url", "path"):
                if not isinstance(up.get(fld), str) or not up[fld]:
                    rep.err("source.upstream." + fld, "is required")
            # A published document has no history to pin, so `commit` is
            # required only where there is a repository to have one.
            commit = up.get("commit")
            if commit is None:
                if src.get("format") in REPOSITORY_SOURCES:
                    rep.err("source.upstream.commit",
                            "is required when the source is a repository")
                elif not isinstance(up.get("revision"), str):
                    rep.warn("source.upstream",
                             "names no commit and no revision, so the exact "
                             "version converted cannot be identified")
            elif not isinstance(commit, str) or not RE_SHA1.match(commit):
                rep.err("source.upstream.commit",
                        "must be a full 40-character commit SHA, got %r"
                        % (commit,))
            if "ref" in up and (not isinstance(up["ref"], str) or
                                not up["ref"]):
                rep.err("source.upstream.ref", "must be a non-empty string")

    if "authors" in src:
        check_authors(rep, src["authors"])

    dates = src.get("dates")
    if dates is not None:
        if not isinstance(dates, dict):
            rep.err("source.dates", "must be an object")
        else:
            for k in ("created", "modified"):
                v = dates.get(k)
                if v is None:
                    continue
                if not isinstance(v, str) or not RE_DATE.match(v):
                    rep.err("source.dates." + k,
                            "%r is not an ISO YYYY-MM-DD date" % (v,))
            if isinstance(dates.get("created"), str) and \
                    isinstance(dates.get("modified"), str) and \
                    dates["created"] > dates["modified"]:
                rep.err("source.dates", "created is later than modified")

    conv = src.get("converter")
    if not isinstance(conv, dict):
        rep.err("source.converter", "is required and must be an object")
    else:
        for fld in ("name", "version"):
            if not isinstance(conv.get(fld), str) or not conv[fld]:
                rep.err("source.converter." + fld, "is required")

    links = src.get("links")
    if links is not None:
        if not isinstance(links, dict):
            rep.err("source.links", "must be an object")
        else:
            for k, v in links.items():
                if not isinstance(v, str) or not v:
                    rep.err("source.links." + str(k),
                            "must be a non-empty string")

    notes = src.get("notes")
    if notes is not None:
        if isinstance(notes, str):
            if not notes.strip():
                rep.err("source.notes", "must be a non-empty string")
        elif isinstance(notes, list):
            if not notes:
                rep.err("source.notes", "must be a non-empty array when it is "
                                        "one")
            for i, n in enumerate(notes):
                if not isinstance(n, str) or not n.strip():
                    rep.err("source.notes[%d]" % i,
                            "must be a non-empty string")
        else:
            rep.err("source.notes", "must be a string or an array of strings, "
                                    "got %r" % (notes,))

    for k in src:
        if k not in SOURCE_FIELDS:
            rep.warn("source", "unknown field source.%s" % k)


# --------------------------------------------------------------------------


def check_no_conversion_timestamp(rep, node, where="$"):
    """Rule 3: nothing in the document may record when it was converted."""
    if isinstance(node, dict):
        for k, v in node.items():
            if STAMP_KEYS.match(str(k)):
                rep.err(where, "field %r looks like a conversion timestamp; "
                               "output must not record when it was run" % k)
            check_no_conversion_timestamp(rep, v, "%s.%s" % (where, k))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            check_no_conversion_timestamp(rep, v, "%s[%d]" % (where, i))
    elif isinstance(node, str):
        if RE_TIMESTAMP.search(node) and \
                not any(p in where for p in VERBATIM_PATHS):
            rep.err(where, "holds a wall-clock timestamp (%r); output must "
                           "stay byte-identical across re-runs" % node[:60])


def validate(path):
    rep = Report(path)
    try:
        with open(path, encoding="utf-8") as fh:
            # NaN and Infinity are Python extensions, not JSON. Accepting them
            # would pass a document the consumer's parser rejects, which is the
            # one kind of disagreement this tool exists to prevent.
            doc = json.load(fh, parse_constant=_not_json)
    except (OSError, ValueError) as e:
        rep.err("$", "cannot be read as JSON: %s" % e)
        return rep
    if not isinstance(doc, dict):
        rep.err("$", "must be a JSON object")
        return rep

    if doc.get("format") != FORMAT_ID:
        rep.err("format", "must be exactly %r, got %r"
                % (FORMAT_ID, doc.get("format")))
    for fld in ("manufacturer", "model"):
        if fld in doc:
            _nonempty_str(rep, fld, doc[fld], fld)
        else:
            # "A source may genuinely not name the device"; the document is
            # still usable, it just cannot be matched to a port automatically.
            rep.warn(fld, "is absent; the document can be chosen by hand but "
                          "never matched to a port automatically")
    if "preset" in doc:
        check_preset(rep, doc["preset"])
    for fld in ("requires", "description"):
        if fld in doc:
            _nonempty_str(rep, fld, doc[fld], fld)
    if isinstance(doc.get("description"), str) and "\n" in doc["description"]:
        rep.warn("description", "contains a newline")
    match = doc.get("match")
    if match is not None:
        # match may legitimately be derived from manufacturer and model.
        if not isinstance(match, list) or not match:
            rep.err("match", "must be a non-empty array when present")
        else:
            for i, m in enumerate(match):
                if not isinstance(m, str) or not m.strip():
                    rep.err("match[%d]" % i, "must be a non-empty string")

    if "source" not in doc:
        rep.err("source", "is required")
    else:
        check_source(rep, doc["source"])

    if "controls" not in doc:
        rep.err("controls", "is required")
    else:
        check_controls(rep, doc["controls"])

    for k in doc:
        if k not in DOC_FIELDS:
            rep.warn(k, "unknown top-level field")

    check_no_conversion_timestamp(rep, doc)
    return rep


def collect(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs.sort()
                for f in sorted(files):
                    if f.endswith(".midimap.json"):
                        out.append(os.path.join(root, f))
        else:
            out.append(p)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="validate.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__.split("Usage\n-----\n", 1)[0].strip(),
        epilog=__doc__.split("What is checked\n---------------\n", 1)[1].strip())
    ap.add_argument("paths", nargs="+", metavar="FILE_OR_DIR",
                    help=".midimap.json files, or directories holding them")
    ap.add_argument("--strict", action="store_true",
                    help="treat warnings as errors")
    ap.add_argument("-e", "--errors-only", action="store_true",
                    help="do not print warnings (they are still counted)")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="print only the summary")
    args = ap.parse_args(argv)

    files = collect(args.paths)
    if not files:
        ap.error("no .midimap.json files found")

    bad = 0
    n_err = n_warn = 0
    for path in files:
        rep = validate(path)
        n_err += len(rep.errors)
        n_warn += len(rep.warnings)
        if rep.errors or (args.strict and rep.warnings):
            bad += 1
        if not args.quiet:
            for line in rep.errors:
                print("error: " + line)
            if not args.errors_only:
                for line in rep.warnings:
                    print("warning: " + line)
    print("%d file(s) checked, %d ok, %d with errors; %d error(s), "
          "%d warning(s)" % (len(files), len(files) - bad, bad, n_err, n_warn))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
