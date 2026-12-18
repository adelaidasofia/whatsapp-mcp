#!/usr/bin/env python3
"""Bring chat-export output from a scratch folder back into the vault without losing a message.

usage: export_merge.py <vault_folder> <scratch_folder>

The WhatsApp bridge (`whatsapp-bridge --export-to-vault`) and the iMessage exporter rebuild each
chat file from their own database. A database only holds what it has seen: a re-paired phone or a
restored chat.db starts with recent history, so a chat file already in the vault can hold messages
the new export lacks, while the export holds newer messages the vault file lacks. The export
wrappers therefore write into a scratch copy of the vault folder and run this script to bring the
result back.

For each chat file the exporter wrote this run:

- Its copies in the vault are found by chat identity, not by name: WhatsApp `jid`, `alias_jids`
  and `phone`, iMessage `chat_guid` / `chat_guids`. A vault file counts as a copy only when every
  chat id it declares belongs to the exported chat, so a file that also holds another chat is
  never touched. At the export's own path one shared id is enough: the exporter wrote there
  because the file names this chat, and a fresh database may not know every alias yet.
- The copies are combined into one file: the export, plus every message of a copy that the export
  lacks (history the database never held, or newer lines another exporter wrote). A copy written
  in another time zone is lined up first, so a message both hold is not added twice. Two
  different messages are taken for one only where the files cannot tell them from one message's
  two versions (see combine): the file holding the other is then kept in the moved folder.
- The file goes under the best known name: the export's own name, unless that is a placeholder
  (such as "…"), a bare number or ID, or an "unknown number" label while a copy has a real name,
  or a copy's name is a fuller form of it ("P" never replaces "Pat Example").
- The result is written first; then the other copies are moved, never deleted, into a dated
  folder under "Export merge moved". A failed write leaves every copy where it was.

A file this script cannot read back exactly (an unexpected layout) is never rebuilt from a parse,
and nor is a copy with a note above its first day unless it is the file the result replaces (the
note stays): other copies like that are left where they are, whole, and their messages are
combined into the chat all the same. An export that does not read back exactly is not combined:
it takes its own path unless the file there holds more messages, which then stays while the export
is kept aside.

An exporter writes each day once and in order, from the chat's first message to its last (which the
frontmatter names), as a blank line, the heading, a blank line and the day's first message. So a
line that reads as a day heading but breaks that (a note pasted into a message, or a member's note
above the first day quoting a message with its heading) is text, and the result writes it with a
backslash before it, which Markdown shows as the line itself. A member's file with a day out of
date order reads two ways, and the one that matches the export best is its own. A message
line a read takes as text of another message (in a direct chat, one more than an hour earlier than
the message above it, as under a day heading a member edited or removed by hand) still comes back
as a message when a copy holds it as lines added under the export's text of that message and the
export does not.

Only a file the exporter wrote this run speaks for its chat. The scratch folder starts as a copy of
the vault, so a scratch file that matched the vault when this run started changes nothing, even
after this run moved or renamed the vault file it was copied from.

Runs on the system Python (3.9) with the standard library only.
"""
from __future__ import annotations

import bisect
import codecs
import datetime
import difflib
import errno
import filecmp
import json
import os
import re
import shutil
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

FRONTMATTER = re.compile(r"---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.S)
DAY = re.compile(r"## (\d{4}-\d{2}-\d{2})")
# A day heading a member may have edited by hand: "#" marks, then the date ("## 2026-03-02
# (Monday)", "### 2026-03-02").
HEADING_DATE = re.compile(r"#+[ \t]*(\d{4}-\d{2}-\d{2})")
# A line of a message's text that would read as the file's own layout, as an export or a result is
# written: with a backslash before it (a day heading `## 2026-01-05`, a message line
# `**09:00 AM** ...`, or the same after backslashes already in the text, which get one more). One
# backslash comes off to read the text as it was written (see render_body and the bridge's
# escapeLayoutLines).
ESCAPED_DAY = re.compile(r"^\\(\\*(?:#+[ \t]*[0-9]{4}-[0-9]{2}-[0-9]{2}|\*\*[0-9]{1,2}:[0-9]{2} [AP]M\*\*))", re.M)
MESSAGE = re.compile(r"\*\*([0-9]{1,2}):([0-9]{2}) ([AP]M)\*\* (.*)")
HEADING = re.compile(r"(# (?:WhatsApp|iMessage): ).*")
UNKNOWN_LABEL = re.compile(
    r"(?:Chat with an unknown (?:number|email address)|Group chat|Broadcast)"
    r"(?: \((?:WhatsApp|iMessage)\))?"
    r"(?: [0-9a-f]{6,64})?(?: \(\w+\))?")
# The WhatsApp exporter's label for a group member whose name its database lacks: a short id of
# their account, the same one every time.
MEMBER_ID = re.compile(r"Unknown member [0-9a-f]{6}")
# The iMessage exporter's reply quote, the line before a reply: "> Sender: text".
QUOTE = re.compile(r"> .+?: ")
# The clock-time notes the iMessage exporter appends to a message, in the local time zone.
CLOCK_NOTE = re.compile(r"(?:(?:^| )\[(?:edited|seen) at \d{1,2}:\d{2} [AP]M\])+$", re.M)
# Wider than the gap between the time zones of any two places a person writes from (UTC-5 to
# UTC+13 is 18 hours), narrower than a day: a whole day is never a time zone gap.
ZONE_GAP = 20 * 60
# How a copy's clock can disagree with ours for some of its messages, beyond its time zone gap:
# daylight saving time on one side only (an hour), and an older exporter that took the day from
# UTC and the hour from the local clock (a day, for the hours around midnight), alone or together.
CLOCK_OFFSETS = (60, -60, 1440, -1440, 1500, -1500, 1380, -1380)
# What keeps a value from reading back as itself in YAML when written without quotes.
PLAIN_UNSAFE = re.compile(r"""^[-?:,\[\]{}#&*!|>'"%@`]|: |\s#|:$|^\s|\s$|[\x00-\x1f]""")
YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}
# Characters a YAML reader refuses, or reads as a line break, inside a quoted value.
NEEDS_ESCAPE = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f%s]" % "".join(
    map(chr, (0x2028, 0x2029, 0xFFFE, 0xFFFF))))
# Frontmatter keys each exporter writes, by the type it writes. Any other key is a downstream
# tool's or the member's, and the combined file keeps it.
OWNED_KEYS = {
    "whatsapp-chat": {"type", "contact", "phone", "jid", "alias_jids", "chat_type", "message_count",
                      "first_message", "last_message", "last_message_ts", "last_transcript_ts",
                      "last_sync", "participants_count"},
    "imessage-chat": {"type", "contact", "service", "chat_guid", "chat_guids", "chat_rowid",
                      "chat_rowids", "kind", "message_count", "first_message", "last_message",
                      "last_message_ts", "last_sync", "email", "emails", "phone", "phones",
                      "participants"},
}
EXPORTER_KEYS = set().union(*OWNED_KEYS.values())  # an export of another type
# A frontmatter line that starts an entry: a key at the start of the line, plain or quoted, then
# ":" and a space or the line's end, outside any value an earlier line left open. Any other line
# belongs to the entry above it: an item, a line of a block of text, a value continued on the next
# line.
KEY_LINE = re.compile(r"""(?:[&!]\S*[ \t]+)*(?:"((?:[^"\\]|\\.)*)"|'((?:[^']|'')*)'|((?:[^\s#'"\[\]{},&*!|>%@`?:-]|[?:-](?=\S)).*?))[ \t]*:(?:[ \t]|$)""")
# Where a line's value starts: past the indentation, a list item's "- " and a key with its ":"
# (group 1, empty when the line has neither; the key, from any anchor or tag before it, is group
# "key"), then any anchor or tag.
ANCHORS = re.compile(r"^(?:[&!]\S*(?:[ \t]+|$))*")
VALUE_START = re.compile(r"""[ \t]*((?:-(?:[ \t]+|$))*(?P<key>(?:[&!]\S*[ \t]+)*(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|(?:[^\s#'"\[\]{},&*!|>%@`?:-]|[?:-](?=\S)).*?)[ \t]*:(?:[ \t]+|$))?)(?:[&!]\S*[ \t]+)*""")


# --- frontmatter and identity ---------------------------------------------------------------

def read_frontmatter(path: Path):
    """The frontmatter block of a markdown file, or None when it has none."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:  # without a byte-order mark
            head = fh.read(262144)
    except OSError:
        return None
    m = FRONTMATTER.match(head)
    return m.group(1) if m else None


def _scalar(v: str) -> str:
    """A YAML scalar's value: quotes removed, escapes undone."""
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        out = _unescape(v[1:-1])
        if out is not None:
            return out
        return v[1:-1].replace(BACKSLASH + '"', '"')  # the bridge escapes only the quote
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    return v


BACKSLASH = chr(92)
YAML_ESCAPES = {"0": chr(0), "a": chr(7), "b": chr(8), "t": chr(9), chr(9): chr(9), "n": chr(10),
                "v": chr(11), "f": chr(12), "r": chr(13), "e": chr(27), " ": " ", '"': '"', "/": "/",
                BACKSLASH: BACKSLASH, "N": chr(0x85), "_": chr(0xA0), "L": chr(0x2028),
                "P": chr(0x2029)}
HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}
HEX_DIGITS = set("0123456789abcdefABCDEF")


def _unescape(s: str):
    """The text of a double-quoted YAML string, its escapes undone (YAML's set, of which JSON's is
    a part), or None when it holds one YAML does not know."""
    out, i = [], 0
    while i < len(s):
        if s[i] != BACKSLASH:
            out.append(s[i])
            i += 1
            continue
        e = s[i + 1:i + 2]
        if e in HEX_ESCAPES:
            digits = s[i + 2:i + 2 + HEX_ESCAPES[e]]
            if len(digits) != HEX_ESCAPES[e] or not set(digits) <= HEX_DIGITS:
                return None
            out.append(chr(int(digits, 16)))
            i += 2 + len(digits)
        elif e in YAML_ESCAPES:
            out.append(YAML_ESCAPES[e])
            i += 2
        else:
            return None
    try:  # a JSON writer spells an emoji as two escaped halves
        return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16")
    except UnicodeError:
        return None


