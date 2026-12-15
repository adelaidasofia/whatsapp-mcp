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
  never touched.
- The copies are combined into one file: the export, plus every message of a copy that the export
  lacks (history the database never held, or newer lines another exporter wrote). A copy written
  in another time zone is lined up first, so a message both hold is not added twice.
- The file goes under the best known name: the export's own name, unless that is a placeholder
  (such as "…"), a bare number or ID, or an "unknown number" label while a copy has a real name,
  or a copy's name is a fuller form of it ("P" never replaces "Pat Example").
- The other copies are moved, never deleted, into a dated folder under "Export merge moved".

A file this script cannot read back exactly (an unexpected layout) is never rebuilt from a parse:
copies under other names are left where they are, and at the export's own path the file with more
messages stays while the other one is moved aside.

Only a file the exporter wrote this run speaks for its chat. The scratch folder starts as a copy of
the vault, so a scratch file that matched the vault when this run started changes nothing, even
after this run moved or renamed the vault file it was copied from.

Runs on the system Python (3.9) with the standard library only.
"""
from __future__ import annotations

import datetime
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
MESSAGE = re.compile(r"\*\*(\d{1,2}):(\d{2}) ([AP]M)\*\* (.*)")
HEADING = re.compile(r"(# (?:WhatsApp|iMessage): ).*")
UNKNOWN_LABEL = re.compile(
    r"(?:Chat with an unknown number|Group chat|Broadcast)(?: \((?:WhatsApp|iMessage)\))?"
    r"(?: [0-9a-f]{6,64})?(?: \(\w+\))?")
# The widest gap between two time zones (UTC-12 to UTC+14), in minutes.
MAX_SHIFT = 26 * 60
# Frontmatter keys the exporters own. Any other single-line key is a downstream tool's or the
# member's, and the combined file keeps it.
EXPORTER_KEYS = {
    "type", "contact", "phone", "jid", "alias_jids", "chat_type", "message_count", "first_message",
    "last_message", "last_message_ts", "last_transcript_ts", "last_sync", "participants_count",
    "kind", "service", "chat_guid", "chat_guids", "chat_rowid", "chat_rowids", "phones", "emails",
    "participants",
}


# --- frontmatter and identity ---------------------------------------------------------------

def read_frontmatter(path: Path):
    """The frontmatter block of a markdown file, or None when it has none."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = fh.read(262144)
    except OSError:
        return None
    m = FRONTMATTER.match(head)
    return m.group(1) if m else None


def _scalar(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1]
    return v


def parse_fields(fm: str) -> dict:
    """Top-level scalar and list fields of a simple YAML frontmatter block."""
    out: dict = {}
    key = None
    for line in fm.splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            key, val = m.group(1), m.group(2).strip()
            if val == "":
                out[key] = []
            elif val.startswith("["):
                try:
                    out[key] = [str(x) for x in json.loads(val)]
                except ValueError:
                    out[key] = [_scalar(x) for x in val.strip("[]").split(",") if x.strip()]
            else:
                out[key] = _scalar(val)
            continue
        m = re.match(r"^\s*-\s+(.*)$", line)
        if m and key is not None and isinstance(out.get(key), list):
            out[key].append(_scalar(m.group(1)))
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
    phone and that phone is the incoming chat's), 0 when it is not a copy."""
    vtype, vids, vphone = vault_ident
    itype, iids, iphone = incoming_ident
    if vtype != itype:
        return 0
    if vids:
        if vids <= iids:
            return 2
        return 1 if iphone and vids <= iids | {iphone} else 0
    return 1 if vphone and (vphone in iids or vphone == iphone) else 0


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


# --- chat body ------------------------------------------------------------------------------

def _minute(hh: str, mm: str, ampm: str) -> int:
    return (int(hh) % 12 + (12 if ampm == "PM" else 0)) * 60 + int(mm)


def _clock(minute: int) -> str:
    h = minute // 60
    return "%02d:%02d %s" % (h % 12 or 12, minute % 60, "AM" if h < 12 else "PM")


