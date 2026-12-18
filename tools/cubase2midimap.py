#!/usr/bin/env python3
"""Convert Cubase Generic Remote exports to score MIDI device maps.

Source format
-------------
Cubase's Device Setup > Generic Remote can export its configuration as XML.
There is no published schema; the structure below was established from the
XSLT in https://github.com/janminor/cubase (CubaseGenericRemote.html), which
renders the two tables of the Generic Remote dialog, and cross-checked against
real exports.

    <remotedescription version="1.1">
      <ctrltable name="Standard MIDI">     <- the upper table: the HARDWARE
        <ctrl>
          <name>Knob 1</name>              <- "Control Name" as typed by the user
          <stat>176</stat>                 <- "MIDI Status", status byte, channel 0
          <chan>0</chan>                   <- "MIDI Channel", zero-based
          <addr>20</addr>                  <- "Address": CC number or note number
          <max>127</max>                   <- "Max Value"
          <flags>1</flags>                 <- "Flags": receive / transmit / pickup
        </ctrl>
      </ctrltable>
      <bank name="VST 1-16">               <- the lower table: the DAW ASSIGNMENT
        <entry ctrl="Knob 1">
          <value>
            <device>VST Mixer</device>
            <chan>-2</chan>
            <name>volume</name>
            <flags>256</flags>             <- push button / toggle
          </value>
        </entry>
      </bank>
    </remotedescription>

Only ``<ctrltable>`` describes hardware, and only it is used for naming, per
rule 3 of the format contract.  ``<bank>`` is what the control does inside
Cubase; it is consulted for two things a physical description legitimately
needs -- whether a control behaves as a momentary button, and a hint at its
kind -- and is otherwise recorded only in ``description``.

Flag decoding
-------------
``<ctrl><flags>`` is a bitfield.  The Generic Remote dialog offers Receive,
Transmit and Pickup, and the observed values are 1, 2, 3 and 11:

    bit 0 (1)   Receive   -- Cubase reads this control  -> direction "in"
    bit 1 (2)   Transmit  -- Cubase writes it (LED, motor fader) -> "out"
    bit 3 (8)   Pickup    -- soft takeover, which the format does carry as
                             value.pickup: the source states it about the
                             control even though acting on it is the host's job

Bit 2 (4) is never observed and is reported as unknown rather than guessed.

A ``<ctrl>`` that sets neither Receive nor Transmit is not a control this
converter can place a direction on from the flags, but its *message* is
perfectly expressible, and rule 5's test is the message.  It is kept, with the
direction derived the way the format says to derive it -- a controller
description says what the hardware sends, so ``in`` -- and the derivation
recorded in ``source.notes``.

``<bank><entry><value><flags>`` is a second bitfield, observed as 0, 1, 256
and 257:

    bit 0 (1)   Push Button -> the control reports a release, momentary = true
    bit 8 (256) Toggle      -> the control latches,          momentary = false

When both are set, Push Button wins: it is the statement about the hardware.

Device identity
---------------
A Generic Remote export names neither manufacturer nor model -- it only knows
the user's own control labels.  ``--manufacturer`` and ``--model`` supply them;
without those the converter falls back to the file name, and to "Unknown" when
even that yields nothing.  This is a real limitation of the source format, not
of the conversion.

What is dropped
---------------
Per rule 5, and the test is the *message*: a ``<ctrl>`` whose ``<stat>`` is not
a channel-voice status byte, or whose channel or address is outside the range
the message can carry.  Nothing is dropped for what it does inside Cubase.
Every drop is reported and recorded in the document's ``source.notes``.

Redistribution
--------------
Rule 8: a document whose ``source.license.spdx`` is ``NOASSERTION`` carries no
grant, so it is written to ``--quarantine-dir`` instead of ``--out-dir``.  The
routing is the converter's, not a cleanup afterwards, so re-running can never
promote an unlicensed document into the published set.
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
SOURCE_FORMAT = "cubase-generic-remote"
CONVERTER = collections.OrderedDict([("name", "cubase2midimap"), ("version", "1")])

CTRL_RECEIVE = 0x1
CTRL_TRANSMIT = 0x2
CTRL_PICKUP = 0x8
CTRL_KNOWN = CTRL_RECEIVE | CTRL_TRANSMIT | CTRL_PICKUP

BANK_PUSH_BUTTON = 0x1
BANK_TOGGLE = 0x100
BANK_KNOWN = BANK_PUSH_BUTTON | BANK_TOGGLE

COMMENT_RE = re.compile(r"<!--(.*?)-->", re.S)
NOTICE_RE = re.compile(r"copyright|\(c\)|gnu |general public license|licen[sc]e|"
                       r"free software|warranty|redistribute", re.I)

MANUFACTURERS = [
    "Universal Audio", "Native Instruments", "Behringer", "Novation", "Presonus",
    "Akai", "Alesis", "Arturia", "Korg", "M-Audio", "Nektar", "Icon", "Mackie",
    "Roland", "Yamaha", "Steinberg", "Softube", "Faderport", "Nord",
]

KIND_HINTS = [
    (r"\b(jog|shuttle|platter)\b", "wheel"),
    (r"\b(wheel|pitch ?bend|modulation)\b", "wheel"),
    (r"\b(crossfader|cross[- ]?fade|fader|slider)\b", "fader"),
    (r"\b(pad)\b", "pad"),
    (r"\b(encoder|rotary)\b", "encoder"),
    (r"\b(knob|pot|potentiometer|trim)\b", "knob"),
    (r"\b(ribbon|touch ?strip)\b", "ribbon"),
    (r"\b(x ?/? ?y|xy)\b", "xy"),
    (r"\b(button|btn|switch|pushbutton|pedal|footswitch)\b", "button"),
    (r"\b(led|lamp|light|backlight|display|meter)\b", "other"),
]

GENERATED_NAME_RE = re.compile(
    r"^(Fader|Knob|Encoder|Button|Pad|Key|Wheel|Ribbon|XY|Parameter|Control) \d+"
    r"( \(\d+\))?$")

# The one natural range of each message type.  Bounds equal to these are
# omitted; a <max> that narrows one is not.
NATURAL_RANGE = {
    "cc": (0, 127),
    "note": (0, 127),
    "poly_aftertouch": (0, 127),
    "aftertouch": (0, 127),
    "program": (0, 127),
    "pitchbend": (-8192, 8191),
}

# What a Generic Remote's "Max Value" column can legally say, which for pitch
# bend is the 14-bit wire range rather than the signed range the format uses.
SOURCE_MAX = {
    "cc": 127,
    "note": 127,
    "poly_aftertouch": 127,
    "aftertouch": 127,
    "program": 127,
    "pitchbend": 16383,
}


class Drop(Exception):
    pass


# ---------------------------------------------------------------------------
# parsing helpers
# ---------------------------------------------------------------------------

def clean_text(text):
    if text is None:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def parse_int(text, what):
    if text is None or not text.strip():
        raise Drop("missing <%s>" % what)
    try:
        return int(text.strip(), 0)
    except ValueError:
        raise Drop("unparseable <%s> %r" % (what, text.strip()))


def decode_status(stat):
    """Return (type, needs_number).  Raises Drop when unusable."""
    if stat < 0x80 or stat > 0xFF:
        raise Drop("<stat> %d is not a MIDI status byte" % stat)
    if stat & 0x0F:
        # Cubase keeps the channel in <chan>; a status with the nibble set is
        # not something this converter can interpret without guessing.
        raise Drop("<stat> %d carries a channel nibble; channel lives in <chan>"
                   % stat)
    high = stat & 0xF0
    return {
        0x80: ("note", True),
        0x90: ("note", True),
        0xA0: ("poly_aftertouch", True),
        0xB0: ("cc", True),
        0xC0: ("program", False),
        0xD0: ("aftertouch", False),
        0xE0: ("pitchbend", False),
    }.get(high, (None, None))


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
        rec = people.setdefault((name, email), {"commits": 0, "dates": []})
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
    authors.sort(key=lambda a: (a["first"], a["name"], a.get("email", "")))
    span = collections.OrderedDict([("created", min(dates)),
                                    ("modified", max(dates))]) if dates else None
    return authors, span


def build_source(path, opts, notes):
    src = collections.OrderedDict()
    src["format"] = SOURCE_FORMAT

    relpath = None
    if opts.repo:
        relpath = os.path.relpath(os.path.abspath(path), os.path.abspath(opts.repo))
    if opts.repo and opts.commit and opts.upstream_project and opts.upstream_url:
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
    # Where the licence was established, so the claim is checkable.  Omitted for
    # a file header, whose evidence is the `notices` below it, and for a
    # NOASSERTION with no licence file to point at.
    if opts.license_path and opts.license_from == "upstream project":
        lic["path"] = opts.license_path
    if opts.license_url:
        lic["url"] = opts.license_url
    notices = extract_notices(text)
    if notices:
        lic["notices"] = notices
    src["license"] = lic

    # A Generic Remote export states no author of its own.
    if opts.repo and relpath:
        authors, dates = git_history(opts.repo, relpath)
        if authors:
            src["authors"] = authors
        if dates:
            src["dates"] = dates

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
            model = name[len(man):].strip(" -/_")
            return man, (model or name)
    return None, (name or None)


def identity(path, opts):
    manufacturer, model = opts.manufacturer, opts.model
    if not (manufacturer and model):
        stem = os.path.basename(path)
        for suffix in (".xml", ".XML"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        # Strip the boilerplate people put in these file names.
        stem = re.sub(r"[-_ ]*\(?\b(cubase|generic|remote|midi|map|mapping)\b\)?",
                      " ", stem, flags=re.I)
        stem = re.sub(r"[-_]+", " ", stem)
        stem = re.sub(r"\s+", " ", stem).strip(" -")
        guess_man, guess_model = split_manufacturer(stem)
        manufacturer = manufacturer or guess_man
        model = model or guess_model
    return manufacturer or "Unknown", model or "Unknown"


# ---------------------------------------------------------------------------
# conversion
# ---------------------------------------------------------------------------

def read_banks(root):
    """ctrl name -> list of (bank name, device, param name, flags)."""
    banks = collections.defaultdict(list)
    for bank in root.iterfind("bank"):
        bname = clean_text(bank.get("name"))
        for entry in bank.iterfind("entry"):
            ctrl = clean_text(entry.get("ctrl"))
            if not ctrl:
                continue
            for value in entry.iterfind("value"):
                try:
                    flags = int((value.findtext("flags") or "0").strip() or 0)
                except ValueError:
                    flags = 0
                banks[ctrl].append((bname, clean_text(value.findtext("device")),
                                    clean_text(value.findtext("name")), flags))
    return banks


def infer_kind(name, mtype, vmax, bank_flags):
    text = name.lower()
    for pat, kind in KIND_HINTS:
        if re.search(pat, text):
            return kind
    if mtype in ("note", "poly_aftertouch"):
        return "button"
    if mtype == "pitchbend":
        return "wheel"
    if mtype == "cc":
        if vmax <= 1:
            return "button"
        if bank_flags & BANK_KNOWN:
            return "button"
    # A plain full-range CC could be a knob, a fader or a button: rule 4.
    return "other"


def make_control(ctrl, banks, counters, used_names, stats, drops, path):
    name = clean_text(ctrl.findtext("name"))
    label = name or "<unnamed>"
    stat = parse_int(ctrl.findtext("stat"), "stat")
    mtype, needs_number = decode_status(stat)
    if mtype is None:
        raise Drop("<stat> %d does not decode to a supported message type" % stat)
    chan = parse_int(ctrl.findtext("chan"), "chan")
    if not 0 <= chan <= 15:
        raise Drop("<chan> %d outside 0..15" % chan)
    number = None
    if needs_number:
        number = parse_int(ctrl.findtext("addr"), "addr")
        if not 0 <= number <= 127:
            raise Drop("<addr> %d outside 0..127" % number)
    flags = parse_int(ctrl.findtext("flags"), "flags")
    if flags & ~CTRL_KNOWN:
        stats["unknown_ctrl_flags"].add(flags & ~CTRL_KNOWN)
    if flags & CTRL_PICKUP:
        stats["pickup"] += 1

    hi = SOURCE_MAX[mtype]
    raw_max = parse_int(ctrl.findtext("max"), "max")
    clamped = False
    if not 0 < raw_max <= hi:
        clamped = True
        vmax = hi
    else:
        vmax = raw_max

    assignments = banks.get(name, [])
    bank_flags = 0
    for _, _, _, f in assignments:
        bank_flags |= f
        if f & ~BANK_KNOWN:
            stats["unknown_bank_flags"].add(f & ~BANK_KNOWN)

    kind = infer_kind(name, mtype, vmax, bank_flags)
    if not name:
        counters[kind] += 1
        pretty = {"other": "Control", "xy": "XY"}.get(kind, kind.capitalize())
        name = "%s %d" % (pretty, counters[kind])
    base, n = name, 1
    while name in used_names:
        n += 1
        name = "%s (%d)" % (base, n)
    used_names.add(name)

    derived_direction = False
    if flags & CTRL_RECEIVE and flags & CTRL_TRANSMIT:
        direction = "both"
    elif flags & CTRL_TRANSMIT:
        direction = "out"
    elif flags & CTRL_RECEIVE:
        direction = "in"
    else:
        # Rule 5's test is the message, and this one is expressible.  The
        # format says to derive an unstated direction from what the source is,
        # and a controller description says what the hardware sends.
        direction = "in"
        derived_direction = True
        stats["derived_direction"] += 1

    message = collections.OrderedDict()
    message["type"] = mtype
    message["channel"] = chan + 1
    if number is not None:
        message["number"] = number

    value = collections.OrderedDict()
    # A Generic Remote export has no field for relative encoders; every control
    # is described by an absolute range, so nothing here is ever "relative".
    value["mode"] = "absolute"
    # The natural range of the message type is omitted; only a <max> that
    # genuinely narrows it is written.  <min> has no column in the dialog at
    # all, so it is always the natural minimum and never appears.
    if vmax != SOURCE_MAX[mtype]:
        value["max"] = vmax
        stats["narrowed_max"] += 1
    if kind in ("button", "pad"):
        if bank_flags & BANK_PUSH_BUTTON:
            value["momentary"] = True
        elif bank_flags & BANK_TOGGLE:
            value["momentary"] = False
    if flags & CTRL_PICKUP:
        # The source states soft takeover about the control; the format carries
        # it, even though acting on it is the host's business.
        value["pickup"] = True

    bits = []
    if assignments:
        seen, shown = set(), []
        for bname, device, pname, _ in assignments:
            key = (device, pname)
            if key in seen:
                continue
            seen.add(key)
            shown.append("%s/%s%s" % (device or "?", pname or "?",
                                      " in bank %s" % bname if bname else ""))
        bits.append("Assigned in Cubase to " + "; ".join(shown))
    if derived_direction:
        bits.append("the export sets neither Receive nor Transmit, so the "
                    "direction is derived rather than stated")
    if clamped:
        bits.append("source <max> was %d, outside the range a %s can carry; "
                    "%d used" % (raw_max, mtype, vmax))

    ctl = collections.OrderedDict()
    ctl["name"] = name
    ctl["kind"] = kind
    # A Generic Remote export has no sections or banks on the hardware side, so
    # there is nothing to put in `group` without inventing it.
    ctl["direction"] = direction
    ctl["message"] = message
    # Cubase transmits feedback on the very same status and address it receives
    # on, so a `feedback` object would only duplicate `message`.
    ctl["value"] = value
    if bits:
        ctl["description"] = "; ".join(bits)
    return ctl


def convert(path, drops, stats, opts):
    with open(path, "rb") as fh:
        root = ET.fromstring(fh.read())
    if root.tag != "remotedescription":
        raise Drop("root element is <%s>, not <remotedescription>" % root.tag)

    banks = read_banks(root)
    counters = collections.Counter()
    used_names = set()
    controls = []
    my_drops = []
    for ctrl in root.iterfind("ctrltable/ctrl"):
        label = clean_text(ctrl.findtext("name")) or "<unnamed>"
        stats["ctrls"] += 1
        try:
            controls.append(make_control(ctrl, banks, counters, used_names,
                                         stats, drops, path))
        except Drop as exc:
            my_drops.append((path, label, str(exc)))
    drops.extend(my_drops)
    if not controls:
        raise Drop("no usable controls")
    stats["named"] += sum(1 for c in controls
                          if not GENERATED_NAME_RE.match(c["name"]))

    manufacturer, model = identity(path, opts)

    table = clean_text(root.find("ctrltable").get("name")) if \
        root.find("ctrltable") is not None else ""
    bank_names = [clean_text(b.get("name")) for b in root.iterfind("bank")]
    bank_names = [b for b in bank_names if b]
    notes = []
    if table:
        notes.append('Control table "%s".' % table)
    if bank_names:
        notes.append("Cubase assignment banks: %s. Banks are Cubase-side "
                     "parameter pages, not hardware, and are not converted."
                     % ", ".join(bank_names))
    notes.append("A Generic Remote export states no direction beyond its "
                 "Receive and Transmit flags; where it sets neither, `in` is "
                 "derived from what the source is -- a description of what the "
                 "hardware sends.")
    if any(c["value"].get("max") is not None for c in controls):
        notes.append("`value.max` appears only where the export's Max Value "
                     "column narrows the range the message type can carry; "
                     "elsewhere the natural range is left unstated.")
    for _p, label, why in my_drops:
        notes.append("Dropped the <ctrl> named \"%s\": %s." % (label, why))
    if opts.notes:
        notes.append(opts.notes)

    doc = collections.OrderedDict()
    doc["format"] = FORMAT
    doc["manufacturer"] = manufacturer
    doc["model"] = model
    if opts.preset_sysex and opts.preset:
        doc["preset"] = collections.OrderedDict(
            [("name", opts.preset), ("sysex", opts.preset_sysex)])
    elif opts.preset_sysex:
        doc["preset"] = collections.OrderedDict([("sysex", opts.preset_sysex)])
    elif opts.preset:
        doc["preset"] = opts.preset
    if opts.requires:
        doc["requires"] = opts.requires
    if opts.description:
        doc["description"] = opts.description
    if opts.match:
        doc["match"] = list(opts.match)
    doc["source"] = build_source(path, opts, notes)
    doc["controls"] = controls
    return doc


def slugify(text):
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    return s or "device"


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="cubase2midimap.py",
        description="Convert Cubase Generic Remote exports (XML) into score "
                    "MIDI device maps (*.midimap.json).",
        epilog="A Generic Remote export names no manufacturer or model; supply "
               "them with --manufacturer/--model, or the file name is used.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", metavar="PATH",
                    help="Generic Remote .xml files, or directories to scan")
    ap.add_argument("-o", "--out-dir", default=".", metavar="DIR",
                    help="where to write the .midimap.json files (default: .)")
    ap.add_argument("--quarantine-dir", metavar="DIR",
                    help="where to write documents whose licence is "
                         "NOASSERTION, which rule 8 says may not be "
                         "redistributed; without it they go to --out-dir and "
                         "the run warns")
    ap.add_argument("--report", metavar="FILE",
                    help="write the drop list and statistics here as JSON")
    ap.add_argument("-q", "--quiet", action="store_true")

    ident = ap.add_argument_group("device identity")
    ident.add_argument("--manufacturer", help="as printed on the hardware")
    ident.add_argument("--model", help="as printed on the hardware")
    ident.add_argument("--preset", metavar="NAME",
                       help="name of the device preset/mode this map assumes")
    ident.add_argument("--preset-sysex", metavar="HEX",
                       help="SysEx that puts the device into that "
                            "configuration, as lowercase hex bytes f0..f7")
    ident.add_argument("--requires", metavar="TEXT",
                       help="a reconfiguration the map depends on that is not "
                            "a selectable preset, in the source's own words")
    ident.add_argument("--description", help="document-level description")
    ident.add_argument("--match", action="append", metavar="SUBSTRING",
                       help="port-name substring to match; repeatable")

    prov = ap.add_argument_group("provenance")
    prov.add_argument("--repo", metavar="DIR",
                      help="git checkout the inputs live in; enables source."
                           "upstream, source.authors and source.dates")
    prov.add_argument("--upstream-project", metavar="NAME")
    prov.add_argument("--upstream-url", metavar="URL")
    prov.add_argument("--upstream-ref", dest="ref", default=None, metavar="REF")
    prov.add_argument("--license-spdx", default="NOASSERTION", metavar="ID",
                      help="SPDX id of the source data (default: NOASSERTION)")
    prov.add_argument("--license-from", default="declared",
                      choices=("upstream project", "file header", "declared"))
    prov.add_argument("--license-path", metavar="PATH",
                      help="repository-relative path of the licence file, for "
                           "--license-from 'upstream project'")
    prov.add_argument("--license-url", metavar="URL",
                      help="where the licence was established, when it is not "
                           "a file in the repository")
    prov.add_argument("--notes", help="extra text for source.notes")
    args = ap.parse_args(argv)

    args.commit = None
    if args.repo:
        head = git_run(args.repo, ["rev-parse", "HEAD"])
        args.commit = head.strip() if head else None
        if args.ref is None:
            ref = git_run(args.repo, ["rev-parse", "--abbrev-ref", "origin/HEAD"])
            if ref and "/" in ref:
                args.ref = ref.strip().split("/", 1)[1]

    paths = []
    for item in args.inputs:
        if os.path.isdir(item):
            for name in os.listdir(item):
                if name.lower().endswith(".xml"):
                    paths.append(os.path.join(item, name))
        else:
            paths.append(item)
    paths.sort()

    os.makedirs(args.out_dir, exist_ok=True)
    if args.quarantine_dir:
        os.makedirs(args.quarantine_dir, exist_ok=True)

    drops = []
    quarantined = []
    stats = collections.Counter()
    stats["unknown_ctrl_flags"] = set()
    stats["unknown_bank_flags"] = set()
    kinds = collections.Counter()
    directions = collections.Counter()
    modes = collections.Counter()
    written, failed = 0, []

    for path in paths:
        try:
            doc = convert(path, drops, stats, args)
        except (Drop, ET.ParseError, OSError) as exc:
            failed.append((path, str(exc)))
            drops.append((path, "<whole file>", str(exc)))
            continue
        for c in doc["controls"]:
            kinds[c["kind"]] += 1
            directions[c["direction"]] += 1
            modes[c["value"]["mode"]] += 1
        stem = os.path.basename(path).rsplit(".", 1)[0]
        # Rule 8: a NOASSERTION document carries no grant, so it never lands in
        # the published set, and a re-run cannot promote one by accident.
        unlicensed = doc["source"]["license"]["spdx"] == "NOASSERTION"
        where = args.out_dir
        if unlicensed:
            quarantined.append(os.path.basename(path))
            if args.quarantine_dir:
                where = args.quarantine_dir
            else:
                print("warning: %s has no licence (NOASSERTION) and is not "
                      "redistributable, but no --quarantine-dir was given"
                      % os.path.basename(path), file=sys.stderr)
        out = os.path.join(where, slugify(stem) + ".midimap.json")
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        written += 1
        if not args.quiet:
            print("%-46s -> %-42s %4d controls%s"
                  % (os.path.basename(path), os.path.basename(out),
                     len(doc["controls"]),
                     "  [quarantined]" if unlicensed else ""))

    total = sum(kinds.values())
    print("\n%d files read, %d written, %d failed" % (len(paths), written, len(failed)))
    print("%d <ctrl> entries -> %d controls" % (stats["ctrls"], total))
    if total:
        print("%d of %d controls (%.1f%%) carry a name taken from the source"
              % (stats["named"], total, 100.0 * stats["named"] / total))
    print("kind:      " + ", ".join("%s=%d" % kv for kv in sorted(kinds.items())))
    print("direction: " + ", ".join("%s=%d" % kv for kv in sorted(directions.items())))
    print("value.mode:" + ", ".join(" %s=%d" % kv for kv in sorted(modes.items())))
    print("%d controls carry value.pickup" % stats["pickup"])
    print("%d controls narrow the message type's range with value.max"
          % stats["narrowed_max"])
    print("%d controls take a derived direction (flags set neither bit)"
          % stats["derived_direction"])
    print("%d documents quarantined as NOASSERTION%s"
          % (len(quarantined),
             (": " + ", ".join(sorted(quarantined))) if quarantined else ""))
    if stats["unknown_ctrl_flags"]:
        print("unknown <ctrl><flags> bits: %s"
              % ", ".join(hex(f) for f in sorted(stats["unknown_ctrl_flags"])))
    if stats["unknown_bank_flags"]:
        print("unknown bank <flags> bits: %s"
              % ", ".join(hex(f) for f in sorted(stats["unknown_bank_flags"])))
    print("%d dropped" % len(drops))
    for path, label, why in drops:
        print("  DROP %s [%s]: %s" % (os.path.basename(path), label, why))

    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            json.dump({
                "files_read": len(paths),
                "files_written": written,
                "ctrl_entries": stats["ctrls"],
                "controls": total,
                "controls_named_from_source": stats["named"],
                "controls_with_pickup": stats["pickup"],
                "controls_with_narrowed_max": stats["narrowed_max"],
                "controls_with_derived_direction": stats["derived_direction"],
                "quarantined": sorted(quarantined),
                "kind": dict(sorted(kinds.items())),
                "direction": dict(sorted(directions.items())),
                "value_mode": dict(sorted(modes.items())),
                "unknown_ctrl_flag_bits": sorted(stats["unknown_ctrl_flags"]),
                "unknown_bank_flag_bits": sorted(stats["unknown_bank_flags"]),
                "drops": [{"file": os.path.basename(p), "control": l,
                           "reason": w} for p, l, w in drops],
            }, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