def yaml_scalar(value: str, style: str) -> str:
    """value as a YAML scalar in a line's quote style (' or " or none), quoted when it must be:
    plain only when it starts with a letter (never read back as a number, a date or null), double
    quotes with escapes when it holds a character YAML cannot hold as it is."""
    if NEEDS_ESCAPE.search(value):
        style = '"'
    if style == '"':
        out = json.dumps(value, ensure_ascii=False)
        return NEEDS_ESCAPE.sub(lambda m: chr(92) + "u%04x" % ord(m.group()), out)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and not style:
        return value  # a date, written as the exporter writes it
    if (style == "'" or not value or not value[0].isalpha() or PLAIN_UNSAFE.search(value)
            or value.lower() in YAML_WORDS):
        return "'" + value.replace("'", "''") + "'"
    return value


def parse_fields(fm: str) -> dict:
    """Top-level scalar and list fields of a simple YAML frontmatter block, each read from its own
    entry (see _chunks), never from a line inside another entry's value. Only a newline ends a
    line: a name may hold another line break character (U+2028, U+0085)."""
    out: dict = {}
    for key, part in _chunks(fm.split("\n")):
        m = re.match(r"([A-Za-z_][\w-]*):\s*(.*)$", part[0]) if key is not None else None
        if not m:
            continue
        val = m.group(2).strip()
        if val == "":
            items = (re.match(r"\s*-\s+(.*)$", line) for line in part[1:])
            out[key] = [_scalar(i.group(1)) for i in items if i]
        elif val.startswith("["):
            try:
                out[key] = [str(x) for x in json.loads(val)]
            except ValueError:
                out[key] = [_scalar(x) for x in val.strip("[]").split(",") if x.strip()]
        else:
            out[key] = _scalar(val)
    return out


def identity_from_fields(f: dict):
    """(type, chat ids, phone id) for an exporter-owned chat file, else None.

    The chat ids are what the file says it holds (WhatsApp `jid` + `alias_jids`, iMessage
    `chat_guid` / `chat_guids`). The phone id is the phone-number JID a WhatsApp `phone` names:
    it lets a copy keyed by the number meet a copy keyed by the LID.
    """
    ftype = f.get("type")
    if ftype == "whatsapp-chat":
        names = ("jid", "alias_jids")
    elif ftype == "imessage-chat":
        names = ("chat_guid", "chat_guids")
    else:
        return None
    ids = set()
    for name in names:
        v = f.get(name)
        if isinstance(v, str) and v:
            ids.add(v)
        elif isinstance(v, list):
            ids |= {x for x in v if x}
    phone = None
    if ftype == "whatsapp-chat" and isinstance(f.get("phone"), str):
        digits = re.sub(r"\D", "", f["phone"])
        if digits:
            phone = digits + "@s.whatsapp.net"
    if not ids and not phone:
        return None
    return (ftype, frozenset(ids), phone)


def chat_identity(path: Path):
    fm = read_frontmatter(path)
    return identity_from_fields(parse_fields(fm)) if fm is not None else None


def copy_strength(vault_ident, incoming_ident) -> int:
    """How surely a vault file is a copy of the incoming chat: 2 when its chat ids all belong to
    the incoming chat's ids, 1 when they do only once its phone is counted (or it has only a
    phone and that phone is the incoming chat's), 0 when it is not a copy.

    A file keyed only by chat ids the incoming chat does not have is another chat, even when one
    of them is the incoming chat's phone number: the WhatsApp bridge exports a person's LID chat
    and phone-number chat as two chats, each in its own file, until their database links the two
    (then one export names both ids and claims both files), and a number can pass to someone
    else."""
    vtype, vids, vphone = vault_ident
    itype, iids, iphone = incoming_ident
    if vtype != itype:
        return 0
    if vids:
        if vids <= iids:
            return 2
        if iphone and vids & iids and vids <= iids | {iphone}:
            return 1
        return 0
    return 1 if vphone and (vphone in iids or vphone == iphone) else 0


def shares_id(vault_ident, incoming_ident) -> bool:
    """Both name at least one chat id or phone in common."""
    vtype, vids, vphone = vault_ident
    itype, iids, iphone = incoming_ident
    return vtype == itype and bool(((vids | {vphone}) & (iids | {iphone})) - {None})


# --- names ----------------------------------------------------------------------------------

def is_bare_identifier(stem: str) -> bool:
    """A file name that is only a phone number, email, JID or chat id (tickets#6939)."""
    s = stem.strip()
    if not s or "@" in s or re.fullmatch(r"chat\d+", s):
        return True
    return bool(re.fullmatch(r"[\d+\s\-().]+", s)) and any(c.isdigit() for c in s)


def is_real_name(name: str) -> bool:
    """A name a person can be found by: not a placeholder such as "…" (no letter or digit at
    all), not a bare number or ID, and not an exporter's "unknown number" label."""
    s = unicodedata.normalize("NFC", name or "").strip()
    if not s or s == "Unknown" or is_bare_identifier(s) or UNKNOWN_LABEL.fullmatch(s):
        return False
    return any(unicodedata.category(c)[0] in "LN" for c in s)


def fold_name(name: str) -> str:
    return unicodedata.normalize("NFC", name or "").strip().casefold()


def name_words(name: str) -> list:
    """A name's words without accents, case or punctuation: "Inés E." is ["ines", "e"]."""
    s = unicodedata.normalize("NFKD", name or "")
    return re.findall(r"[^\W_]+", "".join(c for c in s if not unicodedata.combining(c)).casefold())


def fuller_name(theirs: str, mine: str) -> bool:
    """theirs is a fuller form of mine: each word of mine starts the same word of theirs ("Pat E."
    and "Pat Example", "Ines" and "Inés Ejemplo"), and theirs says more."""
    a, b = name_words(theirs), name_words(mine)
    return bool(b) and len(a) >= len(b) and a != b and all(x.startswith(y) for x, y in zip(a, b))


def numbered_from(stem: str):
    """The name a file name holds before a number an exporter added to tell a chat apart, else
    None: "Pat Example" for "Pat Example (+15555550123)". The WhatsApp bridge adds the phone
    number, or the chat's id ("(15555550123@s.whatsapp.net)"); a chat type ("(group)") is no
    number."""
    m = re.fullmatch(r"(.*\S) \((\+?\d+(?:@[\w.-]+)?)\)", unicodedata.normalize("NFC", stem or "").strip())
    return m.group(1) if m else None


# --- chat body ------------------------------------------------------------------------------

def _minute(hh: str, mm: str, ampm: str) -> int:
    return (int(hh) % 12 + (12 if ampm == "PM" else 0)) * 60 + int(mm)


def _clock(minute: int) -> str:
    h = minute // 60
    return "%02d:%02d %s" % (h % 12 or 12, minute % 60, "AM" if h < 12 else "PM")


def valid_date(text: str):
    """text as a date, YYYY-MM-DD, when it is one, else None."""
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def message_line(line: str):
    """(minute, sender, separator, text) of a line the exporters write for a message, else None.
    They write a two-digit hour from 01 to 12 and a sender, so a line that only looks like one (an
    agenda's `**9:00 AM** Registro`, pasted into a message) is text."""
    m = MESSAGE.fullmatch(line)
    if not m or len(m.group(1)) != 2 or not 1 <= int(m.group(1)) <= 12 or int(m.group(2)) > 59:
        return None
    sender, sep, text = m.group(4).partition(": ")
    if not sep and m.group(4).endswith(":"):
        sender, sep = m.group(4)[:-1], ":"
    return (_minute(m.group(1), m.group(2), m.group(3)), sender, sep, text) if sep else None


def out_of_order(ml, msg, ordered: bool) -> bool:
    """A message line that is text of the message above it. The exporters list each day's messages
    in time order, so in a direct chat (`ordered`) a line more than an hour earlier than the
    message above it is text: an agenda's `**10:00 AM** Panel: ...` pasted into an evening
    message. The hour is a clock turned back for daylight saving. A group chat's file that an
    older merge wrote, and a direct chat's from the old exporter, are not in time order, so there
    the time tells nothing."""
    return ordered and msg is not None and ml[0] < msg[0] - 60