def parse_body(body: str, quotes: bool = False):
    """(lines before the first day, [(date, [message, ...])], ends with a blank line) or None.

    The exporters write `## YYYY-MM-DD`, a blank line, then one `**HH:MM AM** Sender: text` per
    message (text may run over several lines), and a blank line between days. A message with no
    text may end at its colon (`**HH:MM AM** Sender:`). The iMessage exporter (`quotes`) writes
    the quote of the message a reply answers as one `> ` line right before the reply, so that
    line belongs to the reply, not to the message above it; lines a day's first message follows
    are its own in any file. A message is [minute of the day, sender, [text lines], [lines
    before it], separator].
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

    for line in body.split("\n"):
        d = DAY.fullmatch(line)
        if d:
            if cur is not None and not end_day():
                return None
            if days and d.group(1) <= days[-1][0]:
                return None  # each day once, in order: the only layout the exporters write
            try:
                datetime.date.fromisoformat(d.group(1))
            except ValueError:
                return None
            msg = None
            cur = []
            days.append((d.group(1), cur))
            continue
        m = MESSAGE.fullmatch(line) if cur is not None else None
        if m:
            sender, sep, text = m.group(4).partition(": ")
            if not sep and m.group(4).endswith(":"):
                sender, sep = m.group(4)[:-1], ":"
            if not sep or int(m.group(1)) > 12 or int(m.group(2)) > 59:
                return None
            if quotes and msg is not None and len(msg[2]) > 1 and msg[2][-1].startswith("> "):
                lead = [msg[2].pop()]
            msg = [_minute(m.group(1), m.group(2), m.group(3)), sender, [text], lead, sep]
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


def render_body(pre: list, days: list, final: bool) -> str:
    out = list(pre)
    for i, (date, msgs) in enumerate(days):
        out += ["## " + date, ""]
        for minute, sender, text, lead, sep in msgs:
            out.extend(lead)
            out.append("**%s** %s%s%s" % (_clock(minute), sender, sep, text[0]))
            out.extend(text[1:])
        if i < len(days) - 1 or final:
            out.append("")
    return "\n".join(out)


class ChatFile:
    """A chat file read for merging. `layout` is its parsed body, or None when the body does not
    read back exactly (such a file is never rebuilt from a parse)."""

    def __init__(self, path: Path, text: str, exact: bool = True):
        self.path = path
        self.text = text
        m = FRONTMATTER.match(text)
        self.fm = m.group(1) if m else None
        self.fields = parse_fields(self.fm) if m else {}
        self.identity = identity_from_fields(self.fields)
        self.layout = None
        if m and exact:
            body = text[m.end():]
            layout = parse_body(body, quotes=self.fields.get("type") == "imessage-chat")
            if layout is not None and render_body(*layout) == body:
                self.layout = layout

    @classmethod
    def read(cls, path: Path):
        try:
            data = path.read_bytes()
        except OSError:
            return None
        try:
            return cls(path, data.decode("utf-8"))
        except UnicodeDecodeError:
            return cls(path, data.decode("utf-8", errors="replace"), exact=False)

    def count(self) -> int:
        m = re.search(r"^message_count:\s*['\"]?(\d+)['\"]?\s*$", self.fm or "", re.M)
        return int(m.group(1)) if m else -1

    def last_ts(self) -> int:
        m = re.search(r"^last_message_ts:\s*['\"]?(\d+)['\"]?\s*$", self.fm or "", re.M)
        return int(m.group(1)) if m else 0

    def combinable(self) -> bool:
        """Its whole body is messages: before the first day only blank lines and the heading, so
        combining it into another file drops nothing."""
        return self.layout is not None and all(
            not line.strip() or HEADING.fullmatch(line) for line in self.layout[0])

    def direct(self) -> bool:
        return (self.fields.get("chat_type") or self.fields.get("kind")) == "direct"

    def display(self) -> str:
        """The name this file shows for the chat: its contact field when real, else its file name."""
        contact = self.fields.get("contact")
        if isinstance(contact, str) and is_real_name(contact):
            return contact
        return self.path.stem


# --- combining copies -----------------------------------------------------------------------

def timeline(days: list, direct: bool) -> list:
    """Each message as (absolute minute, sender side, text, message). In a direct chat every
    sender but "You" is the other person, whatever label an older export gave them."""
    out = []
    for date, msgs in days:
        base = datetime.date.fromisoformat(date).toordinal() * 1440
        for m in msgs:
            side = "You" if m[1] == "You" else ("them" if direct else m[1])
            out.append((base + m[0], side, "\n".join(m[2]), m))
    return out


def time_shift(ours: list, theirs: list) -> int:
    """Minutes to add to a copy's clock times so they line up with ours.

    Exporters write local clock times, so a copy written in another time zone shows the same
    message at another hour. Messages both hold (same side, same text) vote for the gap between
    their times; a gap other than 0 needs at least two votes and more than 0 has.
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
        gaps = {a - b for a in my_times for b in their_times}
        for gap in gaps:
            if abs(gap) <= MAX_SHIFT and gap % 15 == 0:
                votes[gap] += 1
    if not votes:
        return 0
    best = max(votes, key=lambda g: (votes[g], g == 0, -abs(g)))
    if best != 0 and (votes[best] < 2 or votes[best] <= votes.get(0, 0)):
        return 0
    return best


def missing_from(ours: list, theirs: list, shift: int) -> list:
    """The copy's messages we do not hold. A message we hold may have been written again
    differently (a sender's name became known, a transcript arrived, the text was cleaned), or
    dated by another clock than the rest of the copy (an older exporter dated late-evening
    messages by the next day). Four passes match it: same minute, side and text; same minute and
    text; same side and text up to a day away, a whole number of quarter hours apart, when neither
    side holds that text more than three times; then same minute and side."""
    used = [False] * len(ours)
    left = list(range(len(theirs)))

    def exact(key):
        nonlocal left
        index = defaultdict(list)
        for i, (t, side, text, _) in enumerate(ours):
            if not used[i]:
                index[key(t, side, text)].append(i)
        rest = []
        for j in left:
            t, side, text, _ = theirs[j]
            hit = index.get(key(t + shift, side, text))
            if hit:
                used[hit.pop(0)] = True
            else:
                rest.append(j)
        left = rest

    def nearby():
        nonlocal left
        ours_n = Counter((side, text) for _, side, text, _ in ours)
        theirs_n = Counter((side, text) for _, side, text, _ in theirs)
        index = defaultdict(list)
        for i, (t, side, text, _) in enumerate(ours):
            if not used[i]:
                index[(side, text)].append(i)
        rest = []
        for j in left:
            t, side, text, _ = theirs[j]
            key = (side, text)
            near = [i for i in index.get(key, ()) if not used[i]
                    and abs(ours[i][0] - t - shift) <= MAX_SHIFT and (ours[i][0] - t - shift) % 15 == 0]
            if near and ours_n[key] <= 3 and theirs_n[key] <= 3:
                used[min(near, key=lambda i: abs(ours[i][0] - t - shift))] = True
            else:
                rest.append(j)
        left = rest

    exact(lambda t, s, x: (t, s, x))
    exact(lambda t, s, x: (t, x))
    nearby()
    exact(lambda t, s, x: (t, s))
    return [theirs[j] for j in left]


def _set_line(lines: list, key: str, value) -> None:
    """Replace a top-level `key: value` frontmatter line, keeping its quote style."""
    for i, line in enumerate(lines):
        m = re.match(r"^%s:[ \t]*(.*)$" % re.escape(key), line)
        if not m:
            continue
        old = m.group(1)
        if isinstance(value, int):
            new = str(value)
        elif old.startswith("'"):
            new = "'" + value.replace("'", "''") + "'"
        elif old.startswith('"'):
            new = '"' + value.replace('"', '\\"') + '"'
        else:
            new = value
        lines[i] = "%s: %s" % (key, new)
        return


def _extra_lines(fm: str, have: set) -> list:
    """Single-line frontmatter entries the exporter does not own and `have` lacks."""
    out = []
    lines = fm.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^([A-Za-z_][\w-]*):[ \t]*(\S.*)$", line)
        if not m or m.group(1) in EXPORTER_KEYS or m.group(1) in have:
            continue
        if m.group(2)[0] in "|>" or (i + 1 < len(lines) and lines[i + 1][:1] in (" ", "\t", "-")):
            continue  # a block value spans several lines: not carried over
        out.append(line)
        have.add(m.group(1))
    return out