def day_starts(lines: list, bounds=None, quotes: bool = False, loose: bool = False,
               every: bool = False, notes: bool = True) -> set:
    """The `## YYYY-MM-DD` lines that start a day.

    An exporter writes a day as a blank line, its heading, a blank line and the day's first message
    line (in an iMessage file the quote of the message a reply answers can come right before it),
    each day once and in order, from the chat's first message to its last, which its frontmatter
    names (`bounds`: first_message and last_message, when it gives both). So a dated line starts a
    day only in that layout, with a date in that range, and as part of the longest run of such
    lines in date order; where two runs are as long, the earlier line, except above the first day,
    where a dated line gives way to a later one with its date when each message line from it up to
    that later one has a message line at its time, of its side (the member's own or another
    sender's) and alike its text (see alike: the same text, one holding the other, or most of it
    the same) in the day from that later one on with the date of the dated line above it, up to
    the next dated line in that layout: a member's note quoting the chat's days with their
    headings, also once a quoted message's text changed (its sender's edit, a transcript, the merge
    naming its sender) or words were added to the quote. A first day pasting its own heading holds
    the pasting message, which the lines under the pasted heading do not, unless the same side sent
    a message alike it that minute (a message sent twice); `notes` False: an exporter's file, which
    has no such note. Any other dated line is text (a line of a pasted note).

    `every`: every dated line in that layout and range starts a day, in any order (a member's file
    whose days were moved by hand), except a note's above the first day and one whose date starts a
    day already (moving days by hand repeats no date). `loose`, for a file that
    does not read back exactly: also a dated line whose next line that is not blank is a message
    line (a blank line a member took out around a heading), when its date falls between the days
    around it.
    """
    first, last = bounds or (None, None)
    said = {}  # the texts of each quoted day's message lines, by time and side, read once

    def quoting(i: int, j: int) -> bool:  # see above: the lines from line i up to line j quote days
        days = {}  # each date's first dated line in that layout from line j on, and the next one
        for k, (n, date) in enumerate(exact):
            if n >= j:
                days.setdefault(date, (n, ends[k]))
        date = None
        for line in lines[i:j]:
            d = DAY.fullmatch(line)
            if d:
                date = valid_date(d.group(1))
                continue
            q = message_line(line)
            if q is None:
                continue
            span = days.get(date)
            if span is None:
                return False
            if span not in said:
                said[span] = defaultdict(list)
                for m in map(message_line, lines[span[0] + 1:span[1]]):
                    if m is not None:
                        said[span][(m[0], m[1] == "You")].append(match_text(m[3]))
            text = match_text(q[3])
            if not any(alike(x, text) for x in said[span].get((q[0], q[1] == "You"), ())):
                return False
        return True

    def opens(i: int, exact: bool) -> bool:
        j = i + 1
        if exact:
            if (i > 0 and lines[i - 1] != "") or j >= len(lines) or lines[j] != "":
                return False
            j += 1
        else:
            while j < len(lines) and not lines[j].strip():
                j += 1
        if quotes and j < len(lines) and QUOTE.match(lines[j]):
            j += 1
        return j < len(lines) and message_line(lines[j]) is not None

    dated = []
    for i, line in enumerate(lines):
        d = DAY.fullmatch(line)
        date = valid_date(d.group(1)) if d else None
        if date and (first is None or first <= date <= last):
            dated.append((i, date))
    exact = [(i, date) for i, date in dated if opens(i, True)]
    # The most dated lines in date order from each one on, found from the last one back: runs[n] is
    # the latest date that starts an ordered run of n + 1 of the lines after it, negated so it rises.
    longest, runs = [0] * len(exact), []
    for k in range(len(exact) - 1, -1, -1):
        key = -datetime.date.fromisoformat(exact[k][1]).toordinal()
        n = bisect.bisect_left(runs, key)  # the runs whose latest start is later than this date
        longest[k] = n + 1
        if n == len(runs):
            runs.append(key)
        else:
            runs[n] = key
    ends = [i for i, _ in exact[1:]] + [len(lines)]  # each dated line's next one in that layout
    starts, quoted, prev, left = {}, set(), "", max(longest, default=0)
    for k, (i, date) in enumerate(exact):
        if date > prev and longest[k] == left:
            if notes and not starts and any(exact[j][1] == date and longest[j] == left
                                            and quoting(i, exact[j][0]) for j in range(k + 1, len(exact))):
                quoted.add(i)  # above the first day: a note quoting a message with its heading
                continue
            starts[i] = prev = date
            left -= 1
    if every:
        seen = set(starts.values())  # each day once: a heading whose date starts a day already is text
        for i, date in exact:
            if i not in quoted and date not in seen:
                starts[i] = date
                seen.add(date)
    if loose:
        prev = ""
        for i, date in dated:
            if i in starts:
                prev = date
            elif not opens(i, True) and opens(i, False):
                after = [d for j, d in starts.items() if j > i]  # the days in the layout after it
                if date > prev and (not after or date < min(after)):
                    starts[i] = prev = date
    return set(starts)


def parse_body(body: str, quotes: bool = False, ordered: bool = False, export: bool = False,
               bounds=None):
    """(lines before the first day, [(date, [message, ...])], ends with a blank line) or None.

    The exporters write `## YYYY-MM-DD`, a blank line, then one `**HH:MM AM** Sender: text` per
    message (text may run over several lines), and a blank line between days. A message with no
    text may end at its colon (`**HH:MM AM** Sender:`); a line that only looks like a message
    line is text (see message_line and out_of_order), and so is a dated line that does not start a
    day (see day_starts). The iMessage exporter (`quotes`) writes
    the quote of the message a reply answers as one `> Sender: text` line right before the reply,
    so that line belongs to the reply, not to the message above it; lines a day's first message follows
    are its own in any file. A message is [minute of the day, sender, [text lines], [lines
    before it], separator].

    A member's file in which a dated line opens a day in another layout (a blank line taken out
    around a heading), or out of date order (a day moved by hand), does not read back exactly:
    None, and read_days reads it. `export`: the file an exporter wrote this run, whose days are all
    in its own layout and order, so there such a line is text (a pasted note).
    """
    pre: list = []
    days: list = []
    cur = None
    msg = None
    lead: list = []

    def end_day() -> bool:
        # The blank line that closes a day belongs to the layout, not to its last message.
        if msg is not None and len(msg[2]) > 1 and msg[2][-1] == "":
            msg[2].pop()
            return True
        return False

    lines = body.split("\n")
    starts = day_starts(lines, bounds, quotes, notes=not export)
    if not starts and any(DAY.fullmatch(line) for line in lines):
        return None  # dated lines and no day that holds a message: no read finds one (see read_days)
    if not export and (day_starts(lines, bounds, quotes, loose=True) != starts
                       or day_starts(lines, bounds, quotes, every=True) != starts):
        return None
    for i, line in enumerate(lines):
        if i in starts:
            if cur is not None and not end_day():
                return None
            msg = None
            cur = []
            days.append((line[3:], cur))
            continue
        ml = message_line(line) if cur is not None else None
        if ml and not out_of_order(ml, msg, ordered):
            minute, sender, sep, text = ml
            if quotes and msg is not None and len(msg[2]) > 1 and QUOTE.match(msg[2][-1]):
                lead = [msg[2].pop()]
            msg = [minute, sender, [text], lead, sep]
            lead = []
            cur.append(msg)
            continue
        if cur is None:
            pre.append(line)
        elif msg is not None:
            msg[2].append(line)
        elif line.strip() or lead:
            lead.append(line)  # the blank line under a day heading is the layout's
    if lead:
        return None  # lines after the last message heading that no message follows
    final = end_day() if cur is not None else False
    return pre, days, final


def read_days(body: str, ordered: bool = False, quotes: bool = False, bounds=None,
              every: bool = False):
    """(lines before the first day, [(date, [message, ...])]) read without the layout's blank lines
    (see day_starts, `loose`; `every`, with its days in any order), or None when no day holds a
    message: what a file that does not read
    back exactly holds, to combine into another file, never to rebuild it from. Every line is kept:
    the lines before the first day as written, a line that reads like a message too (a note may
    quote one), and the lines between a day's heading and its first message (a reply's quote) with
    that message."""
    pre: list = []
    days: dict = {}
    date = msg = None
    lead: list = []
    lines = body.split("\n")
    starts = day_starts(lines, bounds, quotes, loose=True, every=every)
    for i, line in enumerate(lines):
        if i in starts:
            date, msg = line[3:], None
            continue
        ml = message_line(line) if date else None
        if ml and not out_of_order(ml, msg, ordered):
            minute, sender, sep, text = ml
            msg = [minute, sender, [text], lead, sep]
            lead = []
            days.setdefault(date, []).append(msg)
            continue
        if date is None:
            pre.append(line)
        elif msg is not None:
            msg[2].append(line)
        elif line.strip() or lead:
            lead.append(line)
    if not days:
        return None
    for msgs in days.values():
        for msg in msgs:
            while len(msg[2]) > 1 and not msg[2][-1].strip():
                msg[2].pop()  # the blank line that closes a day
        msgs.sort(key=lambda m: m[0])
    return pre, sorted(days.items())


def render_body(pre: list, days: list, final: bool, escape: bool = False) -> str:
    """The body of a chat file. `escape`, for a result this script writes: a line of a message that
    reads as a day heading (a pasted note's `## YYYY-MM-DD`, text in an export, see parse_body)
    gets a backslash before it, which Markdown shows as the line itself, so the file reads back
    with that line in its message (see ESCAPED_DAY)."""
    def lines(text):
        return ["\\" + x if escape and DAY.fullmatch(x) else x for x in text]

    out = list(pre)
    for i, (date, msgs) in enumerate(days):
        out += ["## " + date, ""]
        for minute, sender, text, lead, sep in msgs:
            out.extend(lines(lead))
            out.append("**%s** %s%s%s" % (_clock(minute), sender, sep, text[0]))
            out.extend(lines(text[1:]))
        if i < len(days) - 1 or final:
            out.append("")
    return "\n".join(out)