def combine(incoming: ChatFile, copies: list, name_file: ChatFile):
    """(text, messages added): the incoming export plus every message of the copies it lacks,
    under name_file's name."""
    pre, days, final = incoming.layout
    pre = list(pre)
    by_date = {date: [[m[0], m[1], list(m[2]), list(m[3]), m[4]] for m in msgs]
               for date, msgs in days}
    direct = incoming.direct()

    def flat():
        return timeline(sorted(by_date.items()), direct)

    ours = flat()
    added = 0
    for c in copies:
        theirs = timeline(c.layout[1], direct)
        shift = time_shift(ours, theirs)
        missing = missing_from(ours, theirs, shift)
        for t, _, _, m in missing:
            t += shift
            date = datetime.date.fromordinal(t // 1440).isoformat()
            msg = [t % 1440, m[1], list(m[2]), list(m[3]), m[4]]
            msgs = by_date.setdefault(date, [])
            j = len(msgs)
            while j > 0 and msgs[j - 1][0] > msg[0]:
                j -= 1
            msgs.insert(j, msg)
            added += 1
        if missing:
            ours = flat()

    label = name_file.display()
    renamed = name_file is not incoming and label != incoming.display()
    if direct and is_real_name(label):
        # The other person's lines carry the chat's name, never a placeholder, an unknown label
        # or the shorter name the chat was just renamed from.
        short = incoming.display() if renamed else None
        for msgs in by_date.values():
            for m in msgs:
                if m[1] != "You" and (not is_real_name(m[1]) or m[1] == short):
                    m[1] = label
    if renamed:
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
    have = {m.group(1) for m in (re.match(r"^([A-Za-z_][\w-]*):", ln) for ln in lines) if m}
    for c in copies:
        lines += _extra_lines(c.fm, have)
    text = "---\n" + "\n".join(lines) + "\n---\n" + render_body(pre, new_days, final)
    return text, added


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
        shutil.move(str(path), str(target))
        self.moved.append(f"{path.relative_to(self.vault)} -> {target}")

    def keep_copy(self, src: Path, rel: Path) -> None:
        target = self._free(rel, "(incoming shorter)")
        shutil.copy2(src, target)
        self.moved.append(f"incoming {rel} (shorter) -> {target}")


def write_text(path: Path, text: str) -> None:
    """Write through a temporary file in the same folder, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".merge-tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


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
        self.taken: set = set()  # path_key of every vault file this run wrote: never moved aside

    def move_aside(self, path: Path) -> None:
        if path.exists() and path_key(path) not in self.taken:
            self.mover.move(path)

    def write(self, path: Path, text: str) -> bool:
        """Write unless the file already holds exactly this text. True when it wrote."""
        self.taken.add(path_key(path))
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except (OSError, UnicodeDecodeError):
            pass
        write_text(path, text)
        return True

    def at_own_path(self, src: Path, rel: Path, inc) -> None:
        """No combining: the export lands at its own path when that path is free or holds fewer
        messages (the file there is moved aside first); otherwise the vault file stays and the
        export is kept aside."""
        dst = self.vault / rel
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            self.taken.add(path_key(dst))
            self.stats["new"] += 1
            return
        theirs = ChatFile.read(dst)
        s = inc.count() if inc else -1
        d = theirs.count() if theirs else -1
        if s >= 0 and d >= 0 and s >= d:
            self.move_aside(dst)
            shutil.copy2(src, dst)
            self.taken.add(path_key(dst))
            self.stats["updated"] += 1
        else:
            self.mover.keep_copy(src, rel)
            self.stats["kept"] += 1
            self.kept.append(dst.name)

    def chat(self, src: Path, rel: Path, inc: ChatFile, copies: list, own_paths: set) -> None:
        dst = self.vault / rel
        if inc.layout is None or not all(c.combinable() for c in copies):
            self.notes.append(f"not combined (layout not read back exactly): {rel}")
            self.at_own_path(src, rel, inc)
            return
        dst_is_copy = any(same_path(c.path, dst) for c in copies)
        # The name: the export's own, unless a copy has a better one: any real name when the
        # export has none, or a fuller form of the export's name (a person whose WhatsApp name is
        # "P" stays under "Pat Example" when the vault already knows them so). A copy's name is
        # never taken when the exporter gave that name to another chat this run.
        mine = fold_name(inc.display()) if is_real_name(dst.stem) else None

        def better_name(c) -> bool:
            if (not is_real_name(c.path.stem) or path_key(c.path) in own_paths
                    or path_key(c.path) in self.taken):
                return False
            theirs = fold_name(c.display())
            return mine is None or (len(theirs) > len(mine) and theirs.startswith(mine))

        better = [c for c in copies if better_name(c)]
        name_file = max(better, key=lambda c: (c.last_ts(), c.count(), c.path.name)) if better else inc
        target = dst if name_file is inc else name_file.path
        # The copy at the target path first, then the fullest ones.
        order = sorted(copies, key=lambda c: (not same_path(c.path, target), -c.count(), c.path.name))
        text, added = combine(inc, order, name_file)
        if same_path(target, dst) and dst.exists() and not dst_is_copy:
            self.move_aside(dst)  # a file of another chat at the export's path
        for c in copies:
            if not same_path(c.path, target):
                self.move_aside(c.path)
        wrote = self.write(target, text)
        others = [c for c in copies if not same_path(c.path, target)]
        if not wrote and not others:
            self.stats["unchanged"] += 1
        elif added or others:
            self.stats["combined"] += 1
            self.stats["messages from other copies"] += added
        elif copies:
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
            if dst.is_file() and filecmp.cmp(src, dst, shallow=False):
                self.stats["unchanged"] += 1
            else:
                written.append((src, rel))

        # Every chat's copies, read now: a later step may move or overwrite a file another chat
        # still needs, and its text must already be in hand.
        plans = []
        for src, rel in written:
            inc = ChatFile.read(src) if src.suffix == ".md" else None
            plans.append([src, rel, inc, []])
        claims = defaultdict(list)  # vault path -> [(strength, plan number)]
        for n, (src, rel, inc, _) in enumerate(plans):
            if inc is None or inc.identity is None:
                continue
            for p, ident in index.items():
                strength = copy_strength(ident, inc.identity)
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
        for src, rel, inc, copies in plans:
            if src.suffix != ".md":
                if (self.vault / rel).exists():
                    self.stats["unchanged"] += 1  # an attachment keeps its first copy
                else:
                    (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, self.vault / rel)
                    self.stats["new"] += 1
            elif inc is None or inc.identity is None:
                self.at_own_path(src, rel, inc)
            else:
                self.chat(src, rel, inc, copies, own_paths)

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
        return 0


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