def _legacy_line(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


class ChatFile:
    """A chat file read for merging. `layout` is its parsed body, or None when the body does not
    read back exactly (such a file is never rebuilt from a parse)."""

    def __init__(self, path: Path, text: str, exact: bool = True, export: bool = False):
        self.path = path
        self.text = text
        m = FRONTMATTER.match(text)
        self.fm = m.group(1) if m else None
        self.fields = parse_fields(self.fm) if m else {}
        self.identity = identity_from_fields(self.fields)
        self.layout = None
        self.other = None  # the same with its days in any order (see read_days, `every`)
        self.loose = None  # (lines before the first day, days) of a body that does not read back
        if m:
            body = text[m.end():]
            ordered = self.direct()
            quotes = self.fields.get("type") == "imessage-chat"
            bounds = self.bounds()
            layout = parse_body(body, quotes, ordered, export, bounds) if exact else None
            if layout is not None and render_body(*layout) == body:
                self.layout = layout
            else:
                self.loose = read_days(body, ordered, quotes, bounds)  # a file that is not UTF-8 too
                # With a day out of date order, it reads another way too (see Run.chat).
                other = read_days(body, ordered, quotes, bounds, every=True)
                self.other = other if other != self.loose else None

    @property
    def days(self):
        """Its days to combine from: the layout's, else what a lenient read finds, else None."""
        if self.layout is not None:
            return self.layout[1]
        return self.loose[1] if self.loose else None

    @property
    def pre(self):
        """Its lines before the first day, kept as they are; None when no read finds a message."""
        if self.layout is not None:
            return self.layout[0]
        return self.loose[0] if self.loose else None

    @classmethod
    def read(cls, path: Path, export: bool = False):
        """The file at path, or None when it cannot be read. `export`: a file an exporter wrote
        this run (see parse_body)."""
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if data.startswith(codecs.BOM_UTF8):
            data = data[len(codecs.BOM_UTF8):]  # a byte-order mark some editors add, like "\r\n"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            # Saved by another program in an older encoding: each line that is not UTF-8 is read
            # as Windows-1252, the usual one, so its accented messages still match the export's.
            text = "\n".join(_legacy_line(line) for line in data.split(b"\n"))
            return cls(path, text.replace("\r\n", "\n"), exact=False)
        return cls(path, text.replace("\r\n", "\n"), export=export)  # Windows line endings too

    def bounds(self):
        """(first_message, last_message): the chat's first and last day as its exporter wrote them,
        when the frontmatter gives both as dates (see day_starts); else None."""
        first, last = (self.fields.get(k) for k in ("first_message", "last_message"))
        if all(isinstance(v, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v) and valid_date(v)
               for v in (first, last)) and first <= last:
            return first, last
        return None

    def number(self, key: str) -> int:
        """A whole number the frontmatter gives for key, or -1."""
        v = self.fields.get(key)
        return int(v) if isinstance(v, str) and re.fullmatch(r"[0-9]+", v) else -1

    def count(self) -> int:
        return self.number("message_count")

    def last_ts(self) -> int:
        return max(self.number("last_message_ts"), 0)

    def recency(self) -> tuple:
        """What orders copies newest first: the last message, then the day the copy was exported
        and its newest transcript (a decode, a transcript or an edit never moves the last
        message)."""
        day = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", str(self.fields.get("last_sync", "")))
        return (self.last_ts(), int("".join(day.groups())) if day else 0,
                max(self.number("last_transcript_ts"), 0))

    def plain_pre(self) -> bool:
        """Before its first day only blank lines and the heading: combining it into another file
        drops nothing."""
        return self.layout is not None and all(
            not line.strip() or HEADING.fullmatch(line) for line in self.layout[0])

    def heads_twice(self) -> bool:
        """Its first day's heading is also a line of a message of that day: a first day pasting its
        own heading, or a member's note above the first day quoting it that the read took as that
        day (see day_starts), its quote now a message. Replacing it keeps a copy, so the note as
        written is never lost; the result writes such a line with a backslash, so once."""
        if self.layout is None or not self.layout[1]:
            return False
        date, msgs = self.layout[1][0]
        return any("## " + date in m[2][1:] + m[3] for m in msgs)

    def direct(self) -> bool:
        """A chat with one other person, read in time order. The old WhatsApp exporter's files
        (whatsapp_chat_kind, no chat_type) are not: it listed a day's messages out of time order,
        so there the time tells nothing (see out_of_order)."""
        return (self.fields.get("chat_type") or self.fields.get("kind")) == "direct"

    def display(self) -> str:
        """The name this file shows for the chat: its contact field when real, else its file name."""
        contact = self.fields.get("contact")
        if isinstance(contact, str) and is_real_name(contact):
            return contact
        return self.path.stem


# --- combining copies -----------------------------------------------------------------------

def match_text(text: str) -> str:
    """A message's text as two exporters agree on it: without the iMessage clock-time notes (a
    copy written in another time zone shows other times), invisible characters dropped, spacing
    evened out."""
    text = ESCAPED_DAY.sub(r"\1", CLOCK_NOTE.sub("", text))
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc"))
    return " ".join(text.split())


def timeline(days: list, direct: bool) -> list:
    """Each message as (absolute minute, sender side, text to match, message). In a direct chat
    every sender but "You" is the other person, whatever label an older export gave them."""
    out = []
    for date, msgs in days:
        base = datetime.date.fromisoformat(date).toordinal() * 1440
        for m in msgs:
            side = "You" if m[1] == "You" else ("them" if direct else m[1])
            out.append((base + m[0], side, match_text("\n".join(m[2])), m))
    return out


def time_shift(ours: list, theirs: list) -> int:
    """Minutes to add to a copy's clock times so they line up with ours.

    Exporters write local clock times, so a copy written in another time zone shows the same
    message at another hour. Messages both hold (same side, same text, at most three times on each
    side) vote for the gap between their times; a gap other than 0 needs at least two votes and
    more than 0 has, and is never a whole day (see ZONE_GAP).
    """
    mine = defaultdict(list)
    for t, side, text, _ in ours:
        mine[(side, text)].append(t)
    theirs_by = defaultdict(list)
    for t, side, text, _ in theirs:
        theirs_by[(side, text)].append(t)
    votes: Counter = Counter()
    for key, their_times in theirs_by.items():
        my_times = mine.get(key)
        if not my_times or len(my_times) > 3 or len(their_times) > 3:
            continue  # a common short reply ("ok") says nothing about the gap
        for gap in (a - b for a in my_times for b in their_times):
            if abs(gap) <= ZONE_GAP and gap % 15 == 0:
                votes[gap] += 1  # each pair of messages that lines up at this gap
    if not votes:
        return 0
    best = max(votes, key=lambda g: (votes[g], g == 0, -abs(g)))
    if best != 0 and (votes[best] < 2 or votes[best] <= votes.get(0, 0)):
        return 0
    return best


def missing_from(ours: list, theirs: list, shift: int) -> list:
    """The copy's messages we do not hold (see compare)."""
    return compare(ours, theirs, shift)[0]


def compare(ours: list, theirs: list, shift: int, used: list = None, beside: list = None,
            guessed: list = None) -> tuple:
    """(the copy's messages we do not hold, [(our message, the copy's)] for the ones paired by minute
    rather than by text). A message we hold may have been written again (cleaned, edited, a
    transcript or note added), or by a clock an hour or a day off the rest of the copy's
    (CLOCK_OFFSETS). In order, a message is ours when we hold one with: the same minute, side and
    text; the same minute and text, both the member's own or both another sender's (a group member
    under another name); either of those at an hour or a day off, once the copy shares
    messages with us at its own gap and that offset shows on two different lines on two different
    days, or on three lines of 12 or more characters that each copy holds once (a clock that
    disagrees does so all season, a line that repeats by chance does not); the same minute and
    side and the most alike text, first at the copy's own gap, then at each offset shown. In a
    group, a member one copy labels by name and the other by the exporter's id for a member it has
    no name for (MEMBER_ID) is one side once the lines paired by text show it: more of the copy's
    lines under that label pair across those two labels than under their own, and none with a third.
    A line that only repeats at another time, or only shares a minute and sender, is kept (two
    messages whose texts pair are read as one: the files cannot tell them from one message's two
    versions, and the file holding the other is kept, see other_version). used: which of our lines
    a pairing took, shared with a later
    comparison (see combine). beside, if given, gets our lines sent the same minute by the same side
    as a copy's line left unpaired (other than a marker), as the last step compares them. guessed,
    if given, gets each pair of lines read as one message across two sender labels: a guess (two
    members may send the same words in one minute), so the file the result replaces is kept."""
    used = [False] * len(ours) if used is None else used
    left = list(range(len(theirs)))
    pairs: list = []
    at = {}  # each of the copy's lines paired so far -> the clock offset it paired at
    partner = {}  # each of the copy's lines paired by text -> the line of ours it paired with

    def exact(key, offset=0):
        nonlocal left
        index = defaultdict(list)
        for i, (t, side, text, _) in enumerate(ours):
            if not used[i]:
                index[key(t, side, text)].append(i)
        rest = []
        for j in left:
            t, side, text, _ = theirs[j]
            hit = index.get(key(t + shift + offset, side, text))
            if hit:
                partner[j] = hit.pop(0)
                used[partner[j]] = True
                at[j] = offset
            else:
                rest.append(j)
        left = rest

    def clock_offsets() -> list:
        if not any(used):
            return []  # a copy that shares nothing with ours shows no offset, only repeated lines
        free = {(t, side, text) for i, (t, side, text, _) in enumerate(ours) if not used[i]}
        held_ours = Counter((side, text) for _, side, text, _ in ours)
        held_theirs = Counter((side, text) for _, side, text, _ in theirs)
        lines, days = defaultdict(set), defaultdict(set)  # offset -> the lines and days showing it
        for j in left:
            t, side, text, _ = theirs[j]
            for offset in CLOCK_OFFSETS:
                if (t + shift + offset, side, text) in free:
                    lines[offset].add((side, text))
                    days[offset].add(t // 1440)

        def shown(o) -> bool:
            unique = [k for k in lines[o]
                      if len(k[1]) >= 12 and held_ours[k] == 1 and held_theirs[k] == 1]
            return (len(lines[o]) >= 2 and len(days[o]) >= 2) or len(unique) >= 3

        ranked = sorted(lines, key=lambda o: (-len(lines[o]), CLOCK_OFFSETS.index(o)))
        return [o for o in ranked if shown(o)]

    def same_minute(tries, markers=False):
        """Pairs each of the copy's lines left with the most alike line of ours sent the same
        minute by the same side, trying in turn each clock offset tries(j) gives."""
        nonlocal left
        index = defaultdict(list)
        for i, (t, side, text, _) in enumerate(ours):
            if not used[i]:
                index[(t, side)].append(i)
        rest = []
        for j in left:
            t, side, text, m = theirs[j]
            hit = None
            for offset in tries(j):
                for s in (side, alias[side]) if side in alias else (side,):  # its own label first
                    scored = [(likeness(ours[i][3], m, markers), i)
                              for i in index.get((t + shift + offset, s), ()) if not used[i]]
                    scored = [(score, i) for score, i in scored if score > 0]
                    if scored:
                        hit = max(scored, key=lambda p: (p[0], -p[1]))[1]  # the most alike, then the first
                        break
                if hit is not None:
                    used[hit] = True
                    at[j] = offset
                    pairs.append((ours[hit][3], m))
                    break
            else:
                rest.append(j)
        left = rest

    exact(lambda t, s, x: (t, s, x))
    exact(lambda t, s, x: (t, x, s == "You"))
    offsets = clock_offsets()
    for offset in offsets:
        exact(lambda t, s, x: (t, s, x), offset)
        exact(lambda t, s, x: (t, x, s == "You"), offset)
    # In a group, the same text in the same minute under two labels (two names, a name and the
    # exporter's id for a member, two ids) is one member under two labels only when the copy's label
    # pairs with that other label more than with any third (and that label with it), on two lines
    # or more or on one line of 20 or more characters that each copy holds once. A short
    # coincidence stays two messages: two members may send the same words that minute ("Happy
    # birthday!"). Even a pairing shown is a guess, so its pairs go to guessed and the file the
    # result replaces is kept.
    cross = Counter((theirs[j][1], ours[i][1]) for j, i in partner.items()
                    if theirs[j][1] != ours[i][1])

    def best(x, y) -> bool:
        """No label pairs with x or y more than they pair with each other (a member the export
        shows under two ids, on as many lines under each, pairs with both)."""
        return all(n <= cross[(x, y)] for (a, b), n in cross.items()
                   if (a == x) != (b == y) and (a == x or b == y))
    held_ours = Counter(text for _, _, text, _ in ours)
    held_theirs = Counter(text for _, _, text, _ in theirs)
    proof = {(theirs[j][1], ours[i][1]) for j, i in partner.items()
             if len(theirs[j][2]) >= 20 and held_ours[theirs[j][2]] == 1
             and held_theirs[theirs[j][2]] == 1}
    for j, i in list(partner.items()):
        x, y = theirs[j][1], ours[i][1]
        if x == y:
            continue
        if (cross[(x, y)] >= 2 or (x, y) in proof) and best(x, y):
            if guessed is not None:
                guessed.append((ours[i][3], theirs[j][3]))
            continue
        del partner[j], at[j]
        used[i] = False
        left.append(j)
    left.sort()
    across = defaultdict(Counter)  # the copy's label -> the labels of ours its lines paired with
    back = defaultdict(Counter)  # our label -> the copy's labels its lines paired with
    for j, i in partner.items():
        across[theirs[j][1]][ours[i][1]] += 1
        back[ours[i][1]][theirs[j][1]] += 1
    alias = {}
    for side, got in across.items():
        others = [s for s in got if s != side]
        if len(others) != 1 or bool(MEMBER_ID.fullmatch(side)) == bool(MEMBER_ID.fullmatch(others[0])):
            continue
        # More of its lines pair across than with itself; or ours holds that member under both
        # labels (the bridge stores a sender's name with each message, so history records stored
        # without a push name carry the id) and our lines under the other one pair with no other
        # label of the copy, on two lines or more.
        if got[others[0]] > got[side] or (got[others[0]] >= 2 and set(back[others[0]]) <= {side, others[0]}):
            alias[side] = others[0]
    for offset in [0] + offsets:
        same_minute(lambda j, o=offset: (o,))
    # A copy's marker is like any line of ours (see likeness), so markers pair last, with what the
    # copy's other lines leave at every offset, each first at the offset most of its day's lines
    # paired at: a clock that disagrees does so all day.
    day = defaultdict(Counter)
    for j, offset in at.items():
        day[theirs[j][0] // 1440][offset] += 1
    same_minute(lambda j: sorted([0] + offsets, key=lambda o: -day[theirs[j][0] // 1440][o])
                if marker_line(theirs[j][3]) else (), markers=True)
    if beside is not None:
        index = defaultdict(list)
        for i, (t, side, _, _) in enumerate(ours):
            index[(t, side)].append(i)
        for j in left:
            t, side, _, m = theirs[j]
            if not marker_line(m):
                beside += [i for o in [0] + offsets
                           for s in ((side, alias[side]) if side in alias else (side,))
                           for i in index.get((t + shift + o, s), ())]
    return [theirs[j] for j in left], pairs


def _text(message) -> str:
    return match_text("\n".join(message[2]))


def likeness(a, b, markers=True) -> float:
    """How alike two messages sent the same minute by the same side are, a ours and b the copy's:
    0 when they are two messages. One whose first line is the other's whole text, with lines added
    under it, is the same message too (a note written under it). The copy's marker for a message
    the bridge could not read (see marker_line), even with a note under it, is any message of
    ours, the least alike, once markers may pair: the bridge turns that marker into the message
    once it decrypts or a history sync decodes it, and never a message into a marker. So a marker
    of ours is only itself, or itself with a note typed under it."""
    x, y = _text(a), _text(b)
    head = match_text(a[2][0])
    first = (bool(head) and len(a[2]) != len(b[2]) and head == match_text(b[2][0])
             and head in (x, y))
    if not first and x != y and marker_line(b):
        return 0.01 if markers else 0.0
    if not first and x != y and is_placeholder(a):
        return 0.0
    if not (first or alike(x, y)):
        return 0.0
    return max(difflib.SequenceMatcher(None, x, y, autojunk=False).ratio(), 0.01)


def hidden_messages(pairs: list, days: list, direct: bool) -> list:
    """The message lines a read of a copy took as text of a message that pairs with another version
    of it (see compare), in timeline form. In a direct chat a message line more than an hour
    earlier than the message above it is text (see out_of_order), so a morning's messages under a
    day heading a member edited, removed or typed a line under by hand read as lines of the evening
    message before. So each line of the copy's version after the lines both versions begin with
    that reads as a message line comes back, with the lines under it, unless ours holds that line
    too: also where ours is another version of the message (a transcript, a caption, a decrypted
    marker, its sender's edit), which stays, the copy's version kept whole with its file. A message
    line pasted into a message that its sender then edited or took out comes back the same way: no
    read can tell it from a message under a heading removed by hand. Such a line is from a day after
    its message's and before the copy's next one: it goes on the date a "#" line above it names when
    that falls between them, else on the first of those days."""
    where = {}
    for k, (date, msgs) in enumerate(days):
        later = days[k + 1][0] if k + 1 < len(days) else None
        for m in msgs:
            where[id(m)] = (date, later)
    found = []
    for mine, m in pairs:
        ours = {match_text(line) for line in mine[2]}
        n = 0  # the lines both versions begin with
        while n < min(len(m[2]), len(mine[2])) and match_text(m[2][n]) == match_text(mine[2][n]):
            n += 1
        date, later = where[id(m)]
        day, cur = (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat(), None
        for line in m[2][max(n, 1):]:  # its first line is the message's own text
            h = HEADING_DATE.match(line)
            ml = message_line(line)
            if h:
                cur = None
                named = valid_date(h.group(1))
                if named and date < named and (later is None or named < later):
                    day = named
            elif ml and match_text(line) not in ours:
                cur = [ml[0], ml[1], [ml[3]], [], ml[2]]
                found.append((day, [cur]))
            elif ml:
                cur = None  # a line ours holds too: text of the message, not a message of its own
            elif cur is not None:
                cur[2].append(line)
    for _, (m,) in found:
        while len(m[2]) > 1 and not m[2][-1].strip():
            m[2].pop()
    return timeline(found, direct)


def holds_more(copy, text: str, direct: bool) -> bool:
    """copy holds something text, which is to replace it, lacks: a message, or another version of
    one (see other_version)."""
    result = ChatFile(copy.path, text)
    if result.layout is None or not copy.days:
        return False
    ours, theirs = timeline(result.layout[1], direct), timeline(copy.days, direct)
    guessed: list = []
    missing, pairs = compare(ours, theirs, time_shift(ours, theirs), guessed=guessed)
    return bool(missing or guessed) or any(other_version(copy_msg, mine) for mine, copy_msg in pairs)


def other_version(theirs, mine) -> bool:
    """A copy's message holds text ours lacks: any other text (its text before an edit, a note
    typed under it, even one emoji), unless ours only renders each of its lines anew (see
    renders). A line with no text of its own (the marker for a message the bridge could not read,
    an attachment's bare line such as "[Voice note]") that ours shows with a text, transcript,
    caption or file name counts too: it may be another message its sender sent that minute,
    which the export lacks (deleted for everyone), so the file holding it is kept. Spacing, blank
    lines and invisible characters do not count."""
    if _text(theirs) == _text(mine):
        return False
    old = [x for x in map(match_text, theirs[2]) if x]
    new = [x for x in map(match_text, mine[2]) if x]
    return len(old) != len(new) or not all(map(renders, old, new))


VAULT_LINK = re.compile(r"!?\[\[Attachments/(?:[^\]/|]{8}-)?([^\]/|]*)\]\]")


def renders(old: str, new: str) -> bool:
    """new, a line of a newer export, shows all that old, the same line of an older one, shows:
    the same text; an attachment line spelled as another exporter version spells it ("[document:
    a.pdf]" and "[document] [a.pdf]"); or a file it named, linked or shown now that the exporter
    has copied it into the vault ("[file: a.pdf]" and "[file: [[Attachments/1a2b3c4d-a.pdf]]]").
    Never words added (a transcript or caption after an attachment's bare line: see
    other_version)."""
    if old == new:
        return True
    unlinked = VAULT_LINK.sub(r"\1", new)
    if old in (unlinked, "[file: %s]" % unlinked):
        return True
    if bracket_kind(old) in EXPORTER_KINDS and bracket_kind(old) == bracket_kind(new):
        return attachment_words(old) == attachment_words(new)
    return False


# The first words of the lines the exporters write in place of a message's text (every version of
# the bridge's renderMessageText and its scrubber, and the iMessage exporter's attachment lines). A
# text a member typed that opens with another bracketed word ("[Update] the venue opens at 7") is
# text, never an attachment of that kind.
EXPORTER_KINDS = {"voice", "audio", "image", "video", "document", "sticker", "location", "contact",
                  "reaction", "poll", "event", "empty", "undecryptable", "unsupported", "redacted",
                  "file", "attachment"}


def attachment_words(text: str) -> list:
    """An attachment line's words, without the brackets and colons an exporter version spells it
    with."""
    return re.sub(r"[\[\]:]", " ", text).casefold().split()


UNDECRYPTABLE = re.compile(r"\[Undecryptable message(?::[^\]]*)?\]")
UNSUPPORTED = re.compile(r"\[(?:Unsupported message|unsupported)(?::[^\]]*)?\]")


def marker_line(message) -> bool:
    """A message whose first line is a marker (see is_placeholder): any lines under it are a note
    the member typed."""
    head = match_text(message[2][0]) if message[2] else ""
    return bool(UNDECRYPTABLE.fullmatch(head) or UNSUPPORTED.fullmatch(head))


def is_placeholder(message) -> bool:
    """A message the bridge could not read: `[Undecryptable message: <reason>]` (once it decrypts,
    the same message arrives with its text) or `[Unsupported message: <type>]`."""
    t = _text(message)
    return bool(UNDECRYPTABLE.fullmatch(t) or UNSUPPORTED.fullmatch(t))


def alike(a: str, b: str) -> bool:
    """Two renderings of one message: the same kind of attachment or placeholder ("[Audio]" and
    "[Audio] transcript", "[document: a.pdf]" and "[document] [a.pdf]"), one text holding the
    other (a caption added), or most of the text the same (cleaned or edited). Short texts are
    alike only when equal: "ok" and "okay" may be two messages. Two texts a member typed opening
    with bracketed words (not EXPORTER_KINDS) are alike as texts are: "[Update] the venue opens at
    7" and "[Reminder] the venue opens at 7" are one message edited, "[Update] the venue opens at
    7" and "[Update] lunch is cancelled" two."""
    if a == b:
        return True
    kind_a, kind_b = bracket_kind(a), bracket_kind(b)
    if kind_a and kind_b and {kind_a, kind_b} & EXPORTER_KINDS:
        return kind_a == kind_b
    if not a or not b:
        return (a or b).startswith("[")
    if min(len(a), len(b)) < 8:
        return False
    if a in b or b in a:
        return True
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return m.quick_ratio() >= 0.6 and m.ratio() >= 0.6


def bracket_kind(text: str) -> str:
    """The first word inside an attachment or placeholder line: "[Contact: Pat]" is a contact.
    Empty for any other text, such as one that opens with a link ("[[Pat]] wrote")."""
    m = re.match(r"\[\s*([^\W\d_]+)", text)
    return m.group(1).casefold() if m else ""


def _set_line(lines: list, key: str, value) -> None:
    """Replace a top-level `key: value` frontmatter entry with one line, keeping its quote style:
    the whole entry, a name a YAML writer wrapped onto a second line included."""
    at = 0
    for k, part in _chunks(lines):
        if k == key:
            m = re.match(r"%s:[ \t]*(.*)$" % re.escape(key), part[0])
            if m:
                old = m.group(1)
                if isinstance(value, int):
                    new = str(value)
                else:
                    new = yaml_scalar(value, old[:1] if old[:1] in "'\"" else "")
                lines[at:at + len(part)] = ["%s: %s" % (key, new)]
            return
        at += len(part)


def _key(line: str):
    """The key a frontmatter line starts an entry with, as YAML reads it; None for any other line."""
    m = KEY_LINE.match(line)
    if not m:
        return None
    if m.group(1) is not None:
        return re.sub(r"\\(.)", r"\1", m.group(1))
    return m.group(2).replace("''", "'") if m.group(2) is not None else m.group(3)


def _opened(lines: list) -> list:
    """For each frontmatter line, whether it belongs to a value an earlier line left open: a quoted
    text or a bracketed list not yet closed, or a block of text ("|", ">") whose lines are indented
    under it. Such a line is that value's, whatever it looks like (a key, a comment). A value that
    never closes (a typo: YAML reads none of the frontmatter) holds no line but its own."""
    out, start = [], 0
    while start < len(lines):
        part, open_at = _opened_from(lines[start:])
        if open_at is None:
            return out + part
        out += part[:open_at + 1]
        start = len(out)
    return out


def _opened_from(lines: list):
    """(_opened's answer for lines, the line where a value began that is still open at the end, or
    that closes lines below with more text after it, or None).

    A value belongs to the key or list item that starts it, at column `col`: a block of text
    ("|", ">") or a plain text holds the lines below indented past col. A plain text's lines are
    text to YAML, whatever they hold (a "- " or a quote), so they open nothing."""
    out, stack, node, block, open_at, expect, plain = [], "", False, None, None, None, None
    for n, line in enumerate(lines):
        indent = len(line) - len(line.lstrip(" \t"))
        if block is not None and (not line.strip() or indent > block):
            out.append(True)
            continue
        if plain is not None and (not line.strip() or indent > plain and line.lstrip()[:1] != "#"):
            out.append(False)
            continue
        out.append(bool(stack))
        block, plain, i, ended = None, None, 0, False
        col = indent
        if not stack:
            m = VALUE_START.match(line)
            i, node = m.end(), bool(m.group(1))
            if m.group("key") is not None:
                col = m.start("key")
            elif node:
                col = line.rindex("-", 0, m.end(1))  # the last list item's dash
            elif expect is not None:
                if not line.strip() or line[i:i + 1] == "#":
                    continue  # a blank or comment line between a key and its value
                node, col = indent > expect, expect  # the key's value, on a line of its own
            rest = ANCHORS.sub("", line[i:]).strip()  # an anchor or tag, its value below
            expect = col if node and rest[:1] in ("", "#") else None
        while i < len(line):
            ch, top, was_ended = line[i], stack[-1:], ended
            if ch not in " \t":
                ended = False
            if top in ('"', "'"):
                if ch == "\\" and top == '"' or top == "'" and line.startswith("''", i):
                    i += 1
                elif ch == top:
                    stack, node, ended = stack[:-1], False, True
                    rest = line[i + 1:].strip()
                    if not stack and open_at is not None and open_at < n and rest[:1] not in ("", "#"):
                        return out, open_at  # text after a quote closed lines below: YAML reads none
            elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
                break
            elif node and ch in "\"'":
                stack += ch
            elif node and not stack and ch in "|>":
                block = col
                break
            elif ch in "[{" and (node or stack):
                stack, node = stack + ("]" if ch == "[" else "}"), True
            elif ch == top:
                stack, node, ended = stack[:-1], False, True
            elif stack and (ch == "," or ch == ":" and (was_ended or line[i + 1:i + 2] in ("", " ", "\t"))):
                node = True
            elif ch not in " \t":
                if not stack:
                    if node and expect is None:  # not an anchor or tag with its value below
                        plain = col  # a plain text, which lines indented past col continue
                    break
                node = False
            i += 1
            if not stack:
                open_at = None
            elif open_at is None:
                open_at = n
    return out, open_at


def _chunks(lines: list) -> list:
    """The frontmatter's entries in order, as [key, lines]. An entry runs from its key line to the
    next line that starts one: a key at the start of a line, or a comment followed, past blank
    lines and other comments, by a key or by the end; never a line inside a value an earlier line
    left open (see _opened). A comment, and lines above the first entry, have key None."""
    kinds = ["value" if inside else "key" if _key(line) is not None else "#" if line[:1] == "#"
             else "" if not line.strip() else "value" for line, inside in zip(lines, _opened(lines))]
    out = [[None, []]]
    for i, line in enumerate(lines):
        if kinds[i] == "key" or kinds[i] == "#" and next(
                (k for k in kinds[i + 1:] if k not in ("", "#")), "key") == "key":
            out.append([_key(line) if kinds[i] == "key" else None, []])
        out[-1][1].append(line)
    return [c for c in out if c[1]]


def _extra_lines(fm: str, have: set, owned: set) -> list:
    """Entries of one line a copy holds, for a key the exporter does not write and `have` lacks:
    each whole on its line, never a value that spans lines, nor a list or map holding an anchor or
    alias ("[*t, Pat]"), which names an entry of that copy the result may lack, hold below it or
    name again."""
    out = []
    for key, part in _chunks(fm.split("\n")):
        part = [line for line in part if line.strip()]
        m = re.match(r"([A-Za-z_][\w-]*):[ \t]*([^\s|>&*!%@`].*)$", part[0]) if len(part) == 1 else None
        if m and m.group(2).startswith(("[", "{")) and re.search(r"[\[{,:][ \t]*[&*]", m.group(2)):
            continue
        if m and key not in owned and key not in have and _opened_from(part + [""])[1] is None:
            out.append(part[0])
            have.add(key)
    return out


def combine(incoming: ChatFile, copies: list, name_file: ChatFile, pre_from=None):
    """(text, messages added, whether its note got backslashes, whether a message may show under two
    texts): the incoming export plus every message of the copies it lacks, under name_file's name.
    pre_from, the copy the result replaces, keeps what it holds above its first day (a note the
    member wrote under the heading)."""
    _, days, final = incoming.layout
    pre = list((pre_from or incoming).pre)
    by_date = {date: [[m[0], m[1], list(m[2]), list(m[3]), m[4]] for m in msgs]
               for date, msgs in days}
    direct = incoming.direct()

    def flat():
        return timeline(sorted(by_date.items()), direct)

    ours = flat()
    added = 0
    # A copy's message added beside one of ours that pairs with nothing either, sent the same minute
    # by the same side (as compare pairs a message's versions), may be one message under two texts:
    # an edit that changed most of it, or a short text ("thx" to "thanks"), which the merge cannot
    # tell from two messages (one deleted for everyone), so both stay. A message the bridge could
    # not read (see marker_line) is no other version of a message.
    doubled = False
    label = name_file.display()
    # The other person's lines may carry the chat's name only where it reads back as a sender: the
    # exporters write "sender: text", so a name holding ": " would move part of itself into the text.
    relabel = direct and is_real_name(label) and ": " not in label
    for c in copies:
        theirs = timeline(c.days, direct)
        shift = time_shift(ours, theirs)
        used, beside = [False] * len(ours), []
        missing, pairs = compare(ours, theirs, shift, used, beside)
        # A message a read took as a line of another's text (see hidden_messages) comes back as a
        # message, unless one of ours the copy's other lines left unpaired is that message on the
        # day it goes on.
        hidden = hidden_messages(pairs, c.days, direct)
        if hidden:
            missing += compare(ours, hidden, shift, used, beside)[0]
        doubled = doubled or any(not used[i] and not marker_line(ours[i][3]) for i in beside)
        # Days only this copy holds come back in its own order, as it holds them, where the result
        # reads that order back. A direct chat's file is read in time order (see out_of_order), so
        # the days of a copy read without it (the old exporter's, see direct) go in by time.
        own_order = not direct or c.direct()
        fresh = set()
        for t, _, _, m in missing:
            t += shift
            date = datetime.date.fromordinal(t // 1440).isoformat()
            msg = [t % 1440, m[1], list(m[2]), list(m[3]), m[4]]
            if date not in by_date and own_order:
                fresh.add(date)
            msgs = by_date.setdefault(date, [])
            j = len(msgs)
            while date not in fresh and j > 0 and msgs[j - 1][0] > msg[0]:
                j -= 1
            msgs.insert(j, msg)
            added += 1
        if missing:
            ours = flat()

    renamed = name_file is not incoming and label != incoming.display()
    if relabel:
        # The other person's lines carry the chat's name, never a placeholder, an unknown label,
        # the shorter name the chat was just renamed from or another shorter form of its name
        # ("Pat E." of "Pat Example").
        short = incoming.display() if renamed else None
        for msgs in by_date.values():
            for m in msgs:
                if m[1] != "You" and (not is_real_name(m[1]) or m[1] == short
                                      or fuller_name(label, m[1])):
                    m[1] = label
    if renamed or (pre_from is not None and pre_from is not incoming):
        pre = [HEADING.sub(lambda h: h.group(1) + label, line, count=1) for line in pre]

    new_days = sorted(by_date.items())
    lines = incoming.fm.split("\n")
    if renamed:
        _set_line(lines, "contact", label)
    if incoming.count() >= 0:
        _set_line(lines, "message_count", incoming.count() + added)
    if new_days:
        _set_line(lines, "first_message", new_days[0][0])
        _set_line(lines, "last_message", new_days[-1][0])
    last = max([incoming.last_ts()] + [c.last_ts() for c in copies])
    if last > incoming.last_ts():
        _set_line(lines, "last_message_ts", last)
    owned = OWNED_KEYS.get(incoming.fields.get("type"), EXPORTER_KEYS)
    at = len(lines)
    if pre_from is not None and pre_from.fm is not None:
        # The file the result replaces keeps its frontmatter as it holds it (a list, a block of
        # text, a comment, a key written twice, quoted or holding a space), with the exporter's
        # entries in place of its own: an exporter carries the other lines only from the file at
        # its own path, which may be another copy, the WhatsApp one without the lines a value
        # spans, the iMessage one rewriting them. Only the first entry of a key the exporter writes
        # is its own; a later one is a line it carried over.
        mine = {}
        for key, part in _chunks(lines):
            if key in owned and key not in mine:
                mine[key] = part
        theirs = _chunks(pre_from.fm.split("\n"))
        kept = {key for key, _ in theirs if key in mine}
        # An entry of the exporter's the file lacks goes where the exporter puts it: before the
        # next of its entries the file has, or after the last.
        before, waiting = {}, []
        for key, part in mine.items():
            if key in kept:
                before[key], waiting = waiting, []
            else:
                waiting.append(part)
        lines, at = [], 0
        for key, part in theirs:
            if key not in owned:
                lines += part
            elif key in mine:
                for p in before[key] + [mine.pop(key)]:
                    lines += p
                at = len(lines)
        lines[at:at] = [line for p in waiting for line in p]
        at += sum(map(len, waiting))
    # Another copy's entries of one line go right after the exporter's (at the end when no file is
    # replaced), so the replaced file's last entry stays last.
    have = {k for k, _ in _chunks(lines) if k is not None}
    lines[at:at] = [line for c in copies if c is not pre_from for line in _extra_lines(c.fm, have, owned)]
    quotes = incoming.fields.get("type") == "imessage-chat"
    bounds = (new_days[0][0], new_days[-1][0]) if new_days else None

    def reads_back(above: list) -> bool:  # the result reads back with `above` before its first day
        layout = parse_body(render_body(above, new_days, final, escape=True), quotes, direct, False, bounds)
        return layout is not None and layout[0] == above

    escaped = False
    if new_days and any(DAY.fullmatch(x) for x in pre) and not reads_back(pre):
        # Run on its own result, this script changes nothing. A member's note above the first day
        # quoting a message with its day heading reads as a note only while that day holds the
        # message at its time, of its side and alike its text (see day_starts); where the result's
        # day no longer does (an export written in another time zone moves every clock time), the
        # note's lines that read as day headings get a backslash, as a message's do (see
        # render_body), and the file the result replaces is kept whole (see Run.chat).
        marked = ["\\" + x if DAY.fullmatch(x) else x for x in pre]
        if reads_back(marked):
            pre, escaped = marked, True
    text = "---\n" + "\n".join(lines) + "\n---\n" + render_body(pre, new_days, final, escape=True)
    return text, added, escaped, doubled


# --- vault moves ----------------------------------------------------------------------------

def moved_root(vault: Path) -> Path:
    env = os.environ.get("EXPORT_MERGE_MOVED_DIR")
    if env:
        return Path(env)
    if vault.parent.name == "🤖 AI Chats":
        return vault.parent.parent / "⚙️ Meta" / "Export merge moved"
    return vault.parent / "Export merge moved"


class Mover:
    """Moves vault files aside into <root>/<date>/<vault folder>/<relative path>. Never deletes."""

    def __init__(self, vault: Path):
        self.vault = vault
        self.base = moved_root(vault) / datetime.date.today().isoformat() / vault.name
        self.moved: list = []

    def _free(self, rel: Path, note: str = "") -> Path:
        target = self.base / rel
        if note:
            target = target.with_name(f"{target.stem} {note}{target.suffix}")
        candidate, n = target, 2
        while candidate.exists():
            candidate = target.with_name(f"{target.stem} ({n}){target.suffix}")
            n += 1
        candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def move(self, path: Path) -> None:
        target = self._free(path.relative_to(self.vault))
        try:
            os.rename(path, target)  # a move that fails leaves no copy behind
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            shutil.move(str(path), str(target))
        self.moved.append(f"{path.relative_to(self.vault)} -> {target}")

    def preserve(self, path: Path) -> Path:
        """A copy of path in the moved folder, made before path is replaced."""
        target = self._free(path.relative_to(self.vault))
        try:
            copy_file(path, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target

    def keep_copy(self, src: Path, rel: Path) -> None:
        """Tonight's export beside a vault file that holds more, under a name of its own: nothing
        in the moved folder is ever replaced. An export already kept there today is not kept
        again."""
        first = self.base / rel
        first = first.with_name(f"{first.stem} (incoming shorter){first.suffix}")
        data, target, n = src.read_bytes(), first, 2
        while target.exists():
            if target.read_bytes() == data:
                return
            target = first.with_name(f"{first.stem} ({n}){first.suffix}")
            n += 1
        staged = stage_text(target, None, src)
        try:
            os.rename(staged, target)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        self.moved.append(f"incoming {rel} (shorter) -> {target}")


def copy_file(src: Path, dst: Path) -> None:
    """A copy of src at dst with its text and dates (on macOS not its Finder tags, which shutil
    leaves behind), never its flags: a copy of a file locked in Finder would be locked too, and
    could not be taken back or put in place."""
    shutil.copy2(src, dst)
    if getattr(os.stat(dst), "st_flags", 0):
        os.chflags(dst, 0)


def stage_text(path: Path, text, src: Path = None) -> Path:
    """A temporary file beside path holding text (or a copy of src), to put in place with
    os.replace: a reader never sees half a file. Its name is short, as path's own name may already
    be as long as the disk allows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".merge-%d.tmp" % os.getpid())
    try:
        if src is not None:
            copy_file(src, tmp)
        else:
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def cut_short(copy: Path, whole: Path) -> bool:
    """copy holds only the first part of whole: a copy that a full disk or a stopped run cut off."""
    if copy.stat().st_size >= whole.stat().st_size:
        return False
    with open(copy, "rb") as a, open(whole, "rb") as b:
        while True:
            part = a.read(1 << 20)
            if not part:
                return True
            if part != b.read(len(part)):
                return False


def index_vault(vault: Path, skip: Path) -> dict:
    """path -> identity for every exporter-owned chat file in the vault folder."""
    index = {}
    for p in vault.rglob("*.md"):
        if not p.is_file() or skip == p or skip in p.parents:
            continue
        ident = chat_identity(p)
        if ident:
            index[p] = ident
    return index


def path_key(p: Path) -> str:
    """One spelling per file on a case- and normalization-insensitive disk (APFS by default)."""
    return unicodedata.normalize("NFC", str(p)).casefold()


def same_path(a: Path, b: Path) -> bool:
    if a == b:
        return True
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


# --- the run --------------------------------------------------------------------------------

class Run:
    def __init__(self, vault: Path, scratch: Path):
        self.vault = vault
        self.scratch = scratch
        self.mover = Mover(vault)
        self.stats: Counter = Counter()
        self.kept: list = []
        self.notes: list = []
        self.errors: list = []
        self.taken: set = set()  # path_key of every vault file this run wrote: never moved aside

    def move_aside(self, path: Path) -> None:
        if path.exists() and path_key(path) not in self.taken:
            self.mover.move(path)

    def stage(self, path: Path, text: str):
        """A temporary file holding text, to replace path with; None when path already holds
        exactly this text."""
        try:
            if path.read_text(encoding="utf-8") == text:
                return None
        except (OSError, UnicodeDecodeError):
            pass
        return stage_text(path, text)

    def replace(self, staged: Path, path: Path, keep_old: bool) -> None:
        """Put staged at path in one step. keep_old: a copy of the file at path goes to the moved
        folder first, as the new text may not hold all of it. A failure removes the staged file and
        that copy again, so it changes nothing."""
        try:
            kept = self.mover.preserve(path) if keep_old and path.exists() else None
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        try:
            os.replace(staged, path)
        except BaseException:
            staged.unlink(missing_ok=True)
            if kept is not None:
                kept.unlink(missing_ok=True)
            raise
        if kept is not None:
            self.mover.moved.append(f"{path.relative_to(self.vault)} -> {kept}")
        self.taken.add(path_key(path))

    def attachment(self, src: Path, rel: Path) -> None:
        """An attachment the vault lacks, or holds cut short, is copied in whole and in one step."""
        dst = self.vault / rel
        existed = dst.exists()
        self.replace(stage_text(dst, None, src), dst, keep_old=False)
        self.stats["updated" if existed else "new"] += 1

    def at_own_path(self, src: Path, rel: Path, inc) -> None:
        """No combining: the export lands at its own path when that path is free or holds fewer
        messages (a copy of the file there goes to the moved folder first); otherwise the vault
        file stays and the export is kept aside."""
        dst = self.vault / rel
        if not dst.exists():
            self.replace(stage_text(dst, None, src), dst, keep_old=False)
            self.stats["new"] += 1
            return
        theirs = ChatFile.read(dst)
        s = inc.count() if inc else -1
        d = theirs.count() if theirs else -1
        if s >= 0 and d >= 0 and s >= d:
            self.replace(stage_text(dst, None, src), dst, keep_old=True)
            self.stats["updated"] += 1
        else:
            self.mover.keep_copy(src, rel)
            self.stats["kept"] += 1
            self.kept.append(dst.name)

    def chat(self, src: Path, rel: Path, inc: ChatFile, copies: list, own_paths: set) -> None:
        dst = self.vault / rel
        if inc.layout is None:
            self.notes.append(f"not combined (tonight's export does not read back exactly): {rel}")
            self.at_own_path(src, rel, inc)
            return
        # A file with a day out of date order reads two ways: its dated lines in date order as days
        # (the others text, as a note pasted into a message), or all of them (days a member moved
        # by hand). The one that leaves fewer of its messages missing from the export is the
        # file's, and on a tie the one that takes all its days.
        ours = timeline(inc.layout[1], inc.direct())

        def missing(days) -> int:
            theirs = timeline(days or [], inc.direct())
            return len(compare(ours, theirs, time_shift(ours, theirs), [False] * len(ours))[0])

        for c in copies:
            if c.other is not None and (not c.days or missing(c.other[1]) <= missing(c.days)):
                c.loose, c.other = c.other, None
        unreadable = [c for c in copies if c.layout is None]
        copies = [c for c in copies if c.layout is not None]
        dst_is_copy = any(same_path(c.path, dst) for c in copies)
        # The name: the export's own, unless a copy has a better one: any real name when the
        # export has none, or a fuller form of the export's name (a person whose WhatsApp name is
        # "P" stays under "Pat Example" when the vault already knows them so). A copy's name is
        # never taken when the exporter gave that name to another chat this run.
        mine = fold_name(inc.display()) if is_real_name(numbered_from(dst.stem) or dst.stem) else None
        # A copy at the chat's own name keeps the chat when the exporter wrote it under that name
        # with a number added ("Pat Example (+15555550123)"). The WhatsApp bridge adds the number
        # when it takes that copy for another chat's file (one an older exporter keyed by another
        # of the chat's ids, or one a member edited), and its next run would move the chat back.
        # It adds one too when two chats share a name: the one whose copy holds the name keeps
        # it, and the other keeps its number. Only a copy in the folder the exporter writes to
        # counts: one a member put in another folder is not the name the exporter took.
        own = numbered_from(dst.stem)
        own = fold_name(own) if own and name_words(own) == name_words(inc.display()) else None

        def at_own_name(c) -> bool:
            return (own is not None and fold_name(c.path.stem) == own
                    and path_key(c.path.parent) == path_key(dst.parent))

        def better_name(c) -> bool:
            if (not is_real_name(c.path.stem) or path_key(c.path) in own_paths
                    or path_key(c.path) in self.taken):
                return False
            if at_own_name(c):
                return True
            return mine is None or fuller_name(c.display(), inc.display())

        # A copy that does not read back exactly may name the chat too, when a lenient read finds
        # its messages: the result then takes its path, and it keeps a copy in the moved folder
        # (see replaced). One where no read finds a message stays where it is.
        better = [c for c in copies + [u for u in unreadable if u.days] if better_name(c)]
        # Never a shorter form of a name another of them has ("Pat E." of "Pat Example").
        better = [c for c in better if not any(fuller_name(o.display(), c.display()) for o in better)]
        name_file = max(better, key=lambda c: (c.last_ts(), c.count(), c.path.name)) if better else inc
        target = dst if name_file is inc else name_file.path
        # A copy at the chat's own name decides where the chat lives, not what it is called: its
        # contact may be an older or other name ("Pat" in a file named "Pat Example"), so the
        # export's name stays unless the copy's is a fuller form of it.
        label_file = inc if at_own_name(name_file) and not fuller_name(
            name_file.display(), inc.display()) else name_file
        # A file at the target path that does not read back exactly is never rebuilt: a copy of
        # it goes to the moved folder, and the messages a lenient read finds in it are combined.
        replaced = next((c for c in unreadable if same_path(c.path, target)), None)
        # A copy with a note above its first day, or one that does not read back exactly, stays
        # where it is unless it is at the target path (so the note stays with it); its messages are
        # combined all the same.
        kept_apart = [c for c in unreadable if c is not replaced] + [
            c for c in copies if not c.plain_pre() and not same_path(c.path, target)]
        copies = [c for c in copies if c.plain_pre() or same_path(c.path, target)]
        for c in kept_apart:
            self.notes.append(f"left where it is, its messages combined (layout not read back "
                              f"exactly, or a note above its first day): {c.path.relative_to(self.vault)}")
        pre_from = next((c for c in copies if same_path(c.path, target)), None)
        if replaced is not None:
            self.notes.append(f"combined from a lenient read, a copy kept in the moved folder "
                              f"(layout not read back exactly): {replaced.path.relative_to(self.vault)}")
            if replaced.pre is not None:
                pre_from = replaced
        # The newest copy first (by its last message, then by the day it was exported and its
        # newest transcript), so a message shows its newest text: an older copy's marker for it,
        # or its text before an edit, then pairs with that text. Then the copy at the target path,
        # the ones read back exactly, the fullest.
        order = sorted(copies + [c for c in kept_apart + [replaced] if c is not None and c.days],
                       key=lambda c: (tuple(-v for v in c.recency()), not same_path(c.path, target),
                                      c.layout is None, -c.count(), c.path.name))
        text, added, escaped, doubled = combine(inc, order, label_file, pre_from)
        others = [c for c in copies if not same_path(c.path, target)]
        # Written first, moved after: a failed write leaves every copy where it was. A file at the
        # target path keeps a copy in the moved folder unless the result holds all of it: another
        # chat's file, one that does not read back exactly, one with a fuller version of a
        # message (a note typed under it, or its text before an edit), one whose first day's
        # heading is also a line of a message (a note above it that may have been read as that
        # day), one whose note the result writes with a backslash, or one holding a message the
        # result may show under two texts (see combine).
        staged = self.stage(target, text)
        if staged is not None:
            self.replace(staged, target, keep_old=replaced is not None or (
                same_path(target, dst) and dst.exists() and not dst_is_copy) or (
                pre_from is not None and (holds_more(pre_from, text, inc.direct())
                                          or pre_from.heads_twice() or escaped or doubled)))
        else:
            self.taken.add(path_key(target))
        # The result now holds every message of the other copies, so a copy that fails to move
        # stays as a duplicate, never as the only home of its messages.
        for c in others:
            try:
                self.move_aside(c.path)
            except OSError as e:
                self.errors.append(f"{c.path.relative_to(self.vault)}: not moved aside, its messages "
                                   f"are also in {target.name} ({e.strerror or e})")
        if staged is None and not others:
            self.stats["unchanged"] += 1
        elif added or others:
            self.stats["combined"] += 1
            self.stats["messages from other copies"] += added
        elif copies or replaced is not None:
            self.stats["updated"] += 1
        else:
            self.stats["new"] += 1

    def run(self) -> int:
        index = index_vault(self.vault, moved_root(self.vault))
        # What the exporter wrote, decided before anything in the vault changes.
        written = []
        for src in sorted(p for p in self.scratch.rglob("*") if p.is_file() and p.name != ".DS_Store"):
            rel = src.relative_to(self.scratch)
            dst = self.vault / rel
            # An attachment keeps its first copy unless that copy was cut short, so only a chat
            # file's text is compared.
            if dst.is_file() and (not cut_short(dst, src) if src.suffix != ".md"
                                  else filecmp.cmp(src, dst, shallow=False)):
                self.stats["unchanged"] += 1
            else:
                written.append((src, rel))

        # Every chat's copies, read now: a later step may move or overwrite a file another chat
        # still needs, and its text must already be in hand.
        plans = []
        for src, rel in written:
            inc = ChatFile.read(src, export=True) if src.suffix == ".md" else None
            plans.append([src, rel, inc, []])
        claims = defaultdict(list)  # vault path -> [(strength, plan number)]
        for n, (src, rel, inc, _) in enumerate(plans):
            if inc is None or inc.identity is None:
                continue
            own = path_key(self.vault / rel)
            for p, ident in index.items():
                strength = copy_strength(ident, inc.identity)
                if not strength and path_key(p) == own and shares_id(ident, inc.identity):
                    strength = 1  # the file the exporter took for this chat
                if strength:
                    claims[p].append((strength, n))
        for p, found in claims.items():
            best = max(s for s, _ in found)
            winners = [n for s, n in found if s == best]
            if len(winners) == 1:  # a file two chats could claim is left alone
                c = ChatFile.read(p)
                if c is not None:
                    plans[winners[0]][3].append(c)

        own_paths = {path_key(self.vault / rel) for _, rel, _, _ in plans}
        # Attachments first. A chat that shows one that could not be copied waits for the next
        # run: an exporter copies an attachment only while it writes a chat that changed.
        failed = []
        for src, rel, inc, copies in sorted(plans, key=lambda p: p[0].suffix == ".md"):
            try:
                if src.suffix != ".md":
                    self.attachment(src, rel)
                    continue
                waits = [name for name in failed if inc is not None and name in inc.text]
                if waits:
                    self.errors.append(f"{rel}: not updated, so the next run copies its attachment "
                                       f"again: {', '.join(waits)}")
                elif inc is None or inc.identity is None:
                    self.at_own_path(src, rel, inc)
                else:
                    self.chat(src, rel, inc, copies, own_paths)
            except OSError as e:  # one file's failure (a full disk) never stops the others
                # The vault file the error names when it is another (a locked file the result was
                # to replace), never a staged one.
                named = [Path(f) for f in (e.filename2, e.filename) if isinstance(f, (str, Path))]
                other = [p for p in named if not p.name.startswith(".merge-")
                         and p.is_relative_to(self.vault) and path_key(p) != path_key(self.vault / rel)]
                about = f" ({other[0].relative_to(self.vault)})" if other else ""
                self.errors.append(f"{rel}: {e.__class__.__name__}: {e.strerror or e}{about}")
                if src.suffix != ".md":
                    failed.append(rel.name)

        s = self.stats
        print(f"merge: {s['new']} new, {s['updated']} updated, {s['unchanged']} unchanged, "
              f"{s['combined']} combined with their other copies "
              f"({s['messages from other copies']} messages kept from them), "
              f"{s['kept']} kept (vault copy longer, could not combine), {len(self.mover.moved)} moved aside")
        for name in self.kept[:20]:
            print("  kept:", name)
        for line in self.notes[:20]:
            print(" ", line)
        for line in self.mover.moved[:50]:
            print("  moved:", line)
        for line in self.errors:
            print("  FAILED:", line)
        return 1 if self.errors else 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):  # file names hold emoji; a log is not always UTF-8
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if len(sys.argv) != 3:
        print(__doc__.split("\n\n")[1])
        return 2
    vault, scratch = Path(sys.argv[1]), Path(sys.argv[2])
    if not vault.is_dir() or not scratch.is_dir():
        print("merge: vault or scratch folder is missing, nothing done")
        return 1
    return Run(vault, scratch).run()


if __name__ == "__main__":
    sys.exit(main())
