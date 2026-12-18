"""scripts/export_merge.py: bringing a vault export back never loses a chat's messages.

The export wrappers run the bridge's --export-to-vault (or the iMessage exporter) on a scratch copy
of the vault folder, then run export_merge.py to bring the result back. These tests run the script
the same way, as a subprocess on folders in tmp_path.

Every identity, name and message below is made up (555 numbers, invented ids).
"""
from __future__ import annotations

import codecs
import datetime
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_merge.py"

PHONE = "15555550123"
PN = PHONE + "@s.whatsapp.net"
LID = "99990000111122@lid"


def clock(minute: int) -> str:
    h = minute // 60
    return "%02d:%02d %s" % (h % 12 or 12, minute % 60, "AM" if h < 12 else "PM")


def chat(contact, jid, days, *, aliases=(), phone=PHONE, heading=None, ts=1797000000,
         extra=(), chat_type="direct"):
    """A chat file in the bridge's layout. days: {"YYYY-MM-DD": [(minute, sender, text), ...]}."""
    count = sum(len(v) for v in days.values())
    fm = ["---", "type: whatsapp-chat", f'contact: "{contact}"']
    if phone:
        fm.append(f'phone: "+{phone}"')
    fm.append(f'jid: "{jid}"')
    if aliases:
        fm.append("alias_jids: [%s]" % ", ".join(f'"{a}"' for a in aliases))
    dates = sorted(days)
    fm += [f'chat_type: "{chat_type}"', f"message_count: {count}", f"first_message: {dates[0]}",
           f"last_message: {dates[-1]}", f"last_message_ts: {ts}", "last_sync: 2026-12-16"]
    fm += list(extra)
    lines = fm + ["---", "", f"# WhatsApp: {heading or contact}", ""]
    for d in dates:
        lines += [f"## {d}", ""]
        lines += [f"**{clock(m)}** {who}: {text}" for m, who, text in days[d]]
        lines.append("")
    return "\n".join(lines)


def messages(path: Path):
    """(date, clock, sender, text) for every message line in a chat file."""
    out, day = [], None
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.startswith("## "):
            day = line[3:]
        elif line.startswith("**") and day:
            stamp, rest = line[2:].split("** ", 1)
            who, sep, text = rest.partition(": ")
            if not sep:
                who = who[:-1]  # a message with no text ends at its colon
            out.append((day, stamp, who, text))
    return out


def folders(tmp_path: Path):
    vault = tmp_path / "Vault" / "🤖 AI Chats" / "WhatsApp"
    vault.mkdir(parents=True)
    (tmp_path / "Vault" / "⚙️ Meta").mkdir()
    return vault, tmp_path / "scratch"


def export(vault: Path, scratch: Path, written: dict, expect_exit: int = 0) -> str:
    """One wrapper run: the scratch folder starts as a copy of the vault, the exporter writes
    `written` into it, and the merge brings it back."""
    if scratch.exists():
        shutil.rmtree(scratch)
    shutil.copytree(vault, scratch)
    for name, text in written.items():
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        (scratch / name).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == expect_exit, r.stdout + r.stderr
    return r.stdout


def moved(vault: Path):
    root = (vault.parent.parent / "⚙️ Meta" / "Export merge moved"
            / datetime.date.today().isoformat() / vault.name)
    return sorted(p.name for p in root.rglob("*") if p.is_file()) if root.exists() else []


def names(vault: Path):
    return sorted(p.name for p in vault.rglob("*.md"))


# A direct chat in three copies, as on 2026-12-16: an old export under a placeholder name holding
# April to May, an earlier export of the person's file holding August to October, and tonight's
# export from a database that only has August onward.
SPRING = {"2026-04-24": [(488, "…", "spring one"), (489, "You", "spring two")],
          "2026-05-20": [(1200, "…", "spring three")]}
SUMMER = {"2026-08-11": [(389, "Pat Example", "summer one"), (424, "You", "summer two")],
          "2026-10-17": [(703, "You", "autumn one")]}
TONIGHT = dict(SUMMER, **{"2026-12-15": [(1411, "Pat Example", "december one")]})
PLACEHOLDER_COPY = chat("…", LID, SPRING, ts=1779310149,
                        extra=['whatsapp_contact_name: "…"', "word_count: 9"])
EARLIER_EXPORT = chat("Pat Example", PN, SUMMER, aliases=[LID], ts=1792212263)
NEW_EXPORT = chat("Pat Example", LID, TONIGHT, aliases=[PN], ts=1797352270)
EVERY_MESSAGE = ["spring one", "spring two", "spring three", "summer one", "summer two",
                 "autumn one", "december one"]


def test_copies_of_one_chat_become_one_file_with_every_message(tmp_path):
    vault, scratch = folders(tmp_path)
    (vault / "….md").write_bytes(PLACEHOLDER_COPY.encode("utf-8"))
    (vault / "Pat Example.md").write_bytes(EARLIER_EXPORT.encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": NEW_EXPORT})

    assert names(vault) == ["Pat Example.md"]
    got = messages(vault / "Pat Example.md")
    assert [text for _, _, _, text in got] == EVERY_MESSAGE
    # The placeholder never names anyone: the old lines carry the person's name.
    assert {who for _, _, who, _ in got} == {"Pat Example", "You"}
    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert "message_count: 7" in text and "first_message: 2026-04-24" in text
    assert "last_message: 2026-12-15" in text and f'jid: "{LID}"' in text
    assert "word_count: 9" in text  # a downstream tool's field survives the merge
    assert moved(vault) == ["….md"]  # moved aside, never deleted


def test_a_stale_copy_never_comes_back_and_never_hides_the_new_messages(tmp_path):
    # The vault as the old merge left it at 03:19: the placeholder copy under both names.
    vault, scratch = folders(tmp_path)
    (vault / "….md").write_bytes(PLACEHOLDER_COPY.encode("utf-8"))
    (vault / "Pat Example.md").write_bytes(PLACEHOLDER_COPY.encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": NEW_EXPORT})  # the 03:46 run
    assert names(vault) == ["Pat Example.md"]
    assert [t for *_, t in messages(vault / "Pat Example.md")] == [
        "spring one", "spring two", "spring three", "summer one", "summer two", "autumn one",
        "december one"]

    before = (vault / "Pat Example.md").read_text(encoding="utf-8")
    out = export(vault, scratch, {"Pat Example.md": NEW_EXPORT})  # the next scheduled run
    assert names(vault) == ["Pat Example.md"]
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == before
    assert "0 moved aside" in out


def test_new_messages_land_even_when_the_vault_copy_is_longer(tmp_path):
    vault, scratch = folders(tmp_path)
    old = {"2026-01-05": [(600, "Ana Example", f"january {i}") for i in range(6)],
           "2026-10-30": [(610, "You", "october")]}
    (vault / "Ana Example.md").write_bytes(chat("Ana Example", PN, old).encode("utf-8"))
    fresh = {"2026-10-30": [(610, "You", "october")],
             "2026-11-02": [(700, "Ana Example", "november")]}

    out = export(vault, scratch, {"Ana Example.md": chat("Ana Example", PN, fresh, ts=1797400000)})

    got = [t for *_, t in messages(vault / "Ana Example.md")]
    assert got == [f"january {i}" for i in range(6)] + ["october", "november"]
    assert "0 kept" in out and moved(vault) == []


def test_a_copy_written_in_another_time_zone_is_lined_up_not_doubled(tmp_path):
    vault, scratch = folders(tmp_path)
    # Written in Bogota (UTC-5): September, then three October messages.
    bogota = {"2026-09-01": [(540, "Pat Example", "september")],
              "2026-10-01": [(1200, "Pat Example", "first october"), (1210, "You", "second october"),
                             (1230, "Pat Example", "third october")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, bogota).encode("utf-8"))
    # The same October messages written in UTC+7: twelve hours later, past midnight.
    asia = {"2026-10-02": [(480, "Pat Example", "first october"), (490, "You", "second october"),
                           (510, "Pat Example", "third october")],
            "2026-11-05": [(600, "You", "november")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, asia, ts=1797500000)})

    got = messages(vault / "Pat Example.md")
    assert [t for *_, t in got] == ["september", "first october", "second october",
                                   "third october", "november"]
    assert got[0][:2] == ("2026-09-01", "09:00 PM")  # moved onto the new file's clock


def test_a_copy_that_dated_evening_messages_by_the_next_day_is_lined_up_not_doubled(tmp_path):
    vault, scratch = folders(tmp_path)
    # An older exporter took the day from UTC and the hour from the local clock, so in Bogota
    # (UTC-5) a message sent at 9 PM landed under the next day.
    old = {"2026-03-01": [(600, "Pat Example", "a morning message about the trip")],
           "2026-03-02": [(1260, "Pat Example", "an evening message about the trip"),
                          (1270, "You", "my evening reply about the trip")],
           "2026-03-03": [(1290, "Pat Example", "jaja"), (1300, "You", "good night")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, old).encode("utf-8"))
    new = {"2026-03-01": [(600, "Pat Example", "a morning message about the trip"),
                          (1260, "Pat Example", "an evening message about the trip"),
                          (1270, "You", "my evening reply about the trip")],
           "2026-03-02": [(1290, "Pat Example", "jaja"), (1300, "You", "good night")],
           "2026-11-01": [(600, "You", "november")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    got = messages(vault / "Pat Example.md")
    assert [(d, t) for d, _, _, t in got] == [
        ("2026-03-01", "a morning message about the trip"),
        ("2026-03-01", "an evening message about the trip"),
        ("2026-03-01", "my evening reply about the trip"),
        ("2026-03-02", "jaja"), ("2026-03-02", "good night"),
        ("2026-11-01", "november")]


def test_a_placeholder_or_unknown_label_never_replaces_a_real_name(tmp_path):
    vault, scratch = folders(tmp_path)
    old = {"2026-03-01": [(600, "Quinn Example", "march")]}
    (vault / "Quinn Example.md").write_bytes(chat("Quinn Example", PN, old).encode("utf-8"))
    unnamed = "Chat with an unknown number (WhatsApp) a1b2c3.md"
    new = {"2026-11-01": [(600, "Chat with an unknown number", "november")]}

    export(vault, scratch, {unnamed: chat("+" + PHONE, PN, new, heading="Chat with an unknown number")})

    assert names(vault) == ["Quinn Example.md"]
    got = messages(vault / "Quinn Example.md")
    assert [(who, t) for _, _, who, t in got] == [("Quinn Example", "march"), ("Quinn Example", "november")]
    text = (vault / "Quinn Example.md").read_text(encoding="utf-8")
    assert "# WhatsApp: Quinn Example" in text and 'contact: "Quinn Example"' in text


def test_a_file_named_after_a_number_is_combined_into_the_unknown_number_file(tmp_path):
    vault, scratch = folders(tmp_path)
    # An exporter from before tickets#6939 named a chat with no known name after its number;
    # tonight's export files it under the unknown-number label.
    numbered = "+" + PHONE + ".md"
    old = {"2026-03-01": [(600, "+" + PHONE, "march")]}
    (vault / numbered).write_bytes(chat("+" + PHONE, PN, old, heading="+" + PHONE).encode("utf-8"))
    unnamed = "Chat with an unknown number (WhatsApp) a1b2c3.md"
    new = {"2026-11-01": [(600, "Chat with an unknown number", "november")]}

    export(vault, scratch, {unnamed: chat("+" + PHONE, PN, new, heading="Chat with an unknown number")})

    assert names(vault) == [unnamed]
    assert [t for *_, t in messages(vault / unnamed)] == ["march", "november"]
    assert moved(vault) == [numbered]

def test_a_short_name_never_replaces_a_fuller_one(tmp_path):
    vault, scratch = folders(tmp_path)
    # An old export knows the person by their full name; the bridge's current file and tonight's
    # export use the one letter they chose as their WhatsApp name.
    january = {"2026-01-25": [(600, "Pat Example", "january")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, january).encode("utf-8"))
    autumn = {"2026-10-03": [(610, "P", "october")]}
    (vault / "P.md").write_bytes(chat("P", LID, autumn, aliases=[PN], ts=1791000000).encode("utf-8"))
    tonight = dict(autumn, **{"2026-11-17": [(620, "P", "november")]})
    new = chat("P", LID, tonight, aliases=[PN], ts=1795400000)

    export(vault, scratch, {"P.md": new})

    assert names(vault) == ["Pat Example.md"]
    got = messages(vault / "Pat Example.md")
    assert [(who, t) for _, _, who, t in got] == [
        ("Pat Example", "january"), ("Pat Example", "october"), ("Pat Example", "november")]
    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert "# WhatsApp: Pat Example" in text and 'contact: "Pat Example"' in text
    assert moved(vault) == ["P.md"]

    # The next run: the bridge still calls the chat "P", and nothing moves again.
    before = text
    out = export(vault, scratch, {"P.md": new})
    assert names(vault) == ["Pat Example.md"]
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == before
    assert "0 moved aside" in out


def test_a_copy_keyed_only_by_phone_number_is_found(tmp_path):
    vault, scratch = folders(tmp_path)
    old = {"2026-02-01": [(600, "Pat Example", "february")]}
    # An old export with no jid at all, only the phone number.
    text = chat("Pat Example", PN, old).replace(f'jid: "{PN}"\n', "")
    (vault / "Pat Example (old).md").write_bytes(text.encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": NEW_EXPORT})

    assert names(vault) == ["Pat Example.md"]
    assert [t for *_, t in messages(vault / "Pat Example.md")][0] == "february"


def test_a_file_keyed_by_a_lid_alone_stays_apart_from_an_export_keyed_by_its_phone(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault's file is keyed by a LID alone, with a phone number; the export is keyed by that
    # number's phone JID alone. They may be one person's two chats, which the bridge exports
    # apart until their database links them, or two people, when the number passed to someone
    # else: the shared phone alone never folds one into the other.
    old = {"2026-02-01": [(600, "Lee Sample", "february")]}
    before = chat("Lee Sample", LID, old)
    (vault / "Lee Sample.md").write_bytes(before.encode("utf-8"))
    new = {"2026-03-01": [(600, "Pat Example", "march")]}

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

        assert names(vault) == ["Lee Sample.md", "Pat Example.md"] and moved(vault) == []
        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["march"]
        assert (vault / "Lee Sample.md").read_text(encoding="utf-8") == before


def test_a_lid_copy_with_another_phone_stays_apart(tmp_path):
    vault, scratch = folders(tmp_path)
    old = {"2026-02-01": [(600, "Alex Example", "february")]}
    (vault / "Alex Example.md").write_bytes(
        chat("Alex Example", LID, old, phone="15555550999").encode("utf-8"))
    new = {"2026-03-01": [(600, "Pat Example", "march")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    assert names(vault) == ["Alex Example.md", "Pat Example.md"]


def test_a_file_naming_another_lid_beside_the_phone_is_left_alone(tmp_path):
    vault, scratch = folders(tmp_path)
    # The file names the phone-number JID and a LID the export does not hold: it may be another
    # chat's, so the shared phone alone never folds it in.
    both = chat("Alex Example", PN, {"2026-01-01": [(600, "Alex Example", "two chats")]},
                aliases=["99990000999999@lid"])
    (vault / "Alex Example.md").write_bytes(both.encode("utf-8"))
    new = {"2026-11-01": [(600, "You", "one chat")]}

    export(vault, scratch, {"Pat.md": chat("Pat", PN, new, ts=1797500000)})

    assert names(vault) == ["Alex Example.md", "Pat.md"]
    assert (vault / "Alex Example.md").read_text(encoding="utf-8") == both


def test_a_file_that_also_holds_another_chat_is_left_alone(tmp_path):
    vault, scratch = folders(tmp_path)
    other = "99990000999999@lid"
    both = chat("Alex Example", PN, {"2026-01-01": [(600, "Alex Example", "two chats")]},
                aliases=[other], phone=None)
    (vault / "Alex Example.md").write_bytes(both.encode("utf-8"))
    new = chat("Chat with an unknown number", PN, {"2026-11-01": [(600, "You", "one chat")]},
               phone=None)

    export(vault, scratch, {"Chat with an unknown number (WhatsApp) d4e5f6.md": new})

    assert names(vault) == ["Alex Example.md", "Chat with an unknown number (WhatsApp) d4e5f6.md"]
    assert (vault / "Alex Example.md").read_text(encoding="utf-8") == both


def test_untouched_scratch_copies_change_nothing(tmp_path):
    vault, scratch = folders(tmp_path)
    (vault / "….md").write_bytes(PLACEHOLDER_COPY.encode("utf-8"))
    (vault / "Pat Example.md").write_bytes(EARLIER_EXPORT.encode("utf-8"))

    out = export(vault, scratch, {})

    assert names(vault) == ["Pat Example.md", "….md"]
    assert "0 moved aside" in out


def test_a_file_whose_layout_cannot_be_read_back_is_never_rebuilt(tmp_path):
    vault, scratch = folders(tmp_path)
    # A day pasted in out of order by hand: no exporter writes that.
    odd = chat("Pat Example", PN, {"2026-01-01": [(600, "You", "hello")],
                                   "2026-02-01": [(600, "You", "later")]}).replace(
        "## 2026-01-01", "## 2026-03-01")
    (vault / "Pat Example (notes).md").write_bytes(odd.encode("utf-8"))

    out = export(vault, scratch, {"Pat Example.md": NEW_EXPORT})

    assert names(vault) == ["Pat Example (notes).md", "Pat Example.md"]
    assert (vault / "Pat Example (notes).md").read_text(encoding="utf-8") == odd
    assert "left where it is" in out


def test_messages_that_span_several_lines_survive(tmp_path):
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-01-01": [(600, "You", "first line\n\nthird line")]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": NEW_EXPORT})

    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert "**10:00 AM** You: first line\n\nthird line\n\n## 2026-08-11" in text


def test_imessage_copies_combine_too(tmp_path):
    vault = tmp_path / "Vault" / "🤖 AI Chats" / "iMessage"
    (vault / "Groups").mkdir(parents=True)
    (tmp_path / "Vault" / "⚙️ Meta").mkdir()
    scratch = tmp_path / "scratch"

    def imsg(contact, count, days):
        body = "\n\n".join(f"## {d}\n\n" + "\n".join(f"**{clock(m)}** {w}: {t}" for m, w, t in msgs)
                           for d, msgs in sorted(days.items()))
        return ("---\nchat_guids:\n- iMessage;-;+15555550100\n- SMS;-;+15555550100\n"
                f"contact: '{contact}'\nfirst_message: '{min(days)}'\nkind: direct\n"
                f"last_message: '{max(days)}'\nlast_message_ts: 1797000000\nmessage_count: {count}\n"
                f"type: imessage-chat\n---\n\n{body}")

    may = {"2025-05-17": [(250, "Pat Example", "may")]}
    (vault / "+15555550100.md").write_bytes(imsg("+15555550100", 1, may).encode("utf-8"))
    new = imsg("Pat Example", 1, {"2026-11-01": [(600, "You", "november")]})

    export(vault, scratch, {"Pat Example.md": new})

    assert names(vault) == ["Pat Example.md"]
    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["may", "november"]
    assert "message_count: 2" in text and "first_message: '2025-05-17'" in text
    assert not text.endswith("\n")  # the iMessage layout is kept as it was


def imessage_folders(tmp_path: Path):
    vault = tmp_path / "Vault" / "🤖 AI Chats" / "iMessage"
    vault.mkdir(parents=True)
    (tmp_path / "Vault" / "⚙️ Meta").mkdir()
    return vault, tmp_path / "scratch"


def pat_imessage(count: int, body: str) -> str:
    """An iMessage chat file with Pat Example, in the iMessage exporter's layout."""
    return ("---\nchat_guids:\n- iMessage;-;+15555550100\ncontact: 'Pat Example'\nkind: direct\n"
            f"last_message_ts: 1797000000\nmessage_count: {count}\ntype: imessage-chat\n---\n\n"
            + body)


def test_imessage_replies_and_empty_messages_combine_too(tmp_path):
    # The iMessage exporter writes a reply's quote on the line before it, so a day can open with
    # a quote, and a message with no text ends at its colon. A vault copy with both, and with an
    # older day the database no longer has, still takes in the new message.
    vault, scratch = imessage_folders(tmp_path)
    march = ("## 2026-03-01\n\n**10:00 AM** Pat Example: march\n  ↳ ❤️ You reacted\n"
             "**10:30 AM** You: march two\n\n")
    reply = ("## 2026-03-02\n\n> Pat Example: march\n**09:00 AM** You: a reply\n"
             "**09:05 AM** Pat Example:\n  ↳ 👍 You reacted")
    december = "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: december"
    (vault / "Pat Example.md").write_bytes(pat_imessage(4, march + reply).encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": pat_imessage(3, reply + december)})

    combined = pat_imessage(5, march + reply + december)
    assert names(vault) == ["Pat Example.md"]
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == combined
    assert [(d, w, t) for d, _, w, t in messages(vault / "Pat Example.md")] == [
        ("2026-03-01", "Pat Example", "march"), ("2026-03-01", "You", "march two"),
        ("2026-03-02", "You", "a reply"), ("2026-03-02", "Pat Example", ""),
        ("2026-12-15", "Pat Example", "december")]

    out = export(vault, scratch, {"Pat Example.md": pat_imessage(3, reply + december)})

    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == combined
    assert "1 unchanged" in out and "0 moved aside" in out


def test_an_imessage_reply_keeps_its_quote_when_a_message_lands_before_it(tmp_path):
    vault, scratch = imessage_folders(tmp_path)
    day = ("## 2026-03-02\n\n**09:00 AM** You: a question\n%s"
           "> You: a question\n**09:20 AM** Pat Example: the answer")
    aside = "**09:10 AM** Pat Example: an aside\n"
    (vault / "Pat Example.md").write_bytes(pat_imessage(3, day % aside).encode("utf-8"))

    export(vault, scratch, {"Pat Example.md": pat_imessage(2, day % "")})

    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == pat_imessage(3, day % aside)


def test_a_line_that_only_repeats_at_another_time_is_kept(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault copy holds an evening the database no longer has. The same lines come back the
    # next evening, two at the same minute and one 45 minutes later: they are other messages.
    old = {"2026-02-15": [(600, "You", "a message both hold")],
           "2026-03-01": [(1080, "Pat Example", "Ya llegué"), (1260, "Pat Example", "Llegaste bien?"),
                          (1320, "You", "Buenas noches")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, old).encode("utf-8"))
    new = {"2026-02-15": [(600, "You", "a message both hold")],
           "2026-03-02": [(1080, "Pat Example", "Ya llegué"), (1305, "Pat Example", "Llegaste bien?"),
                          (1320, "You", "Buenas noches")],
           "2026-11-01": [(600, "You", "november")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    got = messages(vault / "Pat Example.md")
    assert [(d, s, t) for d, s, _, t in got] == [
        ("2026-02-15", "10:00 AM", "a message both hold"),
        ("2026-03-01", "06:00 PM", "Ya llegué"), ("2026-03-01", "09:00 PM", "Llegaste bien?"),
        ("2026-03-01", "10:00 PM", "Buenas noches"),
        ("2026-03-02", "06:00 PM", "Ya llegué"), ("2026-03-02", "09:45 PM", "Llegaste bien?"),
        ("2026-03-02", "10:00 PM", "Buenas noches"),
        ("2026-11-01", "10:00 AM", "november")]


def test_daylight_saving_time_on_one_side_doubles_no_line(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault copy was written in New York, which runs an hour ahead of Bogota in summer only;
    # tonight's export is written in Bogota. Short lines repeat, one copy keeps stray spacing and
    # an invisible character.
    def days(summer_gap, stray=""):
        d = {}
        for i in range(1, 4):
            d["2026-08-0%d" % i] = [(600 + summer_gap + i, "Pat Example", "summer plan %d%s" % (i, stray)),
                                    (660 + summer_gap + i, "You", "ok" + stray)]
        for i in range(1, 4):
            d["2026-11-2%d" % i] = [(600 + i, "Pat Example", "winter plan %d" % i),
                                    (660 + i, "You", "ok")]
        return d
    ny = days(60, stray=" ​")
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, ny).encode("utf-8"))
    bogota = days(0)
    bogota["2026-12-15"] = [(600, "Pat Example", "december")]

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, bogota, ts=1797500000)})

    got = messages(vault / "Pat Example.md")
    assert len(got) == 13
    assert [(d, s, t) for d, s, _, t in got][:2] == [("2026-08-01", "10:01 AM", "summer plan 1"),
                                                     ("2026-08-01", "11:01 AM", "ok")]


def test_imessage_seen_at_times_in_another_time_zone_double_no_message(tmp_path):
    vault, scratch = imessage_folders(tmp_path)
    # "[seen at …]" is written in the local time zone, so in summer the New York copy shows other
    # times than the Bogota export for the same read message.
    def body(summer_gap):
        days = []
        for date, gap in (("2026-08-01", summer_gap), ("2026-08-02", summer_gap),
                          ("2026-11-21", 0), ("2026-11-22", 0)):
            days.append("## %s\n\n**%s** Pat Example: a question on %s\n**%s** You: an answer on %s "
                        "[seen at %s]" % (date, clock(600 + gap), date, clock(610 + gap), date,
                                          clock(615 + gap)))
        return "\n\n".join(days)
    (vault / "Pat Example.md").write_bytes(pat_imessage(8, body(60)).encode("utf-8"))
    new = body(0) + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: december"

    export(vault, scratch, {"Pat Example.md": pat_imessage(9, new)})

    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == pat_imessage(9, new)


def test_a_vault_file_naming_an_alias_the_export_has_not_learned_yet_is_combined(tmp_path):
    vault, scratch = folders(tmp_path)
    # A fresh database knows the person by phone number only; the vault file at the same path
    # also names their LID.
    old = {"2025-05-01": [(600, "Pat Example", "may history")],
           "2026-12-01": [(600, "You", "december")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, old, aliases=[LID]).encode("utf-8"))
    new = {"2026-12-01": [(600, "You", "december")], "2026-12-15": [(600, "Pat Example", "new")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    assert names(vault) == ["Pat Example.md"]
    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["may history", "december", "new"]
    assert moved(vault) == []


def test_an_imessage_unknown_email_label_never_replaces_a_real_name(tmp_path):
    vault, scratch = imessage_folders(tmp_path)
    def file(contact, body, count):
        return ("---\nchat_guids:\n- iMessage;-;pat@example.com\ncontact: %s\nkind: direct\n"
                "last_message_ts: 1797000000\nmessage_count: %d\ntype: imessage-chat\n---\n\n%s"
                % (contact, count, body))
    (vault / "Pat Example.md").write_bytes(
        file("Pat Example", "## 2026-03-01\n\n**10:00 AM** Pat Example: march", 1).encode("utf-8"))
    unnamed = "Chat with an unknown email address (iMessage) 1a2b3c.md"
    body = ("## 2026-03-01\n\n**10:00 AM** pat@example.com: march\n\n"
            "## 2026-11-01\n\n**10:00 AM** pat@example.com: november")

    export(vault, scratch, {unnamed: file("pat@example.com", body, 2)})

    assert names(vault) == ["Pat Example.md"]
    assert [(w, t) for _, _, w, t in messages(vault / "Pat Example.md")] == [
        ("Pat Example", "march"), ("Pat Example", "november")]


def test_a_name_with_quotes_or_a_colon_is_written_as_valid_yaml(tmp_path):
    vault, scratch = folders(tmp_path)
    # The bridge escapes a quote inside its double-quoted contact field.
    old = chat("Pat Patty Example", PN, {"2026-01-05": [(600, "Pat Patty Example", "january")]})
    old = old.replace('contact: "Pat Patty Example"', 'contact: "Pat \\"Patty\\" Example"')
    old = old.replace("Pat Patty Example", 'Pat "Patty" Example')
    (vault / "Pat -Patty- Example.md").write_bytes(old.encode("utf-8"))
    new = chat("P", LID, {"2026-11-05": [(600, "P", "november")]}, aliases=[PN], ts=1797500000)

    export(vault, scratch, {"P.md": new})

    assert names(vault) == ["Pat -Patty- Example.md"]
    text = (vault / "Pat -Patty- Example.md").read_text(encoding="utf-8")
    assert 'contact: "Pat \\"Patty\\" Example"' in text
    assert '# WhatsApp: Pat "Patty" Example' in text
    assert [w for _, _, w, _ in messages(vault / "Pat -Patty- Example.md")] == ['Pat "Patty" Example'] * 2

    # The iMessage exporter writes plain YAML values, quoting only when it must.
    vault, scratch = imessage_folders(tmp_path / "imessage")
    def file(contact, body):
        return ("---\nchat_guid: iMessage;-;+15555550100\ncontact: %s\nkind: direct\n"
                "last_message_ts: 1797000000\nmessage_count: 1\ntype: imessage-chat\n---\n\n%s"
                % (contact, body))
    (vault / "Pat_ Example.md").write_bytes(
        file("'Pat: Example'", "## 2026-01-05\n\n**10:00 AM** Pat: Example: january").encode("utf-8"))

    export(vault, scratch, {"P.md": file("P", "## 2026-11-05\n\n**10:00 AM** P: november")})

    assert "\ncontact: 'Pat: Example'\n" in (vault / "Pat_ Example.md").read_text(encoding="utf-8")


def test_a_note_above_the_first_day_is_kept_and_never_holds_new_messages_back(tmp_path):
    vault, scratch = folders(tmp_path)
    note = "# WhatsApp: Pat Example\n\nMet at the conference.\n"
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")]})
    (vault / "Pat Example.md").write_bytes(
        old.replace("# WhatsApp: Pat Example\n", note).encode("utf-8"))
    other = chat("Pat Example", LID, {"2026-02-01": [(600, "You", "february")]}, aliases=[PN])
    other = other.replace("# WhatsApp: Pat Example\n", "# WhatsApp: Pat Example\n\nMy notes.\n")
    (vault / "Pat Example (notes).md").write_bytes(other.encode("utf-8"))
    new = {"2026-11-02": [(700, "Pat Example", "november")]}

    out = export(vault, scratch, {"Pat Example.md": chat("Pat Example", LID, new, aliases=[PN],
                                                         ts=1797500000)})

    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert note in text
    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "february", "november"]
    assert (vault / "Pat Example (notes).md").read_text(encoding="utf-8") == other
    assert "left where it is" in out


def test_a_file_saved_with_windows_line_endings_is_combined(tmp_path):
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")]})
    (vault / "Pat Example.md").write_bytes(old.replace("\n", "\r\n").encode("utf-8"))
    new = {"2026-11-02": [(700, "Pat Example", "november")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "november"]


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
                    reason="needs a folder its owner cannot write to")
def test_a_failed_write_leaves_every_copy_where_it_was(tmp_path):
    vault, scratch = folders(tmp_path)
    (vault / "people").mkdir()
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")]})
    (vault / "Pat Example (old).md").write_bytes(old.encode("utf-8"))
    (vault / "people" / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-11-02": [(700, "Pat Example", "november")]}, ts=1797500000)
    shutil.copytree(vault, scratch)
    (scratch / "people" / "Pat Example.md").write_bytes(new.encode("utf-8"))
    (vault / "people").chmod(0o555)  # the result cannot be written
    try:
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                           capture_output=True, text=True, encoding="utf-8")
    finally:
        (vault / "people").chmod(0o755)

    assert r.returncode == 1 and "FAILED" in r.stdout
    assert (vault / "Pat Example (old).md").read_text(encoding="utf-8") == old
    assert moved(vault) == []


def test_a_typed_quote_at_the_end_of_an_imessage_message_stays_with_it(tmp_path):
    vault, scratch = imessage_folders(tmp_path)
    typed = "**10:00 AM** Pat Example: the sign said:\n> no parking after 6\n"
    aside = "**10:05 AM** Pat Example: can you believe it\n"
    day = "## 2026-03-02\n\n" + typed + "%s**10:10 AM** You: wow"
    (vault / "Pat Example.md").write_bytes(pat_imessage(3, day % aside).encode("utf-8"))
    new = day % "" + "\n\n## 2026-12-01\n\n**09:00 AM** You: hi"

    export(vault, scratch, {"Pat Example.md": pat_imessage(3, new)})

    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == pat_imessage(
        4, day % aside + "\n\n## 2026-12-01\n\n**09:00 AM** You: hi")


def test_two_messages_sent_in_one_minute_both_survive_when_each_copy_has_one(tmp_path):
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-02": [(540, "Pat Example", "are you coming tonight?")]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-02": [(540, "Pat Example", "never mind, tomorrow")],
                                   "2026-03-03": [(600, "You", "see you then")]}, ts=1797500000)

    export(vault, scratch, {"Pat Example.md": new})

    assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == [
        "are you coming tonight?", "never mind, tomorrow", "see you then"]


def test_an_attachment_never_stands_in_for_another_kind_sent_the_same_minute(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault copy holds a contact card the database no longer has; tonight's export holds a
    # voice note sent the same minute. A message that opens with a link is text, not an attachment.
    shared = [(540, "Pat Example", "a message both hold")]
    old = {"2026-03-02": shared + [(600, "Pat Example", "[Contact: Sam Example]"),
                                   (610, "Pat Example", "[[Sam Example]] is coming too")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, old).encode("utf-8"))
    new = {"2026-03-02": shared + [(600, "Pat Example", "[Audio]"),
                                   (610, "Pat Example", "[[Lee Sample]] cannot make it tonight")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == [
        "[Audio]", "[Contact: Sam Example]", "[[Lee Sample]] cannot make it tonight",
        "[[Sam Example]] is coming too", "a message both hold"]


def test_two_short_replies_sent_the_same_minute_are_both_kept(tmp_path):
    vault, scratch = folders(tmp_path)
    shared = [(540, "Pat Example", "a message both hold")]
    old = {"2026-03-02": shared + [(600, "Pat Example", "Hola")]}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, old).encode("utf-8"))
    new = {"2026-03-02": shared + [(600, "Pat Example", "Holi")]}

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, new, ts=1797500000)})

    assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == [
        "Hola", "Holi", "a message both hold"]


def test_an_edit_the_merge_cannot_pair_keeps_both_texts_and_the_older_file(tmp_path):
    # Known limit: two lines of one minute and side pair only when alike, so a sender's edit of a
    # short text, or one that changed most of it, cannot be told from two messages (one later deleted
    # for everyone): the text before the edit stays beside the newest one. The file the result
    # replaces is kept whole in the moved folder, no message is lost, and a second run changes nothing.
    shared = (540, "You", "a message both hold")
    for n, (before, after) in enumerate([("docks?", "the old docks at noon"),
                                         ("we meet at the old docks", "change of plans, call me first")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", before)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", after)],
                                       "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert "**%s** Pat Example: %s\n" % (clock(1020), before) in live
            assert "**%s** Pat Example: %s\n" % (clock(1020), after) in live
            assert moved(vault) == ["Pat Example.md"]
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old
            assert text in (None, live)
            text = live


def test_a_members_hand_edit_of_a_messages_words_loses_no_message(tmp_path):
    # Known limit: a message whose words a member typed out or replaced by hand in the chat file
    # leaves the files a sender's edit the merge cannot pair leaves, so both texts show, the file
    # the result replaces is kept whole in the moved folder, and a second run changes nothing.
    shared = (540, "You", "a message both hold")
    for n, (typed, sent) in enumerate([("ok (about the harbour)", "ok"), ("[redacted]", "we meet at the old docks")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", typed)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", sent)],
                                       "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert "**%s** Pat Example: %s\n" % (clock(1020), typed) in live
            assert "**%s** Pat Example: %s\n" % (clock(1020), sent) in live
            assert moved(vault) == ["Pat Example.md"]
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old
            assert text in (None, live)
            text = live


def test_an_edit_of_a_texts_opening_bracketed_word_shows_once(tmp_path):
    # A text a member typed that opens with a bracketed word is text, not an attachment of that
    # kind: its sender's edit of that word, or of its brackets, pairs with it as an edit keeping
    # most of a text does, and the file holding the text before the edit is kept whole in the moved
    # folder (an exporter's attachment line spelled anew holds no other version; a typed text does).
    shared = (540, "You", "a message both hold")
    before = "[Update] the harbour gate opens at 7"
    for n, after in enumerate(["[Reminder] the harbour gate opens at 7", "[Update: the harbour gate opens at 7]"]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", before)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", after)],
                                       "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert live.count("the harbour gate opens at 7") == 1
            assert "**%s** Pat Example: %s\n" % (clock(1020), after) in live
            assert moved(vault) == ["Pat Example.md"]
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old
            assert text in (None, live)
            text = live


@pytest.mark.parametrize("vaults, exports", [
    ("[Image: the harbour at dawn]", "[Image: the harbour at dusk]"),
    ("see you at the harbour at five", "see you at the harbour at six"),
    ("[Voice note]", "[Voice note] the harbour plan for friday"),
    ("[Image]", "[Image: the harbour at dusk]"),
    ("[Undecryptable message: unavailable]", "the harbour plan for friday"),
], ids=["two captions", "two alike texts", "a voice note before its transcript", "a photo with no caption",
        "a message the bridge could not read"])
def test_two_messages_of_one_minute_the_merge_pairs_as_one_both_stay_in_the_vault(tmp_path, vaults, exports):
    # Known limit: two messages one sender sent in one minute, each copy holding one (the export
    # lacks one its sender deleted for everyone, the vault's file the one written after it), read
    # as one message's two versions, as their texts pair. The newest shows, and the file holding the
    # other is kept whole in the moved folder: a text, a caption or transcript, and also a line with
    # no text of its own (an attachment's bare line, the marker for a message the bridge could not
    # read). No message leaves the vault, and a second run changes nothing.
    vault, scratch = folders(tmp_path)
    shared = (540, "You", "a message both hold")
    old = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", vaults)]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", exports)],
                                   "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "**%s** Pat Example: %s\n" % (clock(1020), exports) in live
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert "**%s** Pat Example: %s\n" % (clock(1020), vaults) in kept.read_text(encoding="utf-8")
        assert text in (None, live)
        text = live


def test_an_export_kept_aside_never_replaces_one_kept_before(tmp_path):
    # An export the merge cannot combine (it names no chat) beside a vault file holding more
    # messages is kept aside in the moved folder under a name of its own: a later run's export
    # never replaces one kept before, and one already kept there is not kept again.
    vault, scratch = folders(tmp_path)
    full = chat("Pat Example", PN, {"2026-03-01": [(540 + i, "Pat Example", "march line %d" % i) for i in range(6)]})
    (vault / "Pat Example.md").write_bytes(full.encode("utf-8"))

    def unnamed(days, ts):
        return chat("Pat Example", PN, days, phone="", ts=ts).replace('jid: "%s"\n' % PN, "")
    first = unnamed({"2026-03-01": [(540, "Pat Example", "march line 0")]}, 1797400000)
    second = unnamed({"2026-03-01": [(540, "Pat Example", "march line 0")],
                      "2026-12-15": [(600, "You", "a new line from tonight")]}, 1797500000)
    for text in (first, second, second):
        out = export(vault, scratch, {"Pat Example.md": text})

        assert "1 kept" in out
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == full
    root = vault.parent.parent / "⚙️ Meta" / "Export merge moved"
    assert sorted(p.read_text(encoding="utf-8") for p in root.rglob("*.md")) == sorted([first, second])


def test_two_texts_opening_with_one_bracketed_word_sent_in_one_minute_both_stay(tmp_path):
    # Two messages one sender sent in one minute that open with the same typed bracketed word, each
    # copy holding one, are two texts, not two renderings of one attachment: both stay.
    vault, scratch = folders(tmp_path)
    shared = (540, "You", "a message both hold")
    old = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", "[Update] the harbour gate opens at 7")]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [shared, (1020, "Pat Example", "[Update] lunch moves to the pier")],
                                   "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "**%s** Pat Example: [Update] the harbour gate opens at 7\n" % clock(1020) in live
        assert "**%s** Pat Example: [Update] lunch moves to the pier\n" % clock(1020) in live
        assert text in (None, live)
        text = live


def test_another_chats_file_at_the_exports_path_is_moved_aside_never_overwritten(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault's Pat Example.md belongs to another chat (an old id nothing links to this number),
    # which has nothing new tonight; the exporter gives this chat that name.
    other = chat("Pat Example", "88880000111122@lid", {"2026-01-05": [(600, "Pat Example", "other")]},
                 phone="")
    (vault / "Pat Example.md").write_bytes(other.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-11-02": [(700, "Pat Example", "november")]}, ts=1797500000)

    export(vault, scratch, {"Pat Example.md": new})

    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["november"]
    assert moved(vault) == ["Pat Example.md"]
    kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
    assert kept.read_text(encoding="utf-8") == other


def test_two_members_sending_the_same_words_the_same_minute_both_stay(tmp_path):
    # A group's vault copy holds one member's line; tonight's export (a re-paired phone whose
    # history starts between the two) holds another member's same words that minute.
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"

    def group_chat(days, ts):
        return chat("Group Example", group, days, phone=None, chat_type="group", ts=ts)

    (vault / "Group Example.md").write_bytes(group_chat(
        {"2026-03-01": [(600, "Bob Example", "Happy birthday!"), (700, "You", "thanks")]},
        1797000000).encode("utf-8"))
    tonight = group_chat(
        {"2026-03-01": [(600, "Ana Example", "Happy birthday!"), (700, "You", "thanks")]},
        1797100000)

    export(vault, scratch, {"Group Example.md": tonight})
    got = sorted((who, text) for _, _, who, text in messages(vault / "Group Example.md"))
    assert got == [("Ana Example", "Happy birthday!"), ("Bob Example", "Happy birthday!"),
                   ("You", "thanks")]

    before = (vault / "Group Example.md").read_text(encoding="utf-8")
    shutil.rmtree(scratch)
    out = export(vault, scratch, {"Group Example.md": tonight})  # the next scheduled run
    assert (vault / "Group Example.md").read_text(encoding="utf-8") == before
    assert "0 moved aside" in out


@pytest.mark.parametrize("in_vault,in_export", [
    ("Bob Example", "Unknown member 1a2b3c"),
    ("Unknown member 1a2b3c", "Ana Example"),
    ("Unknown member aaaaaa", "Unknown member bbbbbb"),
])
def test_same_words_in_one_minute_under_a_member_id_stay_two_messages(tmp_path, in_vault, in_export):
    # A re-paired export labels a member it has no name for by an id; one short line in common is
    # no proof that the id and the other label are one member.
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"

    def group_chat(who, ts):
        return chat("Group Example", group, {"2026-03-01": [(600, who, "Happy birthday!"),
                                                           (700, "You", "thanks")]},
                    phone=None, chat_type="group", ts=ts)

    (vault / "Group Example.md").write_bytes(group_chat(in_vault, 1797000000).encode("utf-8"))
    export(vault, scratch, {"Group Example.md": group_chat(in_export, 1797100000)})
    got = sorted((who, text) for _, _, who, text in messages(vault / "Group Example.md"))
    assert got == sorted([(in_vault, "Happy birthday!"), (in_export, "Happy birthday!"),
                          ("You", "thanks")])


def test_a_label_pairing_shown_twice_keeps_the_file_it_replaces(tmp_path):
    # Two members who send the same words in one minute twice look like one member under two
    # names. The merge reads them as one, so the vault file it replaces is kept whole.
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"

    def group_chat(who, ts):
        return chat("Group Example", group, {
            "2026-03-01": [(600, who, "Happy birthday!"), (700, "You", "thanks")],
            "2026-03-02": [(600, who, "jajaja"), (700, "You", "ok")]},
            phone=None, chat_type="group", ts=ts)

    (vault / "Group Example.md").write_bytes(group_chat("Bob Example", 1797000000).encode("utf-8"))
    export(vault, scratch, {"Group Example.md": group_chat("Ana Example", 1797100000)})
    assert len(moved(vault)) == 1
    root = vault.parent.parent / "⚙️ Meta" / "Export merge moved"
    kept = [m for p in root.rglob("*.md") for m in messages(p)]
    assert {(who, text) for _, _, who, text in kept} >= {("Bob Example", "Happy birthday!"),
                                                         ("Bob Example", "jajaja")}


def test_one_shared_short_line_never_doubles_two_members_histories(tmp_path):
    # The vault names two members; the export labels them by ids. Both sent the same words at
    # 10:00, so one exact pairing crosses the members: their other lines still pair each name
    # with its own id, and the chat shows every message once.
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"
    ana, bob = "Unknown member aaaaaa", "Unknown member bbbbbb"

    def group_chat(a, b, first, ts):
        days = {"2026-03-01": [(500, a, "the first line Ana wrote about the plan"),
                               (501, a, "the second line Ana wrote about the plan"),
                               (502, b, "the first line Bob wrote about the plan"),
                               (503, b, "the second line Bob wrote about the plan"),
                               (600, first, "Happy birthday!"),
                               (600, b if first == a else a, "Happy birthday!")]}
        return chat("Group Example", group, days, phone=None, chat_type="group", ts=ts)

    (vault / "Group Example.md").write_bytes(
        group_chat("Ana Example", "Bob Example", "Ana Example", 1797000000).encode("utf-8"))
    tonight = group_chat(ana, bob, bob, 1797100000)
    export(vault, scratch, {"Group Example.md": tonight})
    assert len(messages(vault / "Group Example.md")) == 6

    before = (vault / "Group Example.md").read_text(encoding="utf-8")
    out = export(vault, scratch, {"Group Example.md": tonight})
    assert (vault / "Group Example.md").read_text(encoding="utf-8") == before
    assert "0 moved aside" in out


def test_a_member_the_export_shows_under_two_ids_shows_once(tmp_path):
    # The vault names a member; tonight's export labels half her lines by one id and half by
    # another (a phone-number sender and a LID sender), as many under each.
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"

    def group_chat(label, ts):
        days = {"2026-03-01": [(500 + k, label(k), "the line number %d Ana wrote about the plan" % k)
                               for k in range(6)]}
        return chat("Group Example", group, days, phone=None, chat_type="group", ts=ts)

    (vault / "Group Example.md").write_bytes(
        group_chat(lambda k: "Ana Example", 1797000000).encode("utf-8"))
    tonight = group_chat(lambda k: "Unknown member aaaaaa" if k < 3 else "Unknown member a1a1a1",
                         1797100000)
    export(vault, scratch, {"Group Example.md": tonight})
    assert len(messages(vault / "Group Example.md")) == 6

    before = (vault / "Group Example.md").read_text(encoding="utf-8")
    out = export(vault, scratch, {"Group Example.md": tonight})
    assert (vault / "Group Example.md").read_text(encoding="utf-8") == before
    assert "0 moved aside" in out


@pytest.mark.skipif(not hasattr(os, "chflags") or not hasattr(stat, "UF_IMMUTABLE")
                    or os.geteuid() == 0, reason="needs a file its owner cannot replace")
def test_a_result_that_cannot_be_put_in_place_moves_nothing(tmp_path):
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    placeholder = chat("…", LID, {"2026-02-01": [(600, "…", "february")]}, aliases=[PN])
    (vault / "….md").write_bytes(placeholder.encode("utf-8"))
    new = chat("Pat Example", LID, {"2026-11-02": [(700, "Pat Example", "november")]}, aliases=[PN],
               ts=1797500000)
    shutil.copytree(vault, scratch)
    (scratch / "Pat Example.md").write_bytes(new.encode("utf-8"))
    os.chflags(vault / "Pat Example.md", stat.UF_IMMUTABLE)  # locked in Finder
    try:
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                           capture_output=True, text=True, encoding="utf-8")
    finally:
        os.chflags(vault / "Pat Example.md", 0)

    assert r.returncode == 1 and "FAILED" in r.stdout
    assert names(vault) == ["Pat Example.md", "….md"]
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == old
    assert moved(vault) == []
    assert not [p.name for p in vault.iterdir() if p.name.startswith(".merge-")]


@pytest.mark.skipif(sys.platform == "win32", reason="needs a file size limit")
def test_an_attachment_that_cannot_be_copied_holds_back_no_chat_and_leaves_no_part(tmp_path):
    import resource
    import signal

    vault, scratch = folders(tmp_path)
    big = bytes(range(256)) * 1200  # 300 KB
    written = {"Ana Example.md": chat("Ana Example", PN, {"2026-11-02": [(700, "You", "ana")]}),
               "Attachments/0A1B-video.mov": big,
               "Zed Example.md": chat("Zed Example", "15555550199@s.whatsapp.net",
                                      {"2026-11-02": [(700, "You", "zed")]}, phone="15555550199")}
    shutil.copytree(vault, scratch)
    for name, data in written.items():
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        (scratch / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

    def full_disk():  # a file stops growing at 100 KB, as on a full disk
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (100_000, 100_000))

    r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                       capture_output=True, text=True, encoding="utf-8", preexec_fn=full_disk)

    assert r.returncode == 1 and "FAILED" in r.stdout, r.stdout + r.stderr
    assert names(vault) == ["Ana Example.md", "Zed Example.md"]
    assert not list((vault / "Attachments").iterdir()) if (vault / "Attachments").exists() else True

    out = export(vault, scratch, {"Attachments/0A1B-video.mov": big})

    assert (vault / "Attachments" / "0A1B-video.mov").read_bytes() == big
    assert "1 new" in out


def test_an_attachment_an_earlier_run_cut_short_is_copied_again(tmp_path):
    vault, scratch = folders(tmp_path)
    whole = bytes(range(256)) * 40
    (vault / "media").mkdir()
    (vault / "media" / "a.jpg").write_bytes(whole[:1000])

    export(vault, scratch, {"media/a.jpg": whole})

    assert (vault / "media" / "a.jpg").read_bytes() == whole


def test_one_afternoon_written_in_another_time_zone_doubles_no_line(tmp_path):
    vault, scratch = folders(tmp_path)
    # The vault copy was written in New York (an hour ahead of Bogota in summer) and holds a
    # single summer afternoon; the rest of the chat is winter, when both clocks agree.
    def days(summer_gap):
        d = {"2026-08-01": [(900 + summer_gap + i, "Pat Example", "summer plan number %d" % i)
                            for i in range(1, 4)]}
        for i in range(1, 5):
            d["2026-11-2%d" % i] = [(600 + i, "Pat Example", "winter plan %d" % i)]
        return d
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, days(60)).encode("utf-8"))
    bogota = days(0)
    bogota["2026-12-15"] = [(600, "Pat Example", "december")]

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, bogota, ts=1797500000)})

    got = [t for *_, t in messages(vault / "Pat Example.md")]
    assert len(got) == len(set(got)) == 8


def test_one_evening_an_old_export_dated_the_next_day_doubles_no_line(tmp_path):
    vault, scratch = folders(tmp_path)
    # The old exporter dated messages sent after 7 PM in Bogota by the next day (the UTC day with
    # the local hour); only one evening of this chat falls that late.
    def days(evening_day):
        d = {evening_day: [(1260 + i, "Pat Example", "evening plan number %d" % i) for i in range(1, 4)]}
        for i in range(1, 5):
            d["2026-02-1%d" % i] = [(600 + i, "Pat Example", "morning plan %d" % i)]
        return d
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, days("2026-03-05")).encode("utf-8"))
    tonight = days("2026-03-04")
    tonight["2026-12-15"] = [(600, "Pat Example", "december")]

    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, tonight, ts=1797500000)})

    got = [t for *_, t in messages(vault / "Pat Example.md")]
    assert len(got) == len(set(got)) == 8


def test_a_name_without_its_accents_or_with_an_initial_never_replaces_the_fuller_one(tmp_path):
    for fuller, short in [("Inés Ejemplo", "Ines"), ("Pat Example", "Pat E.")]:
        vault, scratch = folders(tmp_path / short)
        old = chat(fuller, PN, {"2026-01-05": [(600, fuller, "january")]})
        (vault / (fuller + ".md")).write_bytes(old.encode("utf-8"))
        new = chat(short, LID, {"2026-11-05": [(600, short, "november")]}, aliases=[PN], ts=1797500000)

        export(vault, scratch, {short + ".md": new})

        assert names(vault) == [fuller + ".md"]
        assert 'contact: "%s"' % fuller in (vault / (fuller + ".md")).read_text(encoding="utf-8")


def test_a_vault_file_that_does_not_read_back_keeps_its_messages_in_the_chat(tmp_path):
    for counted in (True, False):
        vault, scratch = folders(tmp_path / str(counted))
        old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")],
                                       "2026-02-05": [(600, "You", "february")]})
        old = old.replace("## 2026-02-05\n\n", "## 2026-02-05\n")  # a blank line removed by hand
        if not counted:
            old = old.replace("message_count: 2\n", "")
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-11-02": [(700, "Pat Example", "november")]},
                   ts=1797500000)

        export(vault, scratch, {"Pat Example.md": new})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "february",
                                                                       "november"]
        assert moved(vault) == ["Pat Example.md"]  # the file as it was

        export(vault, scratch, {"Pat Example.md": new})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat Example.md"]


def test_a_note_that_quotes_a_message_stays_when_its_file_does_not_read_back(tmp_path):
    # The result is built anew at the path of a file that does not read back exactly; the note
    # above its first day comes along as written, a line in it that reads like a message too.
    vault, scratch = folders(tmp_path)
    note = "# WhatsApp: Pat Example\n\nWhat was agreed:\n**%s** Pat Example: january\n" % clock(600)
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")],
                                   "2026-02-05": [(600, "You", "february")]})
    old = old.replace("# WhatsApp: Pat Example\n", note).replace("## 2026-02-05\n\n", "## 2026-02-05\n")
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-11-02": [(700, "Pat Example", "november")]}, ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert note in (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "february", "november"]
        assert moved(vault) == ["Pat Example.md"]


def test_a_day_whose_heading_was_edited_stays_in_the_live_file(tmp_path):
    # A member edited the first day's heading of a file that does not read back exactly, and the
    # export lacks that day: its lines stay in the live file as written, the message line too.
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-01-05": [(600, "Pat Example", "january")],
                                   "2026-02-05": [(600, "You", "february")]})
    old = old.replace("## 2026-01-05\n", "## 2026-01-05 (first call)\n").replace("## 2026-02-05\n\n", "## 2026-02-05\n")
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-11-02": [(700, "Pat Example", "november")]}, ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        text = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "## 2026-01-05 (first call)\n\n**%s** Pat Example: january\n" % clock(600) in text
        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "february", "november"]
        assert moved(vault) == ["Pat Example.md"]


def test_a_day_heading_edited_by_hand_loses_no_message(tmp_path):
    # Known limit: a day heading a member edited or removed by hand no longer reads as that day's,
    # so its messages read as the day before's or the day the heading names (or, under the first
    # heading, as part of the note above it) and can show twice once the export holds that day.
    # No message of either copy is lost, and a second run changes nothing.
    days = {"2026-01-05": [(600, "Pat Example", "january")],
            "2026-02-05": [(660, "You", "february")],
            "2026-03-05": [(720, "Pat Example", "a line from march")]}
    later = dict(days, **{"2026-11-02": [(700, "Pat Example", "november")]})
    for n, (heading, edited) in enumerate([("## 2026-02-05\n", "## 2026-02-05 (first call)\n"),
                                           ("## 2026-02-05\n", "## 2026-02-05 \n"),
                                           ("## 2026-02-05\n", "### 2026-02-05\n"),
                                           ("## 2026-02-05\n", "## 2026-02-06\n"),
                                           ("## 2026-02-05\n\n", ""),
                                           ("## 2026-01-05\n", "## 2026-01-05 (first call)\n")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, days)
        assert heading in old
        (vault / "Pat Example.md").write_bytes(old.replace(heading, edited).encode("utf-8"))
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, later, ts=1797500000)})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert all("**%s** %s: %s" % (clock(m), who, line) in live
                       for msgs in later.values() for m, who, line in msgs)
            assert text in (None, live)
            text = live


def test_a_morning_under_a_day_heading_edited_by_hand_stays_a_message(tmp_path):
    # In a direct chat a message line more than an hour earlier than the message above it is text
    # (a pasted agenda), so a morning's messages under a day heading a member edited or removed by
    # hand read as lines of the evening message before. The export holds that evening message but
    # not the morning (its sender deleted it for everyone): the morning stays a message of its
    # own, on the day the edited heading names, or the first day it can be on (the day after the
    # evening's) when the heading is gone, in the chat's file or from a copy elsewhere. Nothing
    # shows twice, and a second run changes nothing.
    evening = (1020, "Pat Example", "an evening line before the edited heading")
    morning = (540, "Pat Example", "a morning line under an edited heading")
    december = (1020, "Pat Example", "a december line after the edit")
    tonight = (600, "You", "a new line from tonight")
    days = {"2026-03-01": [evening], "2026-03-02": [morning], "2026-12-01": [december]}
    edits = [("## 2026-03-02\n", "## 2026-03-02 (Monday)\n"), ("## 2026-03-02\n", "## 2026-03-02 \n"),
             ("## 2026-03-02\n", "### 2026-03-02\n"), ("## 2026-03-02\n\n", "")]
    for n, (heading, edited) in enumerate(edits):
        for held in (False, True):  # the export lacks the morning, or holds it on its own day
            for where in ("Pat Example.md", "Archive/Pat Example.md"):
                vault, scratch = folders(tmp_path / ("%d-%d-%d" % (n, held, len(where))))
                old = chat("Pat Example", PN, days)
                assert heading in old
                (vault / where).parent.mkdir(parents=True, exist_ok=True)
                (vault / where).write_bytes(old.replace(heading, edited).encode("utf-8"))
                if where != "Pat Example.md":
                    plain = {"2026-03-01": [evening], "2026-12-01": [december]}
                    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, plain).encode("utf-8"))
                written = {"2026-03-01": [evening], "2026-12-01": [december], "2026-12-15": [tonight]}
                if held:
                    written["2026-03-02"] = [morning]
                new = chat("Pat Example", PN, written, ts=1797500000)
                text = None
                for _ in range(2):
                    export(vault, scratch, {"Pat Example.md": new})

                    live = vault / "Pat Example.md"
                    found = messages(live)
                    assert sorted(t for *_, t in found) == sorted(m[2] for m in (evening, morning, december, tonight))
                    assert ("2026-03-02", clock(540), "Pat Example", morning[2]) in found
                    assert names(vault) == ["Pat Example.md"]
                    assert text in (None, live.read_text(encoding="utf-8"))
                    text = live.read_text(encoding="utf-8")


def test_an_export_whose_message_holds_a_dated_line_is_combined(tmp_path):
    # A message's text can hold a line that reads as a day heading (a pasted note's "## 2026-01-05").
    # The export still reads back, so the vault's older messages are combined into it. The result
    # writes such a line with a backslash before it (Markdown shows the line itself), so the file
    # reads back too and a second run changes nothing. A dated line no exporter could write as a
    # day is text: one out of its layout, out of order, or after the chat's last message (which the
    # frontmatter names), even with a blank line before it and a message line under it.
    shared = {"2026-11-02": [(700, "Pat Example", "a shared line")]}
    older = dict(shared, **{"2026-03-01": [(600, "Pat Example", "an older line the export lacks")]})
    notes = "notes from the planning call for the gala"
    pasted = [(notes + "\n## 2026-01-05\nkickoff with the venue team at noon", True),
              (notes + "\n\n## 2026-01-05\n\n**10:00 AM** Panel: a panel on the future of the gala", True),
              (notes + "\n\n## 2027-01-05\n\nkickoff with the venue team at noon", True),
              (notes + "\n\n## 2027-01-05\n\n**10:00 AM** Panel: a panel on the future of the gala", True)]
    for n, (text, escaped) in enumerate(pasted):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, older).encode("utf-8"))
        new = chat("Pat Example", PN, dict(shared, **{"2026-12-15": [(1200, "Pat Example", text)]}),
                   ts=1797500000)
        shown = text.replace("\n## 20", "\n\\## 20") if escaped else text
        live = None
        for _ in range(2):
            out = export(vault, scratch, {"Pat Example.md": new})

            got = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert "an older line the export lacks" in got and "a shared line" in got
            assert "**%s** Pat Example: %s\n" % (clock(1200), shown) in got
            assert "not combined" not in out and names(vault) == ["Pat Example.md"] and moved(vault) == []
            assert live in (None, got)
            live = got


def test_a_note_with_a_dated_heading_above_the_first_day_is_kept_whole(tmp_path):
    # A member's note above the first day can hold a dated heading of its own with no message under
    # it ("## 2025-11-20" and a line of text): it stays part of the note, as written, whether the
    # file reads back exactly or not (a blank line taken out by hand).
    note = "Notes from our calls with Pat:\n\n## 2025-11-20\n\nTalked about the venue for the spring gala.\n\n"
    older = {"2026-03-01": [(600, "Pat Example", "an older line the export lacks")]}
    new = chat("Pat Example", PN, {"2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    for odd in (False, True):
        vault, scratch = folders(tmp_path / str(odd))
        old = chat("Pat Example", PN, older).replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
        if odd:
            old = old.replace("## 2026-03-01\n\n", "## 2026-03-01\n")
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            text = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert "\n# WhatsApp: Pat Example\n\n" + note + "## 2026-03-01\n\n" in text
            assert [t for *_, t in messages(vault / "Pat Example.md")] == [
                "an older line the export lacks", "a new line from tonight"]
            assert moved(vault) == (["Pat Example.md"] if odd else [])


def test_a_pasted_message_line_its_sender_edits_loses_no_message(tmp_path):
    # Known limit: a message can paste lines in the exporters' own message form (an agenda's
    # "**10:00 AM** Panel: ..."), which in a direct chat read as its text. When its sender then edits
    # one of them, the copy's older text holds a message line the export's does not, and no read can
    # tell it from a message under a day heading a member removed by hand that the export no longer
    # holds. So it comes back as a message of its own, on the day after. The live file shows the
    # newest export's text, a line both texts hold stays text, the older file is kept whole among
    # the moved copies, no message is lost, and a second run changes nothing.
    old_agenda = "agenda for the gala:\n**10:00 AM** Panel: the future of events\n**11:30 AM** Lunch: at the terrace"
    new_agenda = old_agenda.replace("**10:00 AM** Panel", "**10:30 AM** Panel")
    march = (600, "Pat Example", "a line from march")
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [march], "2026-12-01": [(1020, "Pat Example", old_agenda)]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-12-01": [(1020, "Pat Example", new_agenda)],
                                   "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "**%s** Pat Example: %s\n" % (clock(1020), new_agenda) in live
        assert "## 2026-12-02\n\n**10:00 AM** Panel: the future of events\n" in live
        assert live.count("the future of events") == 2 and live.count("at the terrace") == 1
        assert "a line from march" in live and "a new line from tonight" in live
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert text in (None, live)
        text = live


def test_a_pasted_note_with_later_dates_keeps_the_chats_own_days(tmp_path):
    # A message can paste a note whose lines read as day headings of later dates ("## 2027-01-05"),
    # with a blank line around them, and even a line in the exporters' message form under one. An
    # exporter writes each day once and in order, from the chat's first message to its last (which
    # its frontmatter names), so these lines are text of their message: the chat keeps its own days
    # and every message shows once, whether the vault holds older history or the exporter's own file,
    # the pasting message is a day's last or not, a new day comes, or the message is then deleted for
    # everyone (the vault keeps it).
    trip = "plan for the trip\n\n## 2027-01-05\n\nflight at nine\n\n## 2027-01-06\n\nmuseum in the morning"
    panel = "notes from the planning call for the gala\n\n## 2027-01-05\n\n**10:00 AM** Panel: a panel on the gala"
    march = {"2026-03-01": [(600, "Pat Example", "an older line from march")]}
    d16 = {"2026-12-16": [(660, "Pat Example", "see you at the airport")]}
    d17 = {"2026-12-17": [(600, "Pat Example", "a line from the seventeenth")]}
    d18 = {"2026-12-18": [(600, "Pat Example", "a line from the eighteenth")]}
    for n, paste in enumerate((trip, panel)):
        pasted = (720, "Pat Example", paste)
        for last in (False, True):  # the pasting message is followed by later days, or the chat's last
            if last:
                first = dict(d16, **{"2026-12-17": [d17["2026-12-17"][0], pasted]})
                gone = dict(d16, **d17, **d18)
            else:
                first = dict({"2026-12-15": [pasted, (750, "You", "the trip plan sounds lovely")]}, **d16, **d17)
                gone = dict({"2026-12-15": [(750, "You", "the trip plan sounds lovely")]}, **d16, **d17, **d18)
            runs = [dict(first, **d18), dict(first, **d18), gone, gone]
            for own in (False, True):  # the vault holds older history, or the exporter's own file
                vault, scratch = folders(tmp_path / ("%d-%d-%d" % (n, last, own)))
                seed = chat("Pat Example", PN, first if own else march)
                (vault / "Pat Example.md").write_bytes(seed.encode("utf-8"))
                every = dict(first, **d18) if own else dict(march, **first, **d18)
                text = None
                for k, written in enumerate(runs):
                    export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, written, ts=1797500000 + k // 2)})

                    live = (vault / "Pat Example.md").read_text(encoding="utf-8")
                    heads = [x[3:] for x in live.split("\n") if x.startswith("## ")]
                    assert heads == sorted(every) and "last_message: 2026-12-18\n" in live
                    for msgs in every.values():
                        for m, who, words in msgs:
                            assert live.count("**%s** %s: %s\n" % (clock(m), who, words.split("\n")[0])) == 1
                    assert live.count(paste.split("\n")[-1]) == 1
                    if k in (1, 3):
                        assert live == text
                    text = live


def test_a_pasted_dated_line_keeps_the_lines_under_it_in_every_read(tmp_path):
    # An older pipeline wrote a message's pasted "## 2026-01-05" as it is, with no blank line around
    # it. It is a line of its message in every read, so the message stays whole and the messages
    # after it keep their day, whether the export still holds that day or no longer does.
    pasted = "notes from the planning call\n## 2026-01-05\nkickoff with the venue"
    dec = {"2026-12-01": [(1020, "Pat Example", "a line from december one")],
           "2026-12-17": [(990, "Pat Example", "a line from december"), (1000, "Pat Example", pasted),
                          (1010, "Pat Example", "a later line the same day")]}
    d18 = {"2026-12-18": [(600, "Pat Example", "a line from the eighteenth")]}
    whole = re.compile(r"## 2026-12-17\n\n\*\*04:30 PM\*\* Pat Example: a line from december\n"
                       r"\*\*04:40 PM\*\* Pat Example: notes from the planning call\n\\?## 2026-01-05\n"
                       r"kickoff with the venue\n\*\*04:50 PM\*\* Pat Example: a later line the same day\n")
    for held in (True, False):  # the export still holds December 17, or no longer does
        vault, scratch = folders(tmp_path / str(held))
        (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, dec).encode("utf-8"))
        written = dict(dec if held else {"2026-12-01": dec["2026-12-01"]}, **d18)
        new = chat("Pat Example", PN, written, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert whole.search(live) and live.count("a later line the same day") == 1
            assert [x for x in live.split("\n") if x.startswith("## ")] == ["## 2026-12-01", "## 2026-12-17", "## 2026-12-18"]
            assert text in (None, live)
            text = live


def test_a_morning_under_an_edited_heading_is_never_taken_for_another_days_message(tmp_path):
    # Under a day heading a member edited or removed by hand, a morning's message reads as a line of
    # the evening message before and comes back as a message of its own (see
    # test_a_morning_under_a_day_heading_edited_by_hand_stays_a_message). When the export lacks it
    # but holds a different message with the same words at the same time on a later day, the two are
    # different messages: both stay, and a second run changes nothing.
    evening = (1020, "Pat Example", "an evening line")
    morning = (540, "Pat Example", "ok see you then")
    days = {"2026-03-01": [evening], "2026-03-02": [morning]}
    for n, (heading, edited) in enumerate([("## 2026-03-02\n", "## 2026-03-02 (Monday)\n"), ("## 2026-03-02\n\n", "")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, days)
        assert heading in old
        (vault / "Pat Example.md").write_bytes(old.replace(heading, edited).encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [evening], "2026-03-05": [morning]}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = vault / "Pat Example.md"
            found = messages(live)
            assert ("2026-03-02", clock(540), "Pat Example", "ok see you then") in found
            assert ("2026-03-05", clock(540), "Pat Example", "ok see you then") in found
            assert text in (None, live.read_text(encoding="utf-8"))
            text = live.read_text(encoding="utf-8")


def test_a_morning_under_an_edited_heading_survives_a_newer_text_of_the_message_above(tmp_path):
    # In a direct chat a message line more than an hour earlier than the message above it is text,
    # so a morning under a day heading a member edited, removed or typed a line under reads as text
    # of the evening message before. When the export no longer holds that morning (deleted for
    # everyone) and holds a newer text of the evening message (a voice note's transcript, its
    # sender's edit), the morning still comes back on its own day, the evening shows its newest
    # text, the older file is kept whole among the moved copies, and a second run changes nothing.
    morning = "a morning line under the trip heading"
    voice = ("[Voice note]", "[Voice note] meet me at the platform at five")
    edit = ("meet me at the platform at five, ok?", "meet me at the platform at five, ok")
    for n, ((before, after), (heading, by_hand)) in enumerate([
            (voice, ("## 2026-03-02\n", "## 2026-03-02 (Monday)\n")),
            (edit, ("## 2026-03-02\n", "## 2026-03-02 (Monday)\n")),
            (voice, ("## 2026-03-02\n\n", "")),
            (voice, ("## 2026-03-02\n\n", "## 2026-03-02\n\n(the day of the trip)\n"))]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(1020, "Pat Example", before)],
                                       "2026-03-02": [(540, "Pat Example", morning)],
                                       "2026-12-01": [(600, "You", "a line from december one")]})
        old = old.replace(heading, by_hand, 1)
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(1020, "Pat Example", after)],
                                       "2026-12-01": [(600, "You", "a line from december one")],
                                       "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert "## 2026-03-02\n\n**%s** Pat Example: %s\n" % (clock(540), morning) in live
            assert "**%s** Pat Example: %s\n" % (clock(1020), after) in live
            assert "**%s** Pat Example: %s\n" % (clock(1020), before) not in live
            assert "a line from december one" in live and "a new line from tonight" in live
            assert moved(vault) == ["Pat Example.md"]
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old
            assert text in (None, live)
            text = live


def test_a_file_whose_days_were_moved_by_hand_keeps_each_message_on_its_day(tmp_path):
    # A member's file whose days are out of date order (a day moved by hand) does not read back
    # exactly. Read with every one of its day headings, each message stays on its own day: none is
    # lost, none shows twice, and the file keeps a copy in the moved folder.
    moved_day = (1020, "Pat Example", "a line from the day moved by hand")
    other_day = (1020, "Pat Example", "a line from the day it was moved above")
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [moved_day], "2026-12-01": [other_day]})
    a = "## 2026-03-01\n\n**%s** Pat Example: a line from the day moved by hand\n" % clock(1020)
    b = "## 2026-12-01\n\n**%s** Pat Example: a line from the day it was moved above\n" % clock(1020)
    assert a + "\n" + b in old
    old = old.replace(a + "\n" + b, b + "\n" + a)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-12-01": [other_day], "2026-12-15": [(600, "You", "a new line from tonight")]},
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = vault / "Pat Example.md"
        assert messages(live) == [("2026-03-01", clock(1020), "Pat Example", "a line from the day moved by hand"),
                                  ("2026-12-01", clock(1020), "Pat Example", "a line from the day it was moved above"),
                                  ("2026-12-15", clock(600), "You", "a new line from tonight")]
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert text in (None, live.read_text(encoding="utf-8"))
        text = live.read_text(encoding="utf-8")


def test_an_older_file_holding_a_pasted_day_in_the_chats_range_doubles_no_message(tmp_path):
    # A message can paste lines in a chat file's own layout: a day heading with a date in the chat's
    # range over a message line. An exporter writes each day once and in order, so in an export the
    # pasted heading is text. An older file holding the same message unescaped reads that way too
    # when the pasted date is one of the chat's days; with another date it reads two ways, and the
    # reading that matches the export is its own (a copy of it is kept). Either way no message shows
    # twice and none is lost.
    first = (1020, "Pat Example", "a line from the first day")
    for date, kept in (("2026-03-01", []), ("2026-03-03", ["Pat Example.md"])):
        paste = ("here is what you said:\n\n## %s\n\n**%s** Pat Example: a line from the first day"
                 % (date, clock(1020)))
        days = {"2026-03-01": [first],
                "2026-03-05": [(600, "You", paste), (660, "Pat Example", "thanks for the reminder")]}
        vault, scratch = folders(tmp_path / date)
        old = chat("Pat Example", PN, days)
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]}),
                   ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert live.count("Pat Example: a line from the first day") == 2  # the message and the pasted line
            assert live.count("here is what you said:") == 1
            assert live.count("thanks for the reminder") == 1 and live.count("a new line from tonight") == 1
            assert "\n\\## %s\n" % date in live
            assert [h for h in live.split("\n") if h.startswith("## ")] == [
                "## 2026-03-01", "## 2026-03-05", "## 2026-12-15"]
            assert moved(vault) == kept
            assert text in (None, live)
            text = live


def test_an_older_file_holding_a_pasted_agenda_unescaped_adds_no_message_to_the_new_export(tmp_path):
    # tickets#8494: the bridge now writes a backslash before each line of a message's text that
    # copies the chat file's layout (a day heading with any number of "#", a message line, or one of
    # those already after backslashes). An older vault file holds the same lines unescaped. They are
    # one message in both, so the merge reads the escaped lines as the text they stand for: no
    # message of its own appears, now or on the next run.
    pasted = ["agenda:\n### 2026-01-04\n**10:00 AM** Guest Sample: talk\nend",
              "agenda:\n## 2026-01-04 (Sunday)\n\\## 2026-01-03\nend"]
    escaped = ["agenda:\n\\### 2026-01-04\n\\**10:00 AM** Guest Sample: talk\nend",
               "agenda:\n\\## 2026-01-04 (Sunday)\n\\\\## 2026-01-03\nend"]
    for n, (old_text, new_text) in enumerate(zip(pasted, escaped)):
        vault, scratch = folders(tmp_path / str(n))
        days = {"2026-01-02": [(600, "You", "good morning")], "2026-01-05": [(1200, "Pat Example", "TEXT")]}
        old = chat("Pat Example", PN, {d: [(m, w, old_text if t == "TEXT" else t) for m, w, t in v]
                                       for d, v in days.items()})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {d: [(m, w, new_text if t == "TEXT" else t) for m, w, t in v]
                                       for d, v in days.items()}, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert live.count("Guest Sample: talk") == (1 if n == 0 else 0), live
            assert live.count("Pat Example: agenda:") == 1 and live.count("good morning") == 1
            assert [h for h in live.split("\n") if h.startswith("## ")] == ["## 2026-01-02", "## 2026-01-05"]
            assert "message_count: 2" in live  # the older file may be kept aside; no message is lost
            assert text in (None, live)
            text = live


def test_an_export_pasting_its_first_days_heading_loses_no_message(tmp_path):
    # An exporter writes no note above a chat's first day, so in an export a dated line with the
    # first day's date further down is text, never the first day: the messages above it stay that
    # day's, none is lost, and the pasted heading is written as text.
    first = (1020, "Pat Example", "a line from the first day")
    paste = ("here is what you said:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from the first day"
             % clock(1020))
    vault, scratch = folders(tmp_path)
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, {"2026-03-01": [first]}).encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [first, (1080, "You", paste)],
                                   "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert live.count("You: here is what you said:") == 1
        assert live.count("Pat Example: a line from the first day") == 2  # the message and the pasted line
        assert [h for h in live.split("\n") if h.startswith("## ")] == ["## 2026-03-01", "## 2026-12-15"]
        assert "\n\\## 2026-03-01\n" in live and moved(vault) == []
        assert text in (None, live)
        text = live


def test_an_older_file_whose_first_day_pastes_its_own_heading_doubles_no_message(tmp_path):
    # A first-day message can paste that day's heading over a line of the day. An older file holding
    # it unescaped starts with two headings of one date, like a member's note quoting a message with
    # its heading above the first day. A note's quoted lines each have a message alike them at their
    # time and of their side further down; the first day holds the pasting message, which no message
    # further down repeats, also when the same side writes again that minute (in a group, any other
    # member). So the first heading is the day, the pasted one is text, and no message shows twice
    # or is lost: also when the sender then deleted the pasting message, which the older file holds.
    group = "120363000000000001@g.us"
    pasted = "here is what you said:\n\n## 2026-03-01\n\n**%s** %s: a line from the first day"
    tonight = {"2026-12-15": [(600, "You", "a new line from tonight")]}
    for n, (name, jid, first, paste, later) in enumerate([
            ("Pat Example", PN, (1020, "Pat Example", "a line from the first day"),
             (1140, "You", pasted % (clock(1020), "Pat Example")), (1200, "Pat Example", "thanks for the reminder")),
            ("Pat Example", PN, (1020, "Pat Example", "a line from the first day"),
             (1140, "You", pasted % (clock(1020), "Pat Example")), (1140, "You", "thanks for the reminder")),
            ("Team Example", group, (1020, "You", "a line from the first day"),
             (1140, "Ana Example", pasted % (clock(1020), "You")), (1140, "Lee Sample", "thanks for the reminder"))]):
        kind = {} if jid == PN else {"phone": None, "chat_type": "group"}
        for kept in (True, False):
            vault, scratch = folders(tmp_path / str(n) / str(kept))
            (vault / (name + ".md")).write_bytes(
                chat(name, jid, {"2026-03-01": [first, paste, later]}, **kind).encode("utf-8"))
            new = chat(name, jid, dict({"2026-03-01": [first, paste, later] if kept else [first, later]},
                                       **tonight), ts=1797500000, **kind)
            text = None
            for _ in range(2):
                export(vault, scratch, {name + ".md": new})

                live = (vault / (name + ".md")).read_text(encoding="utf-8")
                assert live.count("%s: a line from the first day" % first[1]) == 2  # the message and the pasted line
                assert live.count("%s: here is what you said:" % paste[1]) == 1
                assert live.count("thanks for the reminder") == 1 and live.count("a new line from tonight") == 1
                assert [h for h in live.split("\n") if h.startswith("## ")] == ["## 2026-03-01", "## 2026-12-15"]
                assert "%s: here is what you said:\n\n\\## 2026-03-01\n" % paste[1] in live
                if kept or jid == PN:  # in a group the time tells nothing: a pasted message line the
                    # export no longer holds reads as a message of its own (a known limit)
                    assert ("%s: here is what you said:\n\n\\## 2026-03-01\n\n**%s** %s: a line from the first day\n"
                            % (paste[1], clock(1020), first[1])) in live  # the pasting message whole
                assert text in (None, live)
                text = live


def test_a_first_day_pasting_its_heading_before_a_message_sent_twice_loses_no_message(tmp_path):
    # Known limit: a first day whose message pastes that day's heading over the day's lines, which
    # its sender then sends again that minute, reads like a member's note quoting the first day: each
    # line above the pasted heading has a message alike it at its time and of its side under it. The
    # first heading and the lines under it, up to the pasted one, then stay as a note above the
    # first day, so those lines can show twice. No message is lost, and a second run changes nothing.
    first = (1020, "Pat Example", "a line from the first day")
    paste = (1140, "You", "here is what you said:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from the first day"
             % clock(1020))
    days = {"2026-03-01": [first, paste, (1140, "You", "here is what you said:")]}
    vault, scratch = folders(tmp_path)
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, days).encode("utf-8"))
    new = chat("Pat Example", PN, dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]}),
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        line, again = "**%s** Pat Example: a line from the first day\n" % clock(1020), "**%s** You: here is what you said:\n" % clock(1140)
        assert live.endswith("# WhatsApp: Pat Example\n\n"
                             + "## 2026-03-01\n\n" + line + again + "\n"  # the note: those lines twice
                             + "## 2026-03-01\n\n" + line + again + "\n\\## 2026-03-01\n\n" + line + again  # the first day whole
                             + "\n## 2026-12-15\n\n**%s** You: a new line from tonight\n" % clock(600))
        assert moved(vault) == []
        assert text in (None, live)
        text = live


def test_a_first_day_pasting_its_heading_before_a_message_alike_its_first_line_loses_no_message(tmp_path):
    # Known limit, as above, where the message the same side sends in the paste's minute is alike
    # the pasting message's first line without being the same (words added, most of it the same,
    # an attachment of the same kind), also once the sender deleted the pasting message for
    # everyone. Lines can show twice; every line of the vault's file is still in the chat's file,
    # and a second run changes nothing.
    first = (1020, "Pat Example", "a line from the first day")
    pasted = "\n\n## 2026-03-01\n\n**%s** Pat Example: a line from the first day" % clock(1020)
    tonight = {"2026-12-15": [(600, "You", "a new line from tonight"), (660, "You", "a second new line")]}
    for n, (head, again) in enumerate([("here is what you said:", "here is what you said: and the rest"),
                                       ("here is what you said:", "here is what she said:"),
                                       ("[Image] here is what you said:", "[Image]")]):
        paste, later = (1140, "You", head + pasted), (1140, "You", again)
        old = chat("Pat Example", PN, {"2026-03-01": [first, paste, later]})
        for kept in (True, False):
            vault, scratch = folders(tmp_path / str(n) / str(kept))
            (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
            new = chat("Pat Example", PN, dict({"2026-03-01": [first, paste, later] if kept else [first, later]},
                                               **tonight), ts=1797500000)
            text = None
            for _ in range(2):
                export(vault, scratch, {"Pat Example.md": new})

                live = (vault / "Pat Example.md").read_text(encoding="utf-8")
                body = old.split("# WhatsApp: Pat Example\n", 1)[1]
                assert set(body.split("\n")) <= set(live.split("\n"))  # no line of the vault's file is lost
                assert live.count("a new line from tonight") == 1 and live.count("a second new line") == 1
                assert text in (None, live)
                text = live


def test_an_older_copy_under_another_name_read_as_a_note_stays_whole_where_it_is(tmp_path):
    # Known limit: an older copy of the chat under another name, whose first day pastes its own
    # heading before a message alike the pasting message's first line in that minute, reads as a
    # copy with a note above its first day. The merge leaves it where it is, whole, so the chat shows
    # in two files; the chat's file holds every message, and a second run changes nothing.
    first = (1020, "Pat Example", "a line from the first day")
    paste = (1140, "You", "here is what you said:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from the first day"
             % clock(1020))
    days = {"2026-03-01": [first, paste, (1140, "You", "here is what you said:")]}
    vault, scratch = folders(tmp_path)
    old = chat("Pat", PN, days)
    (vault / "Pat.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]}),
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert (vault / "Pat.md").read_text(encoding="utf-8") == old  # left where it is, whole
        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        for line in ("**%s** Pat Example: a line from the first day\n" % clock(1020),
                     "**%s** You: here is what you said:\n" % clock(1140),
                     "**%s** You: a new line from tonight\n" % clock(600)):
            assert line in live
        assert names(vault) == ["Pat Example.md", "Pat.md"] and moved(vault) == []
        assert text in (None, live)
        text = live


def test_a_note_quoting_a_message_with_its_day_heading_doubles_no_message(tmp_path):
    # A member's note above the first day can quote a message as the file shows it, its day heading
    # included. An exporter writes each day once and in order, so a dated line no earlier than the
    # day after it is text: the note stays whole, as written, and the message it quotes shows once.
    march = (1020, "Pat Example", "a line from march")
    note = "Key moment:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n" % clock(1020)
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [march]})
    old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [march], "2026-12-15": [(600, "You", "a new line from tonight")]},
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "# WhatsApp: Pat Example\n\n" + note + "## 2026-03-01\n\n" in live
        assert live.count("Pat Example: a line from march") == 2  # the note's quote and the message
        assert "a new line from tonight" in live and moved(vault) == []
        assert text in (None, live)
        text = live


def test_a_note_quoting_a_message_stays_a_note_when_the_message_or_the_quote_changes(tmp_path):
    # A member's note above the first day can quote a message with its day heading. Each quoted line
    # has a message at its time and of its side under the first day's heading, so the note stays as
    # written once the two texts differ: after the sender edits the message, and when the member
    # added words to the quote. A run on its own result changes nothing.
    march = "a line from march"
    edited = "a line from march, edited"
    for n, (quote, texts) in enumerate([(march, [march, edited, edited]),
                                        (march + ", as I remember it", [march, march])]):
        note = "Key moment:\n\n## 2026-03-01\n\n**%s** Pat Example: %s\n\n" % (clock(1020), quote)
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(1020, "Pat Example", march)]})
        old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        text = None
        for k, words in enumerate(texts):
            new = chat("Pat Example", PN, {"2026-03-01": [(1020, "Pat Example", words)],
                                           "2026-12-15": [(600, "You", "a new line from tonight")]},
                       ts=1797500000 + 600 * texts.index(words))
            export(vault, scratch, {"Pat Example.md": new})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert ("# WhatsApp: Pat Example\n\n" + note + "## 2026-03-01\n\n**%s** Pat Example: %s\n"
                    % (clock(1020), words)) in live
            assert live.count("## 2026-03-01\n") == 2 and "\\## " not in live and "a new line from tonight" in live
            if k and words == texts[k - 1]:
                assert live == text  # the same export again changes nothing
            text = live


def test_a_note_quoting_two_days_with_their_headings_stays_a_note(tmp_path):
    # A member's note above the first day can quote messages of the chat's first two days, each
    # under its day heading. Each quoted line has a message alike it at its time and of its side
    # under the chat's own heading of that date, so the note stays as written, each message shows
    # once as a message, nothing is moved aside, and a second run changes nothing.
    note = ("Two days that mattered:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n"
            "## 2026-03-02\n\n**%s** You: a reply on the second of march\n\n" % (clock(1020), clock(600)))
    days = {"2026-03-01": [(1020, "Pat Example", "a line from march")],
            "2026-03-02": [(600, "You", "a reply on the second of march")]}
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, days)
    old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]}),
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert ("# WhatsApp: Pat Example\n\n" + note + "## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n"
                "## 2026-03-02\n\n**%s** You: a reply on the second of march\n\n## 2026-12-15\n"
                % (clock(1020), clock(600))) in live
        assert "\\## " not in live and moved(vault) == []
        assert text in (None, live)
        text = live


def test_a_note_quoting_the_first_day_stays_a_note_after_an_export_from_another_time_zone(tmp_path):
    # An export written in another time zone moves every clock time, so the result's first day no
    # longer holds the message a member's note above it quotes at the time the note shows. The
    # result writes the note's heading with a backslash, so a second run reads it as the note and
    # changes nothing; the file it replaces is kept whole in the moved folder, no message is lost
    # and none shows twice.
    days = {"2026-03-01": [(540, "Pat Example", "a line from march"), (600, "You", "a reply from march")],
            "2026-03-02": [(560, "Pat Example", "a line from the second day")]}
    note = "Key moment:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n" % clock(540)
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, days)
    old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    later = {d: [(m + 300, who, text) for m, who, text in v] for d, v in days.items()}
    new = chat("Pat Example", PN, dict(later, **{"2026-12-15": [(600, "You", "a new line from tonight")]}),
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert live.endswith(
            "# WhatsApp: Pat Example\n\nKey moment:\n\n\\## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n"
            "## 2026-03-01\n\n**%s** Pat Example: a line from march\n**%s** You: a reply from march\n\n"
            "## 2026-03-02\n\n**%s** Pat Example: a line from the second day\n\n"
            "## 2026-12-15\n\n**%s** You: a new line from tonight\n" % (clock(540), clock(840), clock(900),
                                                                       clock(860), clock(600)))
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert text in (None, live)
        text = live


def test_a_note_whose_quote_a_member_retimed_is_kept_in_the_moved_folder(tmp_path):
    # Known limit: a note above the first day quoting a message with its heading, whose quoted time
    # a member then edited by hand, quotes no message of that day. Its heading then reads as the first
    # day and the quote as a message of it, beside the message it quotes. The file it replaces is
    # kept whole in the moved folder, so the note as written is never lost; no message is lost, and
    # a second run changes nothing.
    march = (1020, "Pat Example", "a line from march")
    note = "Key moment:\n\n## 2026-03-01\n\n**%s** Pat Example: a line from march\n\n" % clock(960)
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [march]})
    old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [march], "2026-12-15": [(600, "You", "a new line from tonight")]},
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "**%s** Pat Example: a line from march\n" % clock(1020) in live
        assert "**%s** Pat Example: a line from march\n" % clock(960) in live
        assert "Key moment:" in live and "a new line from tonight" in live
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert text in (None, live)
        text = live


def test_a_note_quoting_a_message_in_other_words_is_kept_in_the_moved_folder(tmp_path):
    # Known limit: a note above the first day quoting a message with its heading, in words not
    # alike the message's, quotes no message of that day. Its heading then reads as the first day
    # and the quote as a message of it, beside the message it quotes. The file it replaces is kept
    # whole in the moved folder, so the note as written is never lost; no message is lost, and a
    # second run changes nothing.
    march = (1020, "Pat Example", "a line from march")
    note = "Key moment:\n\n## 2026-03-01\n\n**%s** Pat Example: we moved the dinner\n\n" % clock(1020)
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [march]})
    old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + note)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-03-01": [march], "2026-12-15": [(600, "You", "a new line from tonight")]},
               ts=1797500000)
    text = None
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "**%s** Pat Example: a line from march\n" % clock(1020) in live
        assert "**%s** Pat Example: we moved the dinner\n" % clock(1020) in live
        assert "Key moment:" in live and "a new line from tonight" in live
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old
        assert text in (None, live)
        text = live


def test_a_day_heading_whose_date_was_changed_by_hand_loses_no_message(tmp_path):
    # Known limit: a heading a member gave another date by hand reads as that date's day. Its
    # messages stay in the chat's file, on the date it names, also when the export lacks them.
    evening = (1020, "Pat Example", "an evening line")
    morning = (540, "Pat Example", "a morning line only this file holds")
    december = (1020, "Pat Example", "a december line")
    days = {"2026-03-01": [evening], "2026-03-02": [morning], "2026-12-01": [december]}
    for held in (True, False):  # the export holds the evening before, or not
        vault, scratch = folders(tmp_path / str(held))
        old = chat("Pat Example", PN, days).replace("## 2026-03-02\n", "## 2026-03-03\n")
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        written = {"2026-12-01": [december], "2026-12-15": [(600, "You", "a new line from tonight")]}
        if held:
            written["2026-03-01"] = [evening]
        new = chat("Pat Example", PN, written, ts=1797500000)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            live = vault / "Pat Example.md"
            assert ("2026-03-03", clock(540), "Pat Example", morning[2]) in messages(live)
            assert sorted(t for *_, t in messages(live)) == sorted(
                [evening[2], morning[2], december[2], "a new line from tonight"])
            assert text in (None, live.read_text(encoding="utf-8"))
            text = live.read_text(encoding="utf-8")


def test_a_chat_file_whose_ids_were_deleted_or_indented_keeps_every_message(tmp_path):
    # Known limit: a chat file whose ids a member deleted or indented by hand names no chat. The
    # bridge leaves a file it does not own where it is and exports the chat under a longer name
    # ("Pat Example (+15555550123)"): the file stays as it is, with every message it holds, and a
    # message the chat holds too shows in both files.
    days = {"2026-03-01": [(600, "Pat Example", "a march line only this file holds")],
            "2026-12-01": [(1020, "Pat Example", "a shared december line")]}
    new = chat("Pat Example", PN, {"2026-12-01": days["2026-12-01"],
                                   "2026-12-15": [(600, "You", "a new line from tonight")]}, ts=1797500000)
    for kind in ("deleted", "indented"):
        vault, scratch = folders(tmp_path / kind)
        old = chat("Pat Example", PN, days)
        if kind == "deleted":
            old = old.replace('phone: "+%s"\n' % PHONE, "").replace('jid: "%s"\n' % PN, "")
        else:
            old = old.replace("\nphone: ", "\n  phone: ").replace("\njid: ", "\n  jid: ")
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        for _ in range(2):
            export(vault, scratch, {"Pat Example (+%s).md" % PHONE: new})

            assert names(vault) == ["Pat Example (+%s).md" % PHONE, "Pat Example.md"] and moved(vault) == []
            assert (vault / "Pat Example.md").read_text(encoding="utf-8") == old
            assert [t for *_, t in messages(vault / ("Pat Example (+%s).md" % PHONE))] == [
                "a shared december line", "a new line from tonight"]


def test_a_file_read_leniently_keeps_a_replys_quote(tmp_path):
    # A file that does not read back exactly (a blank line taken out by hand) is read leniently,
    # and that read keeps every line: a reply's quote right under a day heading stays with the
    # reply when the export lacks that day.
    vault, scratch = imessage_folders(tmp_path)
    days = ("## 2026-01-05\n\n**10:00 AM** Pat Example: january\n\n"
            "## 2026-02-05\n\n> Pat Example: january\n**09:00 AM** You: a reply to january")
    old = pat_imessage(2, days).replace("## 2026-01-05\n\n", "## 2026-01-05\n")
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    new = pat_imessage(1, "## 2026-11-02\n\n**10:00 AM** Pat Example: november")
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        live = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert "## 2026-02-05\n\n> Pat Example: january\n**09:00 AM** You: a reply to january\n" in live
        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["january", "a reply to january", "november"]


def test_a_message_line_edited_by_hand_loses_no_message(tmp_path):
    # Known limit: a message line whose time or sender a member edited by hand cannot be told from
    # a second message with the same text (pairing the two could merge two real messages into one),
    # so once the export holds that message it shows twice in the chat's file. No message of
    # either copy is lost, and a second run changes nothing.
    days = {"2026-03-01": [(600, "Pat Example", "a line from march")],
            "2026-12-01": [(1020, "Pat Example", "a december line after the edit")]}
    later = dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]})
    line = "**05:00 PM** Pat Example: a december line after the edit"
    for n, edited in enumerate(["**05:30 PM** Pat Example: a december line after the edit",
                                "**05:00 PM** You: a december line after the edit"]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, days)
        assert line in old
        (vault / "Pat Example.md").write_bytes(old.replace(line, edited).encode("utf-8"))
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, later, ts=1797500000)})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert all("**%s** %s: %s\n" % (clock(m), who, words) in live
                       for msgs in later.values() for m, who, words in msgs)
            assert edited + "\n" in live
            assert text in (None, live)
            text = live


def test_a_line_copying_the_files_layout_loses_no_message(tmp_path):
    # Known limit: a line in the file's own layout that no exporter wrote (a message line, or a day
    # heading over one, pasted into a message and then edited out by its sender, or typed by a member
    # under a message) cannot be told from a message the export no longer holds: a member who removed
    # a day heading by hand over a message later deleted for everyone leaves the same lines. So it
    # stays a message, and the message it copies shows twice. No message of either copy is lost, an
    # older file holding another text of a message is kept whole in the moved folder, and a second
    # run changes nothing.
    quoted = "**%s** Pat Example: a morning line from march" % clock(540)
    days = {"2026-03-01": [(540, "Pat Example", "a morning line from march")],
            "2026-12-01": [(1020, "Pat Example", "a line sent in december")],
            "2026-12-10": [(600, "Pat Example", "a later line from december")]}
    written = dict(days, **{"2026-12-15": [(600, "You", "a new line from tonight")]})
    for n, (added, aside) in enumerate([("the same line as in march:\n" + quoted, True),  # a member's note
                                        (quoted, True),  # a pasted message line
                                        ("\n## 2026-12-02\n\n" + quoted, False)]):  # over a day heading
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, dict(days, **{
            "2026-12-01": [(1020, "Pat Example", "a line sent in december\n" + added)]}))
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, written, ts=1797500000)})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert all("**%s** %s: %s\n" % (clock(m), who, words) in live
                       for msgs in written.values() for m, who, words in msgs)
            assert "## 2026-03-01\n\n%s\n" % quoted in live
            assert "## 2026-12-02\n\n%s\n" % quoted in live and live.count(quoted + "\n") == 2
            assert moved(vault) == (["Pat Example.md"] if aside else [])
            assert text in (None, live)
            text = live
        if aside:
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old


def test_a_line_typed_under_a_day_heading_loses_no_message(tmp_path):
    # Known limit: a line a member typed under a day heading, between its blank line and the day's
    # first message, takes the heading out of the exporters' layout. The heading then reads as text
    # and its day's messages as part of the day before (under the first day, of the note above it),
    # while the export holds them on their own day, so they can show twice. None is lost, also when
    # the export no longer holds that day, and a second run changes nothing.
    days = {"2026-03-01": [(1020, "Pat Example", "a line from march")],
            "2026-12-01": [(1020, "Pat Example", "a line from december one"),
                           (1030, "You", "a second line from december one")],
            "2026-12-10": [(600, "Pat Example", "a line from december ten")]}
    tonight = {"2026-12-15": [(600, "You", "a new line from tonight")]}
    for n, (day, held) in enumerate([("2026-12-01", True), ("2026-03-01", True), ("2026-12-01", False)]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, days).replace(
            "## %s\n\n" % day, "## %s\n\n(the day we booked the venue)\n" % day, 1)
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        written = dict({d: v for d, v in days.items() if held or d != day}, **tonight)
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, written, ts=1797500000)})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert all("**%s** %s: %s\n" % (clock(m), who, words) in live
                       for msgs in dict(days, **tonight).values() for m, who, words in msgs)
            assert text in (None, live)
            text = live


def test_a_first_or_last_message_date_edited_by_hand_loses_no_message(tmp_path):
    # Known limit: an exporter writes first_message and last_message from the days it writes, and a
    # dated line outside them is text. A member who edits either by hand leaves days outside them:
    # those read as part of the note above the first day or of the day before, while the export
    # holds them on their own day, so their messages can show twice. None is lost, and a second run
    # changes nothing.
    days = {"2026-03-01": [(1020, "Pat Example", "a line from march")],
            "2026-12-01": [(1020, "Pat Example", "a line from december one")]}
    tonight = {"2026-12-15": [(600, "You", "a new line from tonight")]}
    for n, (line, by_hand) in enumerate([("first_message: 2026-03-01", "first_message: 2026-12-01"),
                                         ("last_message: 2026-12-01", "last_message: 2026-03-01")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, days)
        assert line in old
        (vault / "Pat Example.md").write_bytes(old.replace(line, by_hand, 1).encode("utf-8"))
        text = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, dict(days, **tonight), ts=1797500000)})

            live = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert all("**%s** %s: %s\n" % (clock(m), who, words) in live
                       for msgs in dict(days, **tonight).values() for m, who, words in msgs)
            assert text in (None, live)
            text = live


def test_a_pasted_day_heading_an_export_reads_as_a_day_loses_no_message(tmp_path):
    # Known limit: a message can paste a day heading over a message line, in the exporters' own
    # layout. An export reads it as a day where its date falls in the chat's range between the days
    # around it, or is the date of the chat's next day (it then takes that day from its real
    # heading); after the chat's last day it is text until the chat goes on past it. When two reads
    # differ (the chat went on past its date, or the pasting message was deleted for everyone), the
    # messages after it up to the next day heading, and the pasted line, can show twice. None is
    # lost, and a run on its own result changes nothing.
    plan = "plan for the week:\n\n## %s\n\n**10:00 AM** Venue: walk through the hall"
    march = {"2026-03-01": [(1020, "Pat Example", "a line from march")]}
    later = {"2026-12-17": [(993, "Pat Example", "a line from the seventeenth")]}

    def december(date=None):
        pasted = [(1050, "Pat Example", plan % date)] if date else []
        return {"2026-12-01": [(1020, "Pat Example", "a line from december one")] + pasted
                + [(1080, "You", "that plan works for me")]}

    for n, runs in enumerate([[dict(march, **december("2026-12-05")),
                               dict(march, **december("2026-12-05"), **later)],
                              [dict(march, **december("2026-12-17"), **later),
                               dict(march, **december(), **later)]]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, march).encode("utf-8"))
        sent = set()
        for k, days in enumerate(runs):
            sent |= {"**%s** %s: %s\n" % (clock(m), who, words.split("\n")[0])
                     for msgs in days.values() for m, who, words in msgs}
            text = None
            for _ in range(2):
                export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, days, ts=1797500000 + 600 * k)})

                live = (vault / "Pat Example.md").read_text(encoding="utf-8")
                assert all(line in live for line in sent) and "Venue: walk through the hall" in live
                assert text in (None, live)
                text = live


def test_a_file_whose_frontmatter_is_indented_as_a_whole_is_left_as_it_is(tmp_path):
    # Known limit: YAML reads a frontmatter indented as a whole as the file's own keys, but no
    # exporter writes one, and the merge reads a chat's ids from unindented lines only, as the
    # bridge does. Such a file names no chat: it stays as it is with every message it holds, and
    # a message the chat holds too shows in both files.
    vault, scratch = folders(tmp_path)
    lines = chat("Pat Example", PN, {"2025-01-01": [(600, "Pat Example", "an older line")],
                                     "2026-12-14": [(600, "Pat Example", "a phone line")]}).split("\n")
    end = lines.index("---", 1)
    indented = "\n".join(lines[:1] + ["  " + line for line in lines[1:end]] + lines[end:])
    (vault / "Pat Example (old).md").write_bytes(indented.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-12-14": [(600, "Pat Example", "a phone line")],
                                   "2026-12-15": [(1200, "Pat Example", "a line from december")]},
               ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert names(vault) == ["Pat Example (old).md", "Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example (old).md").read_text(encoding="utf-8") == indented
        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["a phone line", "a line from december"]


def test_a_note_typed_under_a_message_doubles_no_message_and_keeps_a_copy(tmp_path):
    note = "Note: call her back about the venue"
    for last in ("see you", "see you tomorrow at the cafe"):
        vault, scratch = folders(tmp_path / str(len(last)))
        days = {"2026-03-01": [(600, "Pat Example", "hello there"), (610, "Pat Example", last)]}
        noted = chat("Pat Example", PN, days).replace(": " + last + "\n", ": " + last + "\n" + note + "\n")
        (vault / "Pat Example.md").write_bytes(noted.encode("utf-8"))
        new = chat("Pat Example", PN, dict(days, **{"2026-12-01": [(540, "You", "december")]}),
                   ts=1797500000)

        export(vault, scratch, {"Pat Example.md": new})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello there", last, "december"]
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == noted

        export(vault, scratch, {"Pat Example.md": new})

        assert moved(vault) == ["Pat Example.md"]


def test_every_name_the_merge_writes_reads_back_as_the_same_string_in_yaml():
    yaml = pytest.importorskip("yaml")
    spec = importlib.util.spec_from_file_location("export_merge_under_test", SCRIPT)
    em = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(em)
    names_ = ["Pat Example", "Inés", "Pat: Example", "Pat #1", "Null", "0x1F", "1_000", ".inf",
              "Pat " + chr(92) + " Example", "Pat\tExample"]
    names_ += ["Pat%sExample" % chr(c) for c in (0x7F, 0x85, 0x9B, 0x2028, 0x2029)]
    for name in names_:
        for style in ('"', "'", ""):
            line = "contact: " + em.yaml_scalar(name, style)
            assert yaml.safe_load(line)["contact"] == name, line


def test_plain_new_file_and_attachment(tmp_path):
    vault, scratch = folders(tmp_path)
    (vault / "media").mkdir()
    (vault / "media" / "a.jpg").write_bytes(b"first")

    out = export(vault, scratch, {"Pat Example.md": NEW_EXPORT, "media/a.jpg": "second"})

    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == NEW_EXPORT
    assert (vault / "media" / "a.jpg").read_bytes() == b"first"  # keeps its first copy
    assert "1 new" in out


def test_the_text_before_an_edit_is_kept_whole_and_a_new_spelling_keeps_no_copy(tmp_path):
    vault, scratch = folders(tmp_path)
    old = chat("Pat Example", PN, {"2026-03-01": [(600, "Pat Example", "hello there"),
                                                  (900, "Pat Example", "See you at 5 at the cafe")]})
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    edited = chat("Pat Example", PN, {"2026-03-01": [(600, "Pat Example", "hello there"),
                                                     (900, "Pat Example", "See you at 6 at the cafe")],
                                      "2026-12-01": [(540, "You", "december")]}, ts=1797500000)
    lee = dict(jid="15555550177@s.whatsapp.net", phone="15555550177")
    (vault / "Lee Sample.md").write_bytes(chat(
        "Lee Sample", days={"2026-03-01": [(900, "Lee Sample", "[document: plan.pdf]")]}, **lee).encode("utf-8"))
    respelled = chat("Lee Sample", days={"2026-03-01": [(900, "Lee Sample", "[document] [plan.pdf]")],
                                         "2026-12-01": [(540, "You", "december")]}, ts=1797500000, **lee)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": edited, "Lee Sample.md": respelled})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == [
            "hello there", "See you at 6 at the cafe", "december"]
        assert [t for *_, t in messages(vault / "Lee Sample.md")] == ["[document] [plan.pdf]", "december"]
        assert moved(vault) == ["Pat Example.md"]
    kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
    assert kept.read_text(encoding="utf-8") == old


def test_a_message_the_bridge_could_not_read_gives_way_to_its_text(tmp_path):
    unread, album = "[Undecryptable message: unavailable]", "[Unsupported message: associatedChildMessage]"
    for n, (vault_text, export_text) in enumerate([
            (unread, "[Voice note] on my way out the door"), (unread, "[Image: the blue door]"),
            (unread, "hola, el tren salió a tiempo"), (album, "[Image: the blue door]"), (album, "[Image]")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", vault_text)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", export_text)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", export_text, "december"]
            # The marker may also be another message its sender sent that minute and deleted for
            # everyone, which the export lacks: the file holding it is kept whole.
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old


def test_a_pasted_agenda_line_is_text_inside_its_message(tmp_path):
    vault, scratch = folders(tmp_path)
    history = {"2026-0%d-01" % i: [(600, "Pat Example", "history %d" % i)] for i in range(1, 7)}
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, history).encode("utf-8"))
    agenda = "Agenda del viernes:\n**9:00 AM** Registro y desayuno\n**10:30 AM** Charla de apertura"
    new = chat("Pat Example", PN, {"2026-12-01": [(540, "Pat Example", agenda), (545, "You", "perfecto")]},
               ts=1797500000)

    export(vault, scratch, {"Pat Example.md": new})

    text = (vault / "Pat Example.md").read_text(encoding="utf-8")
    assert all("history %d" % i in text for i in range(1, 7))
    assert agenda in text and "perfecto" in text
    assert names(vault) == ["Pat Example.md"] and moved(vault) == []


def test_a_copy_an_hour_off_doubles_no_transcribed_or_noted_message(tmp_path):
    vault, scratch = folders(tmp_path)

    def days(gap, transcribed, noted):
        d = {"2026-07-0%d" % k: [(600 + k + gap, "Pat Example", "summer line %d" % k)] for k in range(1, 6)}
        d["2026-07-10"] = [(700 + gap, "Pat Example",
                            "[Voice note] the train left on time" if transcribed else "[Voice note]")]
        d["2026-07-11"] = [(700 + gap, "Pat Example",
                            "Dinner at 8 at the usual place" + ("\nNote: she is vegetarian" if noted else ""))]
        for k in range(1, 6):
            d["2026-11-0%d" % k] = [(800 + k, "Pat Example", "winter line %d" % k)]
        return d
    # Written on a Mac an hour ahead in summer, before the voice note was transcribed and with a
    # note typed under a message.
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, days(60, False, True)).encode("utf-8"))
    tonight = days(0, True, False)
    tonight["2026-12-01"] = [(600, "You", "december")]
    new = chat("Pat Example", PN, tonight, ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        got = [t for *_, t in messages(vault / "Pat Example.md")]
        assert len(got) == len(set(got)) == 13, got
        assert "[Voice note] the train left on time" in got
        assert moved(vault) == ["Pat Example.md"]  # the copy with the note, whole


def test_a_copy_left_where_it_is_still_gives_the_chat_its_messages(tmp_path):
    for variant in ("note", "layout"):
        vault, scratch = folders(tmp_path / variant)
        (vault / "Pat Example.md").write_bytes(
            chat("Pat Example", PN, {"2026-02-01": [(600, "Pat Example", "feb")]}).encode("utf-8"))
        lid = chat("Pat", LID, {"2025-0%d-01" % i: [(600, "Pat", "lid history %d" % i)] for i in range(1, 4)},
                   aliases=[PN])
        if variant == "note":
            lid = lid.replace("# WhatsApp: Pat\n", "# WhatsApp: Pat\n\nMet at the conference\n", 1)
        else:
            lid = lid.replace("## 2025-01-01\n\n", "## 2025-01-01\n", 1)  # a blank line removed by hand
        (vault / "Pat (lid).md").write_bytes(lid.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-02-01": [(600, "Pat Example", "feb")],
                                       "2026-11-01": [(600, "Pat Example", "nov")]}, aliases=[LID], ts=1797500000)

        for _ in range(2):
            out = export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == [
                "lid history 1", "lid history 2", "lid history 3", "feb", "nov"]
            assert names(vault) == ["Pat (lid).md", "Pat Example.md"]
            assert (vault / "Pat (lid).md").read_text(encoding="utf-8") == lid
            assert moved(vault) == [] and "left where it is" in out


def test_a_vault_file_that_is_not_utf8_keeps_its_messages_in_the_chat(tmp_path):
    vault, scratch = folders(tmp_path)
    history = {"2026-0%d-01" % i: [(600, "Pat Example", "history %d" % i)] for i in range(1, 7)}
    raw = chat("Pat Example", PN, history).encode("utf-8").replace(
        b"history 3", b"history " + bytes([0xFF]) + b"3")
    (vault / "Pat Example.md").write_bytes(raw)
    new = chat("Pat Example", PN, {"2026-12-01": [(540, "Pat Example", "december")]}, ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == [
            "history 1", "history 2", "history " + chr(0xFF) + "3", "history 4", "history 5",
            "history 6", "december"]
        assert moved(vault) == ["Pat Example.md"]
    kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
    assert kept.read_bytes() == raw


def test_a_name_another_yaml_writer_escaped_is_read_back_as_written():
    yaml = pytest.importorskip("yaml")
    spec = importlib.util.spec_from_file_location("export_merge_under_test", SCRIPT)
    em = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(em)
    flower, bs = chr(0x1F338), chr(92)
    for name in ["Inés Ejemplo", "Pat" + chr(7) + flower, chr(0xFEFF) + "Pat " + flower,
                 "Pat" + chr(0x85) + "Example", "Pat" + chr(27) + "x", "Pat" + chr(0xA0) + "Example" + chr(0),
                 "Pat " + chr(0x2028) + flower, "Pat" + chr(0x9B) + bs + '"x"']:
        for allow_unicode in (True, False):
            line = yaml.safe_dump({"contact": name}, default_style='"', allow_unicode=allow_unicode,
                                  width=1000).strip()
            assert "\n" not in line and line.startswith('"contact": "'), line
            assert em._scalar(line[len('"contact": '):]) == name, line
    # A JSON writer spells an emoji as two escaped halves.
    assert em._scalar('"Pat ' + bs + "ud83c" + bs + 'udf38"') == "Pat " + flower


@pytest.mark.skipif(sys.platform == "win32", reason="needs a file size limit")
def test_a_chat_that_shows_an_attachment_that_could_not_be_copied_waits_for_the_next_run(tmp_path):
    import resource
    import signal

    vault, scratch = folders(tmp_path)
    old = chat("Ana Example", PN, {"2026-11-01": [(700, "You", "earlier")]})
    (vault / "Ana Example.md").write_bytes(old.encode("utf-8"))
    big = bytes(range(256)) * 1200  # 300 KB
    shows = chat("Ana Example", PN, {"2026-11-01": [(700, "You", "earlier")],
                                     "2026-11-02": [(700, "You", "![[Attachments/0A1B-video.mov]]")]},
                 ts=1797500000)
    zed = chat("Zed Example", "15555550199@s.whatsapp.net", {"2026-11-02": [(700, "You", "zed")]},
               phone="15555550199")
    written = {"Ana Example.md": shows, "Attachments/0A1B-video.mov": big, "Zed Example.md": zed}
    shutil.copytree(vault, scratch)
    for name, data in written.items():
        (scratch / name).parent.mkdir(parents=True, exist_ok=True)
        (scratch / name).write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

    def full_disk():  # a file stops growing at 100 KB, as on a full disk
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (100_000, 100_000))

    r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                       capture_output=True, text=True, encoding="utf-8", preexec_fn=full_disk)

    # The chat waits: an exporter copies an attachment only while it writes a chat that changed,
    # so on the next run it writes the chat and its attachment again. Another chat lands now.
    assert r.returncode == 1 and "Ana Example.md: not updated" in r.stdout, r.stdout + r.stderr
    assert (vault / "Ana Example.md").read_text(encoding="utf-8") == old
    assert [t for *_, t in messages(vault / "Zed Example.md")] == ["zed"]

    export(vault, scratch, {"Ana Example.md": shows, "Attachments/0A1B-video.mov": big})

    assert (vault / "Attachments" / "0A1B-video.mov").read_bytes() == big
    assert [t for *_, t in messages(vault / "Ana Example.md")] == [
        "earlier", "![[Attachments/0A1B-video.mov]]"]


def test_an_edit_that_only_adds_words_or_a_note_of_one_emoji_keeps_the_text_before_it(tmp_path):
    done = chr(0x2705)
    for n, (before, after) in enumerate([
            ("I will come to the potluck", "I will not come to the potluck"),
            ("Book the tasting menu for 5", "Book the tasting menu for 5 or 6"),
            ("Book the tasting menu for Friday\n" + done, "Book the tasting menu for Friday"),
            ("[Image: the blue door]", "[Image: the blue door at noon]"),
            ("[Update] the venue opens at 7", "[Update] the venue opens at 7 or 8")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", before)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", after)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", after, "december"]
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old

    # A transcript, caption or file name added after an attachment's bare line: the bare line may
    # also be another message its sender sent that minute and deleted for everyone, which the
    # export lacks, so the file holding it is kept whole.
    for n, (bare, added) in enumerate([("[Voice note]", "[Voice note] the train left on time"),
                                       ("[Image]", "[Image: the blue door]"),
                                       ("[Document]", "[Document] plan-2026.pdf")]):
        vault, scratch = folders(tmp_path / ("bare%d" % n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", bare)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", added)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        export(vault, scratch, {"Pat Example.md": new})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", added, "december"]
        assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old


def _day(text: str, date: str) -> str:
    start = text.index("## " + date)
    end = text.find("\n## ", start + 1)
    return text[start:end if end > 0 else None].strip("\n")


def test_a_pasted_line_hours_before_its_message_is_text_in_a_direct_chat(tmp_path):
    agenda = ("Agenda del viernes:\n**09:00 AM** Registro y desayuno\n**10:00 AM** Panel: El futuro de los "
              "eventos\n**11:30 AM** Cierre")

    def days(gap):
        d = {"2026-07-0%d" % k: [(600 + k + gap, "Ana Example", "summer line %d" % k)] for k in range(1, 6)}
        d["2026-07-10"] = [(1215 + gap, "Ana Example", agenda), (1220 + gap, "You", "Perfecto, gracias")]
        return d

    # Both copies hold the message; the vault's was written on a Mac an hour ahead, while the pasted
    # times are text and read the same in both.
    vault, scratch = folders(tmp_path / "both")
    (vault / "Ana Example.md").write_bytes(chat("Ana Example", PN, days(60)).encode("utf-8"))
    tonight = days(0)
    tonight["2026-12-01"] = [(540, "You", "december")]
    new = chat("Ana Example", PN, tonight, ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Ana Example.md": new})

        text = (vault / "Ana Example.md").read_text(encoding="utf-8")
        assert text.count("Panel: El futuro de los eventos") == 1 and text.count("Cierre") == 1
        assert _day(text, "2026-07-10") == _day(new, "2026-07-10")

    # Only the vault holds it: the day comes back as the vault holds it.
    vault, scratch = folders(tmp_path / "vault")
    (vault / "Ana Example.md").write_bytes(chat("Ana Example", PN, days(0)).encode("utf-8"))
    held = _day((vault / "Ana Example.md").read_text(encoding="utf-8"), "2026-07-10")
    new = chat("Ana Example", PN, {"2026-12-01": [(540, "You", "december")]}, ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Ana Example.md": new})

        assert _day((vault / "Ana Example.md").read_text(encoding="utf-8"), "2026-07-10") == held
        assert moved(vault) == []


def test_a_day_only_the_vault_holds_comes_back_in_its_own_order(tmp_path):
    vault, scratch = folders(tmp_path)
    group = "120363000000000001@g.us"
    agenda = "Agenda del viernes:\n**10:00 AM** Panel: El futuro de los eventos\n**11:30 AM** Cierre"
    old = chat("Team Example", group, {
        "2026-07-10": [(1215, "Ana Example", agenda), (1220, "Lee Sample", "Perfecto, gracias")],
        "2026-11-01": [(600, "Ana Example", "november")]}, phone=None, chat_type="group")
    (vault / "Team Example.md").write_bytes(old.encode("utf-8"))
    held = _day(old, "2026-07-10")
    new = chat("Team Example", group, {"2026-11-01": [(600, "Ana Example", "november")],
                                       "2026-12-01": [(540, "You", "december")]},
               phone=None, chat_type="group", ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Team Example.md": new})

        text = (vault / "Team Example.md").read_text(encoding="utf-8")
        assert _day(text, "2026-07-10") == held
        assert "december" in text and moved(vault) == []


def test_an_old_exporter_copy_listed_out_of_time_order_keeps_every_message(tmp_path):
    # The old exporter's files name no jid and no chat_type (whatsapp_chat_kind instead) and list a
    # day's messages out of time order. A direct chat's file is read in time order, so the old
    # copy's day goes in by time: each of its lines stays a message, and stays one when a later
    # export holds that day too.
    vault, scratch = folders(tmp_path)
    day = [(760, "Pat Example", "old exporter line three"), (590, "You", "old exporter line one"),
           (650, "Pat Example", "old exporter line two")]
    old = [line for line in chat("Pat Example", PN, {"2026-02-10": day}).split("\n")
           if not line.startswith(("jid:", "chat_type:", "last_message_ts:"))]
    old = "\n".join(old).replace("last_sync: 2026-12-16",
                                 'last_sync: 2026-04-23\nwhatsapp_chat_kind: "direct"')
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    tonight = {"2026-12-01": [(540, "You", "a line the new export holds")]}
    in_time = [("2026-02-10", clock(m), who, text) for m, who, text in sorted(day)]

    for history in ({}, {}, {"2026-02-10": sorted(day)}):  # the last database knows that day too
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", LID, dict(tonight, **history),
                                                       aliases=[PN])})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        assert messages(vault / "Pat Example.md") == in_time + [
            ("2026-12-01", clock(540), "You", "a line the new export holds")]


def test_a_marker_in_the_newest_export_stands_in_for_no_other_message(tmp_path):
    for n, unread in enumerate(["[Undecryptable message: unavailable]",
                                "[Unsupported message: pollCreationMessageV3]"]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", "Te llamo luego")],
                                       "2026-03-02": [(600, "Pat Example", unread)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", unread)],
                                       "2026-03-02": [(600, "Pat Example", unread)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == [
                "hello", unread, "Te llamo luego", unread, "december"]
            assert moved(vault) == []


def test_a_vault_file_saved_as_latin1_doubles_no_accented_message(tmp_path):
    vault, scratch = folders(tmp_path)
    days = {"2026-03-0%d" % i: [(600 + i, "Pat Example", "plan %d" % i)] for i in range(1, 4)}
    said = ["¿Llegó el paquete?", "Sí", "Mañana pasamos por la cerámica"]
    days["2026-03-05"] = [(900, "Pat Example", said[0]), (901, "You", said[1]), (902, "Pat Example", said[2])]
    raw = chat("Pat Example", PN, days).encode("latin-1")
    (vault / "Pat Example.md").write_bytes(raw)
    new = chat("Pat Example", PN, dict(days, **{"2026-12-01": [(540, "You", "december")]}), ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert [t for *_, t in messages(vault / "Pat Example.md")] == [
            "plan 1", "plan 2", "plan 3"] + said + ["december"]
    kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
    assert kept.read_bytes() == raw


def test_a_name_holding_a_line_separator_is_read_whole():
    spec = importlib.util.spec_from_file_location("export_merge_under_test", SCRIPT)
    em = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(em)
    for brk in (chr(0x2028), chr(0x2029), chr(0x85)):
        fm = 'contact: "Pat' + brk + 'Example"\nphone: "+15555550123"'
        assert em.parse_fields(fm) == {"contact": "Pat" + brk + "Example", "phone": "+15555550123"}


def test_a_file_the_exporter_copied_since_keeps_no_copy_and_a_lost_link_keeps_one(tmp_path):
    plain, linked = "  [file: plan-2026.pdf]", "  [file: [[Attachments/1a2b3c4d-plan-2026.pdf]]]"
    day = "## 2026-03-01\n\n**10:00 AM** Pat Example: the plan for friday\n%s\n**10:05 AM** You: ok"
    for n, (before, after, kept) in enumerate([(plain, linked, []), (linked, plain, ["Pat Example.md"])]):
        vault, scratch = imessage_folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(pat_imessage(2, day % before).encode("utf-8"))
        new = pat_imessage(3, day % after + "\n\n## 2026-12-01\n\n**09:00 AM** You: december")

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert after + "\n" in (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert moved(vault) == kept


def test_a_vault_file_with_a_byte_order_mark_is_read_as_a_copy(tmp_path):
    old = chat("Pat Example", PN, {"2025-05-17": [(250, "Pat Example", "may")]})
    new = chat("Pat Example", PN, {"2026-11-01": [(600, "You", "november")]}, ts=1797500000)
    for n, at in enumerate(["Pat Example.md", "+" + PHONE + ".md"]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / at).write_bytes(codecs.BOM_UTF8 + old.encode("utf-8"))

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert names(vault) == ["Pat Example.md"]
            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["may", "november"]
            assert moved(vault) == ([] if at == "Pat Example.md" else [at])


MARKERS = ["[Undecryptable message: unavailable]", "[Unsupported message: pollCreationMessageV3]"]


def test_a_copys_marker_pairs_only_with_what_its_other_lines_leave(tmp_path):
    # The marker's own message was deleted for everyone, so the newest export lacks it; the line
    # after it in that minute is there in a newer version (an edit, or without a note under it).
    done = chr(0x2705)
    for n, (unread, (before, after)) in enumerate(
            (u, pair) for u in MARKERS for pair in [
                ("I will come to the potluck", "I will not come to the potluck"),
                ("Book the tasting menu for Friday\n" + done, "Book the tasting menu for Friday")]):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", unread),
                                                      (900, "Pat Example", before)]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", after)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", after, unread, "december"]
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old


def test_a_note_typed_under_a_marker_keeps_the_marker_once(tmp_path):
    for n, unread in enumerate(MARKERS):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"),
                                                      (900, "Pat Example", unread + "\nask Pat again")]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", unread)],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", unread, "december"]
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old


def _summer(off, lines):
    """Five winter days on which a copy's clock agrees with ours, two summer days on which it may
    run off minutes ahead, and lines [(minute, text)] from the same person on a third summer day."""
    d = {"2026-01-%02d" % i: [(600, "Pat Example", "winter line number %d here" % i)] for i in range(5, 10)}
    for i in (6, 7):
        d["2026-07-%02d" % i] = [(600 + off, "Pat Example", "summer line number %d here" % i)]
    d["2026-07-08"] = [(minute + off, "Pat Example", text) for minute, text in lines]
    return d


def test_a_copys_marker_pairs_after_its_other_lines_at_every_clock_offset(tmp_path):
    # One summer the copy's clock ran an hour ahead, so its marker sits at the newest export's time
    # of the line the copy holds an hour later.
    decoded = "I will send the receipt this afternoon"
    n = 0
    for unread in MARKERS:
        # The file holding the marker is kept whole in every case: a marker the export shows as its
        # text, a note typed under the later line, a bare line the export shows with words added.
        for before, after, deleted in [
                ("Meet me at the main entrance\nbring the receipt", "Meet me at the main entrance", False),
                ("[Voice note]", "[Voice note] call you in a bit", False),
                # the marker's message was deleted for everyone: the marker stays
                ("[Image]", "[Image: the blue door]", True)]:
            for off in (60, 0):
                n += 1
                vault, scratch = folders(tmp_path / str(n))
                old = chat("Pat Example", PN, _summer(off, [(735, unread), (795, before)]))
                (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
                days = _summer(0, [(795, after)] if deleted else [(735, decoded), (795, after)])
                days["2026-12-01"] = [(540, "You", "december")]
                new = chat("Pat Example", PN, days, ts=1797500000)

                for _ in range(2):
                    export(vault, scratch, {"Pat Example.md": new})

                    got = messages(vault / "Pat Example.md")
                    july = sorted(t for d, _, _, t in got if d == "2026-07-08")
                    assert july == sorted([unread if deleted else decoded, after]), (unread, before, off)
                    assert len(got) == 10, (unread, before, off)
                    assert moved(vault) == ["Pat Example.md"], (unread, before, off)
                copy = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
                assert copy.read_text(encoding="utf-8") == old


def test_a_note_typed_under_a_marker_gives_way_to_its_decoded_text(tmp_path):
    for n, unread in enumerate(MARKERS):
        vault, scratch = folders(tmp_path / str(n))
        old = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"),
                                                      (900, "Pat Example", unread + "\nask Pat again")]})
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-03-01": [(600, "You", "hello"), (900, "Pat Example", "Te llamo luego")],
                                       "2026-12-01": [(540, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            assert [t for *_, t in messages(vault / "Pat Example.md")] == ["hello", "Te llamo luego", "december"]
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == old


def test_a_line_of_the_members_own_never_pairs_with_the_other_persons(tmp_path):
    # Both sent the same text, or a voice note each, the same minute; the copies differ in which
    # version of each they hold.
    fountain, note = "see you by the fountain", "\nbring the receipt"
    cases = [
        # the member's line was deleted for everyone, and the member typed a note under the other's
        ([("You", fountain), ("Pat Example", fountain + note)], [("Pat Example", fountain)]),
        # a transcript each holds that the other lacks
        ([("You", "[Voice note]"), ("Pat Example", "[Voice note] see you at the door")],
         [("You", "[Voice note] on my way now"), ("Pat Example", "[Voice note]")]),
    ]
    n = 0
    for vault_lines, export_lines in cases:
        for apart in (0, 1):  # the control: the member's line a minute earlier
            n += 1
            vault, scratch = folders(tmp_path / str(n))
            day = lambda lines: [(600, "You", "hello")] + [
                (900 - (apart if who == "You" else 0), who, text) for who, text in lines]
            old = chat("Pat Example", PN, {"2026-03-01": day(vault_lines)})
            (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
            new = chat("Pat Example", PN, {"2026-03-01": day(export_lines), "2026-12-01": [(540, "You", "december")]},
                       ts=1797500000)
            mine = [line for line in export_lines if line[0] == "You"] or [line for line in vault_lines if line[0] == "You"]
            want = sorted([("You", "hello")] + [(w, t.split("\n")[0]) for w, t in mine]
                          + [line for line in export_lines if line[0] != "You"] + [("You", "december")])

            for _ in range(2):
                export(vault, scratch, {"Pat Example.md": new})

                assert sorted((w, t) for _, _, w, t in messages(vault / "Pat Example.md")) == want, (n, apart)
                assert moved(vault) == ["Pat Example.md"], (n, apart)
            kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
            assert kept.read_text(encoding="utf-8") == old


def test_the_newest_copy_of_a_message_wins_over_an_older_one(tmp_path):
    # Two vault copies of one chat, and tonight's export from a fresh database that holds only
    # December. The older copy holds an older text of a message the newer copy also holds.
    base = {"2026-03-0%d" % i: [(600 + i, "Pat Example", "common line number %d" % i)] for i in range(1, 5)}
    decoded = "I will send the receipt this afternoon"
    # Each older text is another version of the newer one: a marker or a bare line the newer copy
    # shows with text (or another message its sender deleted for everyone), a note, an edit. The
    # file at the result's path holding it is kept whole.
    cases = [(unread, decoded) for unread in MARKERS] + [
        (MARKERS[0] + "\nask Pat again", decoded),
        ("[Voice note]", "[Voice note] on my way now"),
        ("Meet me at five at the entrance", "Meet me at six at the entrance")]
    n = 0
    for older_text, newer_text in cases:
        for older_at_target in (True, False):
            n += 1
            vault, scratch = folders(tmp_path / str(n))
            if older_at_target:  # tonight's export names the person "Pat"; the vault knows the fuller name
                older, newer, export_name = "Pat Example.md", "Pat.md", "Pat.md"
            else:
                older, newer, export_name = "Pat E.md", "Pat Example.md", "Pat Example.md"

            def copy(text):
                days = {k: list(v) for k, v in base.items()}
                days["2026-03-03"].append((735, "Pat Example", text))
                return days
            (vault / older).write_bytes(chat(older[:-3], PN, copy(older_text), ts=1795000000).encode("utf-8"))
            (vault / newer).write_bytes(chat(newer[:-3], PN, copy(newer_text), ts=1796000000).encode("utf-8"))
            new = chat(export_name[:-3], PN, {"2026-12-01": [(600, "You", "december")]}, ts=1797500000)
            want_moved = sorted([older if not older_at_target else newer]
                                + (["Pat Example.md"] if older_at_target else []))

            for _ in range(2):
                export(vault, scratch, {export_name: new})

                assert names(vault) == ["Pat Example.md"], (n, older_at_target)
                march = [t for d, _, _, t in messages(vault / "Pat Example.md") if d == "2026-03-03"]
                assert march == ["common line number 3", newer_text], (n, older_at_target)
                assert moved(vault) == want_moved, (n, older_at_target)


def test_a_newer_copy_left_where_it_is_still_wins_over_an_older_one(tmp_path):
    # The newer copy has a note above its first day, so it stays where it is; its messages are
    # combined all the same.
    base = {"2026-03-0%d" % i: [(600 + i, "Pat Example", "common line number %d" % i)] for i in range(1, 5)}
    decoded = "I will send the receipt this afternoon"
    for n, unread in enumerate(MARKERS):
        vault, scratch = folders(tmp_path / str(n))

        def copy(text):
            days = {k: list(v) for k, v in base.items()}
            days["2026-03-03"].append((735, "Pat Example", text))
            return days
        older = chat("Pat Example", PN, copy(unread), ts=1795000000)
        newer = chat("Pat Example", PN, copy(decoded), ts=1796000000).replace(
            "# WhatsApp: Pat Example\n", "# WhatsApp: Pat Example\n\nMy notes.\n")
        (vault / "Pat Example.md").write_bytes(older.encode("utf-8"))
        (vault / "Pat Example (notes).md").write_bytes(newer.encode("utf-8"))
        new = chat("Pat Example", PN, {"2026-12-01": [(600, "You", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat Example.md": new})

            march = [t for d, _, _, t in messages(vault / "Pat Example.md") if d == "2026-03-03"]
            assert march == ["common line number 3", decoded]
            assert (vault / "Pat Example (notes).md").read_text(encoding="utf-8") == newer
            # The file the result replaces holds the marker, which may be another message: kept whole.
            assert moved(vault) == ["Pat Example.md"]
        kept = next((vault.parent.parent / "⚙️ Meta" / "Export merge moved").rglob("Pat Example.md"))
        assert kept.read_text(encoding="utf-8") == older


def test_copies_ending_on_the_same_message_go_newest_export_first(tmp_path):
    # A decode, a transcript or an edit never moves a chat's last message, so two copies exported
    # before and after one end on the same message: the day each was exported, or its newest
    # transcript, tells them apart.
    base = {"2026-03-0%d" % i: [(600 + i, "Pat Example", "common line number %d" % i)] for i in range(1, 5)}
    # The file at the result's path holding the older text is kept whole (see the test above).
    cases = [(MARKERS[0], "I will send the receipt this afternoon"),
             (MARKERS[1], "I will send the receipt this afternoon"),
             ("[Voice note]", "[Voice note] on my way now"),
             ("Meet me at five at the entrance", "Meet me at six at the entrance")]
    for n, (old_text, new_text) in enumerate(cases):
        voice = new_text.startswith("[Voice note]")
        for older_at_target in (True, False):
            vault, scratch = folders(tmp_path / ("%d%s" % (n, "t" if older_at_target else "e")))

            def copy(name, text, day, extra=()):
                days = {k: list(v) for k, v in base.items()}
                days["2026-03-03"].append((735, "Pat Example", text))
                return chat(name, PN, days, ts=1795000000, extra=extra).replace(
                    "last_sync: 2026-12-16", "last_sync: " + day)
            if older_at_target:  # tonight's export says "Pat"; the vault knows "Pat Example"
                older, newer, contact = "Pat Example", "Pat", "Pat"
            else:
                older, newer, contact = "Pat E", "Pat Example", "Pat Example"
            # Exported the same day, a transcript's time tells them apart; else the day does.
            (vault / (older + ".md")).write_bytes(copy(older, old_text, "2026-03-06" if voice else "2026-03-05").encode("utf-8"))
            (vault / (newer + ".md")).write_bytes(copy(newer, new_text, "2026-03-06", ["last_transcript_ts: 1795003600"] if voice else ()).encode("utf-8"))
            new = chat(contact, PN, {"2026-12-01": [(600, "You", "december")]}, ts=1797500000)

            for _ in range(2):
                export(vault, scratch, {contact + ".md": new})

                assert names(vault) == ["Pat Example.md"]
                march = [t for d, _, _, t in messages(vault / "Pat Example.md") if d == "2026-03-03"]
                assert march == ["common line number 3", new_text]
                assert moved(vault) == sorted([(newer if older_at_target else older) + ".md"]
                                             + (["Pat Example.md"] if older_at_target else []))


def test_the_file_a_result_replaces_keeps_its_own_frontmatter_values(tmp_path):
    # A value the member set (tags) differs between two copies: the file at the result's path keeps
    # its own, and the other copy, moved whole, keeps the other.
    vault, scratch = folders(tmp_path)
    base = {"2026-03-0%d" % i: [(600 + i, "Pat Example", "common line number %d" % i)] for i in range(1, 5)}
    number = "+%s.md" % PHONE
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, base, ts=1795000000, extra=["tags: [family]"]).encode("utf-8"))
    (vault / number).write_bytes(chat("+" + PHONE, PN, base, ts=1796000000, extra=["tags: [work]"]).encode("utf-8"))
    new = chat("Pat", PN, {"2026-12-01": [(600, "You", "december")]}, ts=1797500000)
    kept = vault.parent.parent / "⚙️ Meta" / "Export merge moved" / datetime.date.today().isoformat() / vault.name

    for _ in range(2):
        export(vault, scratch, {"Pat.md": new})

        assert names(vault) == ["Pat Example.md"]
        assert "tags: [family]" in (vault / "Pat Example.md").read_text(encoding="utf-8").split("\n")
        assert moved(vault) == [number]
        assert "tags: [work]" in (kept / number).read_text(encoding="utf-8").split("\n")


def test_a_shorter_form_of_a_name_another_copy_has_never_names_the_chat(tmp_path):
    # Two copies with names fuller than the export's: whichever is newer, the chat keeps the
    # fullest, and the other person's lines carry it.
    for n, (older, newer) in enumerate((("Pat Example", "Pat E"), ("Pat E", "Pat Example"))):
        vault, scratch = folders(tmp_path / str(n))
        (vault / (older + ".md")).write_bytes(chat(older, PN, {"2026-03-01": [(600, older, "a line from march")]}, ts=1795000000).encode("utf-8"))
        (vault / (newer + ".md")).write_bytes(chat(newer, PN, {"2026-03-01": [(600, newer, "a line from march")],
                                                               "2026-06-01": [(600, newer, "a line from june")]}, ts=1796000000).encode("utf-8"))
        new = chat("Pat", PN, {"2026-12-01": [(600, "Pat", "december")]}, ts=1797500000)

        for _ in range(2):
            export(vault, scratch, {"Pat.md": new})

            assert names(vault) == ["Pat Example.md"]
            assert 'contact: "Pat Example"' in (vault / "Pat Example.md").read_text(encoding="utf-8").split("\n")
            lines = messages(vault / "Pat Example.md")
            assert sorted(t for _, _, _, t in lines) == ["a line from june", "a line from march", "december"]
            assert {who for _, _, who, _ in lines} == {"Pat Example"}


def test_a_group_member_labelled_by_id_in_one_copy_is_one_sender(tmp_path):
    # A fresh database has no name for a member it only knows from history, so the exporter labels
    # them by an id where an older copy has their name. Once a line both copies hold shows they are
    # one member, a message with another version in one copy (a marker decoded since, a note typed
    # under it, a transcript, an edit) is one message, under either label.
    group = "120363000000000001@g.us"
    pat_id, kim_id = "Unknown member 1a2b3c", "Unknown member 4d5e6f"
    shared = [(600, "Pat Example", "the first shared group line"), (601, "You", "a second shared group line"),
              (602, "Lee Example", "a reply from the third member")]

    def group_chat(days, ts):
        return chat("Group Example", group, days, phone=None, chat_type="group", ts=ts)

    def day(pat, more):
        return [(m, pat if who == "Pat Example" else who, t) for m, who, t in shared] + more

    def at_1140(vault):
        return sorted((who, t) for d, clk, who, t in messages(vault / "Group Example.md")
                      if (d, clk) == ("2026-11-20", "11:40 AM"))

    runs = []
    for old_text, new_text in ((MARKERS[0], "I will send the receipt this afternoon"),
                               ("I will send the receipt this afternoon\nask Pat again", "I will send the receipt this afternoon"),
                               ("[Voice note]", "[Voice note] on my way now"),
                               ("Meet me at five at the entrance", "Meet me at six at the entrance")):
        for in_vault, in_export in (("Pat Example", pat_id), (pat_id, "Pat Example")):
            runs.append(({"2026-11-20": day(in_vault, [(700, in_vault, old_text)])},
                         {"2026-11-20": day(in_export, [(700, in_export, new_text)])},
                         [(in_export, new_text)]))
    # Never across members: Pat's marker stays a message of its own beside another member's line
    # that minute, when that member's id is not the one Pat's lines showed, and when one line only
    # happens to match another member's (no proof against Pat's lines under Pat's own name).
    other = (kim_id, "a line only the other member sent")
    runs.append(({"2026-11-20": day("Pat Example", [(700, "Pat Example", MARKERS[0])])},
                 {"2026-11-20": day(pat_id, [(700,) + other])},
                 sorted([("Pat Example", MARKERS[0]), other])))
    runs.append(({"2026-11-20": day("Pat Example", [(650, "Pat Example", "the same words at the same minute"),
                                                     (700, "Pat Example", MARKERS[0])])},
                 {"2026-11-20": day("Pat Example", [(650, kim_id, "the same words at the same minute"), (700,) + other])},
                 sorted([("Pat Example", MARKERS[0]), other])))
    for n, (old_days, new_days, want) in enumerate(runs):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Group Example.md").write_bytes(group_chat(old_days, 1796000000).encode("utf-8"))
        new = group_chat(dict(new_days, **{"2026-12-01": [(600, "You", "december")]}), 1797500000)

        for _ in range(2):
            export(vault, scratch, {"Group Example.md": new})

            assert at_1140(vault) == want, n


def test_a_group_member_labelled_both_ways_in_one_export_is_one_sender(tmp_path):
    # The bridge keeps a sender's name with each message, so one export can label a member by an
    # id on one day (history stored without a push name) and by name on another, where an older
    # copy names them throughout. A message with another version in that copy is still one
    # message, when fewer of the lines both copies hold are under the id, and when as many are.
    group = "120363000000000001@g.us"
    pat_id = "Unknown member 1a2b3c"

    def group_chat(days, ts):
        return chat("Group Example", group, days, phone=None, chat_type="group", ts=ts)

    def lines(day, who, n):
        return [(600 + k, who, "%s group line number %d" % (day, k)) for k in range(n)]

    n = 0
    for old_text, new_text in ((MARKERS[0], "I will send the receipt this afternoon"),
                               ("I will send the receipt this afternoon\nask Pat again",
                                "I will send the receipt this afternoon"),
                               ("[Voice note]", "[Voice note] on my way now"),
                               ("Meet me at five by the side gate", "Meet me at six by the side gate")):
        for by_id, by_name in ((2, 3), (2, 2)):
            n += 1
            vault, scratch = folders(tmp_path / str(n))
            old = {"2026-11-18": lines("first", "Pat Example", by_id) + [(700, "Pat Example", old_text)],
                   "2026-11-19": lines("second", "Pat Example", by_name)}
            new = {"2026-11-18": lines("first", pat_id, by_id) + [(700, pat_id, new_text)],
                   "2026-11-19": lines("second", "Pat Example", by_name),
                   "2026-12-01": [(600, "You", "december")]}
            (vault / "Group Example.md").write_bytes(group_chat(old, 1796000000).encode("utf-8"))

            for _ in range(2):
                export(vault, scratch, {"Group Example.md": group_chat(new, 1797500000)})

                assert [(who, t) for d, clk, who, t in messages(vault / "Group Example.md")
                        if (d, clk) == ("2026-11-18", "11:40 AM")] == [(pat_id, new_text)], n


def test_the_file_a_result_replaces_keeps_its_values_over_the_ones_the_export_carries(tmp_path):
    # The exporter carries the keys it does not write from the file at its own path ("Pat.md").
    # When the result goes to another copy's path ("Pat Example.md", the fuller name), that file
    # keeps its own values, a key only it has too, whichever copy is newer; "Pat.md" goes to the
    # moved folder whole, with its own.
    shared = {"2026-02-05": [(600, "Pat Example", "a shared line from february"),
                             (610, "You", "a shared reply from february")]}
    carried = ["tags: [work]", "rating: 5"]
    new = chat("Pat", LID, dict(shared, **{"2026-12-01": [(600, "Pat", "december")]}), aliases=[PN],
               ts=1797500000, extra=carried)
    for n, (target_ts, own_ts) in enumerate(((1795000000, 1796000000), (1796000000, 1795000000))):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, shared, ts=target_ts, extra=[
            "tags: [family]", "aliases: [Patty]"]).encode("utf-8"))
        (vault / "Pat.md").write_bytes(chat("Pat", PN, shared, ts=own_ts, extra=carried).encode("utf-8"))
        kept = (vault.parent.parent / "⚙️ Meta" / "Export merge moved" / datetime.date.today().isoformat()
                / vault.name)

        for _ in range(2):
            export(vault, scratch, {"Pat.md": new})

            fm = (vault / "Pat Example.md").read_text(encoding="utf-8").split("\n---\n")[0].split("\n")
            assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat.md"]
            assert {"tags: [family]", "aliases: [Patty]", "rating: 5"} <= set(fm) and "tags: [work]" not in fm
            assert set(carried) <= set((kept / "Pat.md").read_text(encoding="utf-8").split("\n"))


def test_a_list_written_an_item_per_line_stays_whole(tmp_path):
    # A member's list written an item per line: the WhatsApp exporter carries its key without the
    # items ("tags:"), and the iMessage one rewrites a list ("[a, b]") an item per line. Either way
    # the file keeps its own entry, whole, with no item line left behind under it.
    vault, scratch = folders(tmp_path / "whatsapp")
    items = ["tags:", "  - first topic", "  - second topic"]
    march = {"2026-03-01": [(600, "Pat Example", "a line from march")]}
    both = dict(march, **{"2026-12-15": [(1200, "Pat Example", "a line from december")]})
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, march, ts=1795000000, extra=items).encode("utf-8"))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, both, extra=["tags:"])})

        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == chat("Pat Example", PN, both, extra=items)

    vault, scratch = imessage_folders(tmp_path / "imessage")
    body = "## 2026-03-01\n\n**10:00 AM** Pat Example: a line from march"
    later = body + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: a line from december"
    flow = "kind: direct\ntopics: [first topic, second topic]\n"
    (vault / "Pat Example.md").write_bytes(pat_imessage(1, body).replace("kind: direct\n", flow).encode("utf-8"))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": pat_imessage(2, later).replace(
            "kind: direct\n", "kind: direct\ntopics:\n- first topic\n- second topic\n")})

        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == pat_imessage(2, later).replace(
            "kind: direct\n", flow)


def test_a_copy_that_does_not_read_back_exactly_can_still_name_the_chat(tmp_path):
    # The fuller name is on a file whose layout no longer reads back exactly (a blank line taken
    # out by hand). The chat still takes that name and that file's values, and the file is kept
    # whole in the moved folder.
    vault, scratch = folders(tmp_path)
    shared = {"2026-02-05": [(600, "Pat Example", "a shared line from february"),
                             (610, "You", "a shared reply from february")]}
    odd = chat("Pat Example", PN, shared, ts=1795000000, extra=["tags: [family]"]).replace(
        "\n\n**10:00 AM**", "\n**10:00 AM**", 1)
    (vault / "Pat Example.md").write_bytes(odd.encode("utf-8"))
    (vault / "Pat.md").write_bytes(chat("Pat", PN, shared, ts=1796000000).encode("utf-8"))
    new = chat("Pat", LID, dict(shared, **{"2026-12-01": [(600, "Pat", "december")]}), aliases=[PN],
               ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"Pat.md": new})

        fm = (vault / "Pat Example.md").read_text(encoding="utf-8").split("\n---\n")[0].split("\n")
        assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat Example.md", "Pat.md"]
        assert {'contact: "Pat Example"', "tags: [family]"} <= set(fm)
        assert [t for *_, t in messages(vault / "Pat Example.md")] == [
            "a shared line from february", "a shared reply from february", "december"]


def test_the_other_persons_lines_all_take_the_chats_fuller_name(tmp_path):
    # The export's own lines can carry a push name ("Pat E.") where its contact is shorter still
    # ("P"), and the vault knows the person as "Pat Example": every line of theirs takes that name.
    vault, scratch = folders(tmp_path)
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, {"2026-03-01": [
        (600, "Pat Example", "a line the fuller copy holds")]}, ts=1795000000).encode("utf-8"))
    new = chat("P", LID, {"2026-12-01": [(600, "Pat E.", "a december line under a push name")]}, aliases=[PN],
               ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"P.md": new})

        assert names(vault) == ["Pat Example.md"]
        assert {who for _, _, who, _ in messages(vault / "Pat Example.md")} == {"Pat Example"}


# A member's own frontmatter lines in shapes no exporter writes: a comment between a list's items,
# a list and a quoted text continued at the start of a line, a key written twice, a block of text
# that keeps its last line breaks, keys quoted, holding a space or an accented letter, a list
# printed as JSON.
OWN_LINES = ["tags:", "- first topic", "# a remark kept by hand", "- second topic",
             "topics: [first topic,", "second topic]", "rating: 3",
             'summary: "line one of a block', 'item from a hand edit"',
             "related people:", "- Sam Example", chr(0xE9) + "lan list:", "  - Lee Example",
             '"hand list":', "- item from a hand edit", "rating: 5",
             "items: [", '  "first topic",', '  "second topic"', "]",
             "notes: |+", "  line one of a block", ""]
BRIDGE_KEYS = {"type", "contact", "phone", "jid", "alias_jids", "chat_type", "message_count",
               "first_message", "last_message", "last_message_ts", "last_transcript_ts", "last_sync",
               "participants_count"}


def bridge_carried(lines):
    """The lines the WhatsApp bridge carries from the file at its own path
    (extractNonCanonicalFrontmatter): each unindented line holding a colon, for a key it does not
    write. No item of a list, no line a value continues on."""
    return [ln for ln in lines if ln.strip() and ln[0] not in " \t" and ln.find(":") > 0
            and ln[:ln.index(":")].strip() not in BRIDGE_KEYS]


def test_the_replaced_files_own_frontmatter_lines_stay_as_written(tmp_path):
    # Each exporter carries a member's lines its own way: the WhatsApp bridge only the lines that
    # start with a key, the iMessage exporter rewritten by its YAML library, sorted among its own
    # keys. The file keeps them as and where it held them, and reads them back as the same values.
    vault, scratch = folders(tmp_path / "whatsapp")
    march = {"2026-03-01": [(600, "Pat Example", "a line from march")]}
    both = dict(march, **{"2026-12-15": [(1200, "Pat Example", "a line from december")]})
    (vault / "Pat Example.md").write_bytes(
        chat("Pat Example", PN, march, ts=1795000000, extra=OWN_LINES).encode("utf-8"))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, both, extra=bridge_carried(OWN_LINES))})

        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == chat("Pat Example", PN, both,
                                                                               extra=OWN_LINES)

    vault, scratch = imessage_folders(tmp_path / "imessage")
    body = "## 2026-03-01\n\n**10:00 AM** Pat Example: a line from march"
    later = body + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: a line from december"
    own = "\n".join(OWN_LINES) + "\n"
    (vault / "Pat Example.md").write_bytes(
        pat_imessage(1, body).replace("kind: direct\n", "kind: direct\n" + own).encode("utf-8"))
    rewritten = pat_imessage(2, later).replace(
        "kind: direct\n", "hand list:\n- item from a hand edit\nitems:\n- first topic\n- second topic\n"
        "kind: direct\n").replace(
        "type: imessage-chat\n", "notes: 'line one of a block\n\n\n  '\nrating: 5\nrelated people:\n"
        "- Sam Example\nsummary: line one of a block item from a hand edit\ntags:\n- first topic\n"
        "- second topic\ntopics:\n- first topic\n- second topic\ntype: imessage-chat\n"
        + chr(0xE9) + "lan list:\n- Lee Example\n")

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": rewritten})

        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == pat_imessage(2, later).replace(
            "kind: direct\n", "kind: direct\n" + own)

    yaml = pytest.importorskip("yaml")
    values = yaml.safe_load((vault / "Pat Example.md").read_text(encoding="utf-8").split("---\n")[1])
    assert {key: values[key] for key in yaml.safe_load(own)} == yaml.safe_load(own)
    assert values["message_count"] == 2 and values["type"] == "imessage-chat"


# A member's values holding lines that read like an exporter's entries: a list printed as JSON
# with an exporter's key inside, a quoted text continued on a line that starts with one, a block of
# text holding a quote.
VALUE_LINES = ["meta: {", '"type": "friend",', '"contact": "Sam Example"', "}",
               'bio: "line one of a block', 'jid: item from a hand edit"',
               "notes: |", '  he said "hi', "rating: 5"]


def test_a_line_inside_a_members_value_is_never_the_exporters(tmp_path):
    # Such a line is the value's: never the chat's id or last message, and never replaced with the
    # exporter's entry. An entry the exporter adds goes where it writes it, and a list it writes is
    # its own, whole: a remark typed between the items goes with them.
    vault, scratch = folders(tmp_path / "whatsapp")
    march = {"2026-03-01": [(600, "Pat Example", "a line from march")]}
    both = dict(march, **{"2026-12-15": [(1200, "Pat Example", "a line from december")]})
    (vault / "Pat Example.md").write_bytes(
        chat("Pat Example", PN, march, ts=1795000000, extra=VALUE_LINES).encode("utf-8"))
    expected = chat("Pat Example", PN, both, aliases=[LID], extra=VALUE_LINES)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, both, aliases=[LID],
                                                       extra=bridge_carried(VALUE_LINES))})

        assert names(vault) == ["Pat Example.md"]
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == expected

    vault, scratch = imessage_folders(tmp_path / "imessage")
    body = "## 2026-03-01\n\n**10:00 AM** Pat Example: a line from march"
    later = body + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: a line from december"
    member = ('---\nabout: {\n"type": "friend",\n"contact": "Sam Example"\n}\n'
              'bio: "line one of a block\nlast_message_ts: 1799999999"\n')
    notes = 'notes: |\n  he said "hi\ntype: imessage-chat\n'
    (vault / "Pat Example.md").write_bytes((member + pat_imessage(1, body)[4:].replace(
        "- iMessage;-;+15555550100\n", "- iMessage;-;+15555550100\n# a remark kept by hand\n"
        "- iMessage;-;+15555550199\n").replace("type: imessage-chat\n", notes)).encode("utf-8"))
    # The iMessage exporter's own rewrite: its YAML library reads the member's values and writes
    # them its way, sorted among its own keys.
    rewritten = pat_imessage(2, later).replace(
        "---\n", "---\nabout:\n  contact: Sam Example\n  type: friend\n"
        "bio: 'line one of a block last_message_ts: 1799999999'\n", 1).replace(
        "type: imessage-chat\n", "notes: 'he said \"hi\n\n  '\ntype: imessage-chat\n")

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": rewritten})

        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == member + pat_imessage(
            2, later)[4:].replace("type: imessage-chat\n", notes)

    yaml = pytest.importorskip("yaml")
    values = yaml.safe_load(expected.split("---\n")[1])
    assert values["meta"] == {"type": "friend", "contact": "Sam Example"} and values["jid"] == PN
    values = yaml.safe_load((vault / "Pat Example.md").read_text(encoding="utf-8").split("---\n")[1])
    assert values["bio"] == "line one of a block last_message_ts: 1799999999"
    assert values["chat_guids"] == ["iMessage;-;+15555550100"] and values["last_message_ts"] == 1797000000
    assert values["notes"] == 'he said "hi\n' and values["message_count"] == 2


def test_a_second_run_leaves_the_frontmatter_as_the_first_wrote_it(tmp_path):
    # The result takes a fuller-named copy's path. The iMessage exporter carried a key from the
    # file at its own path, sorted among its own, and that file then goes to the moved folder, so
    # the next export carries nothing: the second run writes what the first wrote.
    vault, scratch = imessage_folders(tmp_path)
    body = "## 2026-03-01\n\n**10:00 AM** Pat Example: a shared line from march"
    later = body + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: a line from december"
    (vault / "Pat Example.md").write_bytes(pat_imessage(1, body).replace(
        "type: imessage-chat\n", "type: imessage-chat\nhand list: [Lee Example]\n").encode("utf-8"))
    (vault / "Pat.md").write_bytes(pat_imessage(1, body.replace("Pat Example:", "Pat:")).replace(
        "'Pat Example'", "'Pat'").replace("message_count: 1\n", "message_count: 1\nrating: 5\n").encode("utf-8"))
    new = pat_imessage(2, later.replace("Pat Example:", "Pat:")).replace("'Pat Example'", "'Pat'")

    export(vault, scratch, {"Pat.md": new.replace("message_count: 2\n", "message_count: 2\nrating: 5\n")})
    first = (vault / "Pat Example.md").read_text(encoding="utf-8")
    export(vault, scratch, {"Pat.md": new})

    assert names(vault) == ["Pat Example.md"]
    assert {"hand list: [Lee Example]", "rating: 5"} <= set(first.split("\n"))
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == first


def test_a_fuller_named_copy_where_no_message_reads_stays_where_it_is(tmp_path):
    # The fuller-named copy holds the chat's frontmatter, but no read finds a message line in it
    # (another clock, hour headings). It keeps its place, so its lines stay in the live vault.
    shared = {"2026-02-05": [(600, "Pat Example", "a shared line from february")]}
    new = chat("Pat", LID, dict(shared, **{"2026-12-01": [(600, "Pat", "december")]}), aliases=[PN],
               ts=1797500000)
    head = chat("Pat Example", PN, shared, ts=1795000000).split("\n---\n")[0] + "\n---\n\n# WhatsApp: Pat Example\n\n"
    for n, body in enumerate(("## 2025-06-01\n\n**14:05** Pat Example: a 24-hour line\n",
                              "## 2025-06-01\n\n### 14:05 Pat Example\nA 24-hour line\n")):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes((head + body).encode("utf-8"))

        for _ in range(2):
            export(vault, scratch, {"Pat.md": new})

            assert names(vault) == ["Pat Example.md", "Pat.md"] and moved(vault) == []
            assert (vault / "Pat Example.md").read_text(encoding="utf-8") == head + body


@pytest.mark.skipif(not hasattr(os, "chflags") or not hasattr(stat, "UF_IMMUTABLE")
                    or os.geteuid() == 0, reason="needs a file its owner cannot replace")
def test_a_locked_file_the_result_keeps_a_copy_of_leaves_no_copy_behind(tmp_path):
    # The file at the result's path does not read back exactly, so the result keeps a copy of it
    # first, and it is locked in Finder, so the result cannot take its place. Each run says which
    # file it could not replace, and leaves no copy of it behind.
    shared = {"2026-02-05": [(600, "Pat Example", "a shared line from february"),
                             (610, "You", "a shared reply from february")]}
    odd = chat("Pat Example", PN, shared, ts=1795000000).replace("\n\n**10:00 AM**", "\n**10:00 AM**", 1)
    exports = ({"Pat.md": chat("Pat", LID, dict(shared, **{"2026-12-01": [(600, "Pat", "december")]}),
                               aliases=[PN], ts=1797500000)},
               {"Pat Example.md": chat("Pat Example", PN, dict(shared, **{"2026-12-01": [
                   (600, "Pat Example", "december")]}), ts=1797500000)})
    for n, written in enumerate(exports):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(odd.encode("utf-8"))
        os.chflags(vault / "Pat Example.md", stat.UF_IMMUTABLE)
        try:
            for _ in range(2):
                if scratch.exists():
                    for p in scratch.rglob("*"):
                        os.chflags(p, 0)
                    shutil.rmtree(scratch)
                shutil.copytree(vault, scratch)
                for p in scratch.rglob("*"):
                    os.chflags(p, 0)  # the exporter writes its own files
                for name, text in written.items():
                    (scratch / name).write_bytes(text.encode("utf-8"))
                r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                                   capture_output=True, text=True, encoding="utf-8")
                failed = [line for line in r.stdout.split("\n") if "FAILED" in line]

                assert r.returncode == 1 and len(failed) == 1 and "Pat Example.md" in failed[0], r.stdout
                assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        finally:
            for p in (tmp_path / str(n)).rglob("*"):
                os.chflags(p, 0)
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == odd


@pytest.mark.skipif(not hasattr(os, "chflags") or not hasattr(stat, "UF_IMMUTABLE")
                    or os.geteuid() == 0, reason="needs a file its owner cannot move")
def test_a_copy_that_cannot_be_moved_aside_stays_whole_and_loses_no_message(tmp_path):
    # Known limit: a copy the merge cannot move aside (locked in Finder) stays where it is, whole,
    # and the run exits 1 naming it. The chat's file holds every message of both, so a message
    # both hold shows in each until the chat next changes; then the copy is moved aside.
    vault, scratch = folders(tmp_path)
    shared = {"2026-11-02": [(700, "Pat Example", "a shared line")]}
    older = dict(shared, **{"2026-01-05": [(600, "Pat Example", "an older line the export lacks")]})
    (vault / "Archive").mkdir()
    copy = vault / "Archive" / "Pat Example.md"
    copy.write_bytes(chat("Pat Example", PN, older).encode("utf-8"))
    tonight = dict(shared, **{"2026-12-15": [(600, "You", "a new line from tonight")]})
    later = dict(tonight, **{"2026-12-16": [(660, "Pat Example", "a december line after the edit")]})

    def run(written, code):
        if scratch.exists():
            for p in scratch.rglob("*"):
                os.chflags(p, 0)
            shutil.rmtree(scratch)
        shutil.copytree(vault, scratch)
        for p in scratch.rglob("*"):
            os.chflags(p, 0)  # the exporter writes its own files
        for name, text in written.items():
            (scratch / name).write_bytes(text.encode("utf-8"))
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), str(vault), str(scratch)],
                           capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == code, r.stdout + r.stderr
        return r.stdout

    os.chflags(copy, stat.UF_IMMUTABLE)
    try:
        out = run({"Pat Example.md": chat("Pat Example", PN, tonight, ts=1797500000)}, 1)
    finally:
        os.chflags(copy, 0)

    assert "Archive/Pat Example.md: not moved aside" in out
    assert [t for *_, t in messages(vault / "Pat Example.md")] == [
        "an older line the export lacks", "a shared line", "a new line from tonight"]
    assert copy.read_text(encoding="utf-8") == chat("Pat Example", PN, older) and moved(vault) == []

    run({}, 0)  # the chat did not change: the exporter wrote nothing

    assert copy.exists() and moved(vault) == []

    run({"Pat Example.md": chat("Pat Example", PN, later, ts=1797600000)}, 0)

    assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat Example.md"]
    assert [t for *_, t in messages(vault / "Pat Example.md")] == [
        "an older line the export lacks", "a shared line", "a new line from tonight",
        "a december line after the edit"]


def test_a_name_holding_a_colon_never_moves_into_a_line(tmp_path):
    # Lines read "sender: text", so a line can never carry a name holding ": ": the chat keeps the
    # name, and each line keeps its own sender and text, run after run.
    vault, scratch = folders(tmp_path)
    (vault / "Pat_ Example.md").write_bytes(chat("Pat: Example", PN, {"2026-01-05": [(600, "Pat: Example", "january")]},
                                                 ts=1795000000).encode("utf-8"))
    (vault / "….md").write_bytes(chat("…", PN, {"2026-02-01": [(600, "…", "a line from february")]},
                                     ts=1796000000).encode("utf-8"))
    new = chat("P", PN, {"2026-12-01": [(600, "You", "december")]}, ts=1797500000)

    for _ in range(2):
        export(vault, scratch, {"P.md": new})

        assert names(vault) == ["Pat_ Example.md"]
        assert 'contact: "Pat: Example"' in (vault / "Pat_ Example.md").read_text(encoding="utf-8").split("\n")
        assert [(who, t) for _, _, who, t in messages(vault / "Pat_ Example.md")] == [
            ("Pat", "Example: january"), ("…", "a line from february"), ("You", "december")]


OLD_DAY = {"2025-06-01": [(600, "Pat Example", "a line from june 2025")]}
MARCH_DAY = {"2026-03-01": [(600, "Pat Example", "a line from march")]}
DECEMBER_DAY = {"2026-12-15": [(1200, "Pat Example", "a line from december")]}
JUNE_BODY = "## 2025-06-01\n\n**10:00 AM** Pat Example: a line from june 2025\n\n"
MARCH_BODY = "## 2026-03-01\n\n**10:00 AM** Pat Example: a line from march"
LATER_BODY = MARCH_BODY + "\n\n## 2026-12-15\n\n**08:00 PM** Pat Example: a line from december"


def wrapped_imessage(count: int, body: str) -> str:
    """An iMessage chat file as the exporter's YAML library writes it, holding two texts of the
    member's that it wraps at 80 columns right before " - ": one holding "'", with a later line
    that ends in "'", and one holding '"' that no line closes."""
    return ("---\nabout: Lunch with Lee Example, we talked about the long trip" + "!" * 21
            + "\n  - 'book flights first, then the hotel\nchat_guids:\n- iMessage;-;+15555550100\n"
            "chat_note: the Examples'\ncontact: Pat Example\nkind: direct\nlast_message_ts: 1797000000\n"
            f"message_count: {count}\nsummary: Called Pat Example about the long trip" + "!" * 19
            + ', and we agreed\n  - "book flights first, then the hotel\ntype: imessage-chat\n---\n\n'
            + body)


def test_a_members_text_the_exporter_wraps_onto_a_dash_line_stays_text(tmp_path):
    # YAML reads the line a text is wrapped onto as more of that text, whatever it starts with: a
    # "- " and a quote mark there open nothing, whether a later line ends in that mark or none
    # does. The chat keeps its file and every message.
    vault, scratch = imessage_folders(tmp_path)
    (vault / "Pat Example.md").write_bytes(wrapped_imessage(2, JUNE_BODY + MARCH_BODY).encode("utf-8"))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": wrapped_imessage(2, LATER_BODY)})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == wrapped_imessage(
            3, JUNE_BODY + LATER_BODY)


def test_a_members_line_is_read_as_yaml_reads_it(tmp_path):
    # Compact JSON (no space after a colon) holding " #", a key that starts with "-", and a quoted
    # text that starts on a line of its own (after an anchor, too) and goes on at the start of the
    # next: each is the member's, read as YAML reads it, kept once where they typed it. The
    # exporter's entries around them take the export's values, and the chat keeps every message.
    # The bridge reads each line on its own, so it may write this chat's export under a longer
    # name instead; test_a_copy_at_the_chats_own_name_keeps_the_chat covers that.
    vault, scratch = folders(tmp_path / "whatsapp")
    json_line, dash_key = 'src: {"app":"Chat #2"}', "-reviewed-by-hand: yes"
    tail = ["bio:", '  "line one of a block', 'jid: item from a hand edit"', "notes: &n",
            '  "line two of a block', 'last_message: item from a hand edit"', "rating: 5"]

    def typed(text):
        return text.replace("---\ntype:", "---\n%s\ntype:" % dash_key, 1).replace(
            'chat_type: "direct"', json_line + '\nchat_type: "direct"', 1)

    (vault / "Pat Example.md").write_bytes(typed(chat(
        "Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000, extra=tail)).encode("utf-8"))
    new = chat("Pat Example", PN, dict(MARCH_DAY, **DECEMBER_DAY), ts=1797500000,
               extra=bridge_carried([dash_key, json_line] + tail))
    expected = typed(chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY, **DECEMBER_DAY), ts=1797500000,
                          extra=tail))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": new})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == expected

    vault, scratch = imessage_folders(tmp_path / "imessage")
    typed = ('---\nabout: {"app":"Chat #2"}\nchat_guids:\n- iMessage;-;+15555550100\ncontact: Pat Example\n'
             "kind: direct\nlast_message_ts: %d\nmessage_count: %d\ntype: imessage-chat\n"
             "-reviewed-by-hand: yes\n---\n\nA remark kept above the first day.\n\n")
    (vault / "Pat Example.md").write_bytes((typed % (1795000000, 2) + JUNE_BODY + MARCH_BODY).encode("utf-8"))
    # The iMessage exporter's own rewrite: its YAML library reads the member's values and writes
    # them its way, sorted among its own keys.
    rewritten = ("---\n-reviewed-by-hand: true\nabout:\n  app: 'Chat #2'\nchat_guids:\n"
                 "- iMessage;-;+15555550100\ncontact: Pat Example\nkind: direct\nlast_message_ts: 1797500000\n"
                 "message_count: 2\ntype: imessage-chat\n---\n\n" + LATER_BODY)

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": rewritten})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == typed % (
            1797500000, 3) + JUNE_BODY + LATER_BODY

    yaml = pytest.importorskip("yaml")
    values = yaml.safe_load(expected.split("---\n")[1])
    assert values["src"] == {"app": "Chat #2"} and values["-reviewed-by-hand"] is True
    assert values["bio"] == "line one of a block jid: item from a hand edit" and values["jid"] == PN
    assert values["notes"] == "line two of a block last_message: item from a hand edit"
    assert values["last_message"] == datetime.date(2026, 12, 15)
    assert values["message_count"] == 3 and values["rating"] == 5
    values = yaml.safe_load((vault / "Pat Example.md").read_text(encoding="utf-8").split("---\n")[1])
    assert values["about"] == {"app": "Chat #2"} and values["chat_guids"] == ["iMessage;-;+15555550100"]
    assert values["-reviewed-by-hand"] is True and values["message_count"] == 3


def test_a_quote_a_typo_leaves_open_never_hides_the_chat(tmp_path):
    # YAML reads no frontmatter holding a quote that never closes, but the exporters read it line
    # by line, so the export lands on it. The merge reads that line on its own too: the chat keeps
    # its file, its fuller name and every message, and the typo stays where the member typed it.
    # A typo in another copy is never carried into the result.
    typo = 'note: "call back with the times'
    shorter = {d: [(m, "Pat", t) for m, _, t in v] for d, v in dict(MARCH_DAY, **DECEMBER_DAY).items()}
    every = ["a line from december", "a line from june 2025", "a line from march"]

    def typed(text):
        return text.replace("---\ntype:", "---\n%s\ntype:" % typo, 1)

    vault, scratch = folders(tmp_path / "daily")
    (vault / "Pat Example.md").write_bytes(
        typed(chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000)).encode("utf-8"))

    for _ in range(2):
        export(vault, scratch, {"Pat Example.md": chat("Pat Example", PN, dict(MARCH_DAY, **DECEMBER_DAY),
                                                       ts=1797500000, extra=[typo])})

        assert names(vault) == ["Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == typed(chat(
            "Pat Example", PN, dict(OLD_DAY, **MARCH_DAY, **DECEMBER_DAY), ts=1797500000))

    for n, (fuller, other) in enumerate(((typo, None), (None, 'mood: "open to a call'))):
        vault, scratch = folders(tmp_path / ("named%d" % n))
        text = chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000)
        (vault / "Pat Example.md").write_bytes((typed(text) if fuller else text).encode("utf-8"))
        extra = [other] if other else []
        (vault / "Pat.md").write_bytes(chat("Pat", LID, {"2026-03-01": shorter["2026-03-01"]}, aliases=[PN],
                                            ts=1796000000, extra=extra).encode("utf-8"))

        for _ in range(2):
            export(vault, scratch, {"Pat.md": chat("Pat", LID, shorter, aliases=[PN], ts=1797500000,
                                                   extra=extra)})

            result = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat.md"]
            assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == every
            assert (result.split("\n")[1] == typo) == bool(fuller) and "mood" not in result


def test_a_line_naming_an_anchor_is_never_carried_alone(tmp_path):
    # Another copy's line holding a YAML anchor or alias inside a list or map ("[*t, Pat]") names
    # an entry of that copy. Carried alone, it names one the result lacks, holds below it or
    # defines again, and YAML then reads none of the frontmatter, although each copy read. It
    # stays in the moved copy; a line with no anchor or alias is carried.
    yaml = pytest.importorskip("yaml")
    shorter = {d: [(m, "Pat", t) for m, _, t in v] for d, v in dict(MARCH_DAY, **DECEMBER_DAY).items()}
    cases = [([], ["team: &t [Lee, Sam]", "crew: [*t, Pat]"]),
             (["team: &t [Lee, Sam]"], ["team: &t [Lee, Sam]", "crew: [*t, Pat]"]),
             (["notes: &n [Lee]"], ["crew: [&n Sam]"]),
             (["team: [Lee, Sam]"], ["team: [Lee, Sam]", "crew: [Lee, Sam, Pat]"])]
    for n, (named, other) in enumerate(cases):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(
            chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000, extra=named).encode("utf-8"))
        (vault / "Pat.md").write_bytes(chat("Pat", LID, {"2026-03-01": shorter["2026-03-01"]}, aliases=[PN],
                                            ts=1796000000, extra=other).encode("utf-8"))
        for _ in range(2):
            export(vault, scratch, {"Pat.md": chat("Pat", LID, shorter, aliases=[PN], ts=1797500000, extra=other)})

            assert names(vault) == ["Pat Example.md"] and moved(vault) == ["Pat.md"]
            values = yaml.safe_load((vault / "Pat Example.md").read_text(encoding="utf-8").split("---\n")[1])
            assert values["contact"] == "Pat Example" and values["message_count"] == 3
            assert values.get("crew") == (["Lee", "Sam", "Pat"] if n == 3 else None)


def test_a_copy_at_the_chats_own_name_keeps_the_chat(tmp_path):
    # The bridge writes a chat under a longer name ("Pat Example (+15555550123)") when it takes the
    # file at the chat's own name for another chat's: one an older exporter keyed by the chat's
    # phone number, which the bridge now files under another id, or one where a member's text runs
    # on to a line that starts "jid:" (the bridge reads each line on its own). The chat stays at
    # its own name with every message and nothing moved aside, also when the bridge does so again,
    # and the file's note above its first day and the member's text stay with it.
    yaml = pytest.importorskip("yaml")
    numbered = "Pat Example (+%s).md" % PHONE
    every = ["a line from december", "a line from june 2025", "a line from march"]
    note = "A remark kept above the first day.\n\n"
    member = ['bio: "line one of a block', 'jid: item from a hand edit"']
    for n, (old, kept) in enumerate([
            (chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000), ""),
            (chat("Pat Example", PN, dict(OLD_DAY, **MARCH_DAY), ts=1795000000), note),
            (chat("Pat Example", LID, dict(OLD_DAY, **MARCH_DAY), aliases=[PN], ts=1795000000, extra=member),
             "")]):
        vault, scratch = folders(tmp_path / str(n))
        old = old.replace("# WhatsApp: Pat Example\n\n", "# WhatsApp: Pat Example\n\n" + kept, 1)
        (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
        new = chat("Pat Example", LID, dict(MARCH_DAY, **DECEMBER_DAY), aliases=[PN], ts=1797500000)
        before = None
        for name in (numbered, numbered, "Pat Example.md"):
            export(vault, scratch, {name: new})

            assert names(vault) == ["Pat Example.md"] and moved(vault) == []
            text = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == every and kept in text
            values = yaml.safe_load(text.split("---\n")[1])
            assert values["jid"] == LID and values["alias_jids"] == [PN]
            assert values.get("bio") == ("line one of a block jid: item from a hand edit" if n == 2 else None)
            assert before in (None, text)
            before = text


def test_a_name_a_file_name_cannot_hold_keeps_the_chat_at_its_own_name(tmp_path):
    # The bridge drops what a file name cannot hold (a trailing dot) and turns ":" into "-", so a
    # chat whose name ends in a dot sits in "Pat Example.md". When the bridge writes it under that
    # name with the number added, it stays there with every message, and a shorter name of the
    # same chat goes aside.
    for n, (contact, stem) in enumerate([("Pat Example.", "Pat Example"), ("Pat: Example", "Pat- Example")]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / (stem + ".md")).write_bytes(chat(contact, PN, dict(OLD_DAY), ts=1795000000).encode("utf-8"))
        (vault / "Pat.md").write_bytes(chat("Pat", PN, MARCH_DAY, ts=1796000000).encode("utf-8"))
        new = chat(contact, LID, dict(MARCH_DAY, **DECEMBER_DAY), aliases=[PN], ts=1797500000)
        before = None
        for _ in range(2):
            export(vault, scratch, {"%s (+%s).md" % (stem, PHONE): new})

            assert names(vault) == [stem + ".md"] and moved(vault) == ["Pat.md"]
            text = (vault / (stem + ".md")).read_text(encoding="utf-8")
            assert sorted(t for *_, t in messages(vault / (stem + ".md"))) == [
                "a line from december", "a line from june 2025", "a line from march"]
            assert before in (None, text)
            before = text


def test_two_chats_of_one_name_each_keep_their_own_file(tmp_path):
    # Two people share a name, so the bridge writes each under the name with its number. An older
    # exporter's file of the first at the plain name keeps the first chat, with every message of
    # its own; the second keeps its numbered file and its lines. A second run changes nothing.
    # The other chat's file is in the vault from an earlier run, or among this run's exports.
    other_jid, other_phone = "15555550199@s.whatsapp.net", "15555550199"
    other = chat("Pat Example", other_jid, {"2026-11-01": [(600, "Pat Example", "the other person")]},
                 phone=other_phone, ts=1797000000)
    mine, theirs = "Pat Example (+%s).md" % PHONE, "Pat Example (+%s).md" % other_phone
    for n, other_in_vault in enumerate([True, False]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(chat("Pat Example", PN, dict(OLD_DAY), ts=1795000000).encode("utf-8"))
        if other_in_vault:
            (vault / theirs).write_bytes(other.encode("utf-8"))
        new = chat("Pat Example", LID, dict(MARCH_DAY, **DECEMBER_DAY), aliases=[PN], ts=1797500000)
        before = None
        for run in range(2):
            export(vault, scratch, {mine: new} if other_in_vault or run else {mine: new, theirs: other})

            assert names(vault) == [theirs, "Pat Example.md"] and moved(vault) == []
            text = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == [
                "a line from december", "a line from june 2025", "a line from march"]
            assert [t for *_, t in messages(vault / theirs)] == ["the other person"]
            assert before in (None, text)
            before = text


def test_a_group_keeps_the_name_its_exporter_gives_it(tmp_path):
    # The bridge names a group "<subject> (group)". An older exporter's file of the same group at
    # the bare subject joins it there: the result never takes the bare name.
    group = "120363000000000001@g.us"
    vault, scratch = folders(tmp_path)
    (vault / "Group Example.md").write_bytes(chat("Group Example", group, dict(OLD_DAY), phone=None,
                                                  chat_type="group", ts=1795000000).encode("utf-8"))
    new = chat("Group Example", group, dict(MARCH_DAY, **DECEMBER_DAY), phone=None, chat_type="group",
               ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {"Group Example (group).md": new})

        assert names(vault) == ["Group Example (group).md"] and moved(vault) == ["Group Example.md"]
        assert sorted(t for *_, t in messages(vault / "Group Example (group).md")) == [
            "a line from december", "a line from june 2025", "a line from march"]


def test_a_copy_at_the_chats_own_name_keeps_the_exports_name_for_it(tmp_path):
    # The copy at the chat's own name decides where the chat lives, not what it is called: its
    # contact may be an older or another name. The export's name stays, and the other person's
    # lines carry it, unless the copy's contact is a fuller form of it.
    for n, (contact, sender, want) in enumerate([("Pat", "Pat", "Pat Example"),
                                                 ("Lee Sample", "Pat Example", "Pat Example"),
                                                 ("Pat Example Long", "Pat Example", "Pat Example Long")]):
        vault, scratch = folders(tmp_path / str(n))
        old = {"2025-06-01": [(600, sender, "a line from june 2025")]}
        (vault / "Pat Example.md").write_bytes(chat(contact, LID, old, phone=None, ts=1795000000).encode("utf-8"))
        new = chat("Pat Example", PN, dict(MARCH_DAY, **DECEMBER_DAY), aliases=[LID], ts=1797500000)
        before = None
        for _ in range(2):
            export(vault, scratch, {"Pat Example (+%s).md" % PHONE: new})

            assert names(vault) == ["Pat Example.md"] and moved(vault) == []
            text = (vault / "Pat Example.md").read_text(encoding="utf-8")
            assert 'contact: "%s"' % want in text.split("\n")
            assert sorted((who, t) for *_, who, t in messages(vault / "Pat Example.md")) == [
                (want, "a line from december"), (want, "a line from june 2025"), (want, "a line from march")]
            assert before in (None, text)
            before = text


def test_a_copy_at_the_chats_own_name_in_another_folder_never_takes_the_chat_there(tmp_path):
    # A member keeps an older copy of the chat, under the chat's own name, in a folder of their
    # own. The chat stays in the folder the exporter writes to, under the export's name or a copy's
    # there; the other folder's copy joins it. When the plain name there is another person's file, the chat keeps
    # the number the exporter gave it.
    other = chat("Pat Example", "15555550199@s.whatsapp.net", {"2026-11-01": [(600, "Pat Example", "the other person")]},
                 phone="15555550199", ts=1797000000)
    numbered = "Pat Example (+%s).md" % PHONE
    for n, top in enumerate(["copy", "other person"]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Archive").mkdir()
        (vault / "Archive" / "Pat Example.md").write_bytes(chat("Pat Example", PN, dict(OLD_DAY), ts=1795000000).encode("utf-8"))
        if top == "copy":
            (vault / "Pat Example.md").write_bytes(chat("Pat Example", LID, MARCH_DAY, phone=None, ts=1796000000).encode("utf-8"))
        else:
            (vault / "Pat Example.md").write_bytes(other.encode("utf-8"))
        new = chat("Pat Example", PN, dict(MARCH_DAY, **DECEMBER_DAY), aliases=[LID], ts=1797500000)
        home = vault / ("Pat Example.md" if top == "copy" else numbered)
        before = None
        for _ in range(2):
            export(vault, scratch, {numbered: new})

            assert not (vault / "Archive" / "Pat Example.md").exists() and moved(vault) == ["Pat Example.md"]
            assert sorted(t for *_, t in messages(home)) == [
                "a line from december", "a line from june 2025", "a line from march"]
            if top == "other person":
                assert names(vault) == ["Pat Example (+%s).md" % PHONE, "Pat Example.md"]
                assert (vault / "Pat Example.md").read_text(encoding="utf-8") == other
            else:
                assert names(vault) == ["Pat Example.md"]
            text = home.read_text(encoding="utf-8")
            assert before in (None, text)
            before = text


def test_a_name_with_the_chats_id_added_keeps_the_chats_name(tmp_path):
    # When even the phone number cannot tell two chats of one name apart, the bridge adds the
    # chat's id ("Pat Example (99990000111122@lid)"). That is still the name Pat Example: an older
    # copy under a shorter name joins the chat and never names it.
    vault, scratch = folders(tmp_path)
    (vault / "Pat.md").write_bytes(chat("Pat", LID, {"2026-03-01": [(600, "Pat", "a line from march")]},
                                        ts=1796000000).encode("utf-8"))
    name = "Pat Example (%s).md" % LID
    new = chat("Pat Example", LID, dict(DECEMBER_DAY), ts=1797500000)
    before = None
    for _ in range(2):
        export(vault, scratch, {name: new})

        assert names(vault) == [name] and moved(vault) == ["Pat.md"]
        text = (vault / name).read_text(encoding="utf-8")
        assert 'contact: "Pat Example"' in text.split("\n")
        assert sorted((who, t) for *_, who, t in messages(vault / name)) == [
            ("Pat Example", "a line from december"), ("Pat Example", "a line from march")]
        assert before in (None, text)
        before = text


def test_two_chats_of_one_person_the_bridge_keeps_apart_keep_their_files(tmp_path):
    # The bridge exports a person's LID chat and phone-number chat apart when nothing links them,
    # each under its own name and keyed by its own id; both name the same phone. Whichever of them
    # gets a message, the other's file stays where it is with its own messages: nothing is moved
    # aside on any run, and a run with nothing new changes nothing.
    vault, scratch = folders(tmp_path)
    lid_days = {"2026-12-01": [(600, "Pat Example", "a lid line")]}
    pn_days = {"2026-11-01": [(600, "Pat E.", "a phone line")]}
    lid = lambda days, ts: chat("Pat Example", LID, days, ts=ts)
    pn = lambda days, ts: chat("Pat E.", PN, days, ts=ts)
    export(vault, scratch, {"Pat Example.md": lid(lid_days, 1796000000), "Pat E.md": pn(pn_days, 1795000000)})
    lid_days["2026-12-02"] = [(600, "Pat Example", "a newer lid line")]
    export(vault, scratch, {"Pat Example.md": lid(lid_days, 1796100000)})
    pn_days["2026-12-03"] = [(600, "Pat E.", "a newer phone line")]
    export(vault, scratch, {"Pat E.md": pn(pn_days, 1796200000)})
    texts = {n: (vault / n).read_text(encoding="utf-8") for n in ("Pat E.md", "Pat Example.md")}

    export(vault, scratch, {"Pat Example.md": lid(lid_days, 1796100000), "Pat E.md": pn(pn_days, 1796200000)})

    assert names(vault) == ["Pat E.md", "Pat Example.md"] and moved(vault) == []
    assert [t for *_, t in messages(vault / "Pat E.md")] == ["a phone line", "a newer phone line"]
    assert [t for *_, t in messages(vault / "Pat Example.md")] == ["a lid line", "a newer lid line"]
    assert {n: (vault / n).read_text(encoding="utf-8") for n in texts} == texts


def test_two_chats_of_one_person_numbered_apart_keep_their_own_files(tmp_path):
    # Both chats of one person carry the same name and phone, so the bridge adds each one's id to
    # the name. An older copy of the LID chat at the plain name is that chat's: the chat stays
    # there with every message of its own, and the phone-number chat keeps its file and its lines.
    vault, scratch = folders(tmp_path)
    pn_name, lid_name = "Pat Example (%s).md" % PN, "Pat Example (%s).md" % LID
    pn_text = chat("Pat Example", PN, {"2026-11-01": [(600, "Pat Example", "a phone line")]}, ts=1795000000)
    (vault / pn_name).write_bytes(pn_text.encode("utf-8"))
    (vault / "Pat Example.md").write_bytes(chat("Pat Example", LID, dict(OLD_DAY), ts=1794000000).encode("utf-8"))
    new = chat("Pat Example", LID, dict(DECEMBER_DAY), ts=1797500000)
    before = None
    for _ in range(2):
        export(vault, scratch, {lid_name: new})

        assert names(vault) == [pn_name, "Pat Example.md"] and moved(vault) == []
        assert sorted(t for *_, t in messages(vault / "Pat Example.md")) == [
            "a line from december", "a line from june 2025"]
        assert (vault / pn_name).read_text(encoding="utf-8") == pn_text
        text = (vault / "Pat Example.md").read_text(encoding="utf-8")
        assert before in (None, text)
        before = text


def test_a_file_at_the_name_keyed_by_another_id_stays_apart_whatever_it_holds(tmp_path):
    # After a re-pair the bridge's database may know a person by their phone number only, while
    # the file at their name is keyed by their LID (with the number, or the number's JID among its
    # aliases); or an older exporter keyed that file by the number while the database knows the
    # LID. The bridge then writes the chat under the name with the number added and leaves that
    # file as it was. It may be an older copy of the chat, but the person's other chat or a
    # number's earlier owner leaves a file there the same way, and another chat can hold a
    # different message with the same text, minute and side as one of the chat's: what the file
    # holds cannot tell them apart. It stays apart, whole, even holding the chat's own messages.
    numbered = "Pat Example (+%s).md" % PHONE
    old = dict(OLD_DAY, **MARCH_DAY)
    new = dict(MARCH_DAY, **DECEMBER_DAY)
    for n, (before, after) in enumerate([
            (chat("Pat Example", LID, old, ts=1795000000), chat("Pat Example", PN, new, ts=1797500000)),
            (chat("Pat Example", LID, old, aliases=[PN], ts=1795000000), chat("Pat Example", PN, new, ts=1797500000)),
            (chat("Pat Example", PN, old, ts=1795000000), chat("Pat Example", LID, new, ts=1797500000)),
            (chat("…", LID, old, ts=1795000000), chat("Pat Example", PN, new, ts=1797500000))]):
        vault, scratch = folders(tmp_path / str(n))
        (vault / "Pat Example.md").write_bytes(before.encode("utf-8"))
        for _ in range(2):
            export(vault, scratch, {numbered: after})

            assert names(vault) == [numbered, "Pat Example.md"] and moved(vault) == []
            assert (vault / "Pat Example.md").read_text(encoding="utf-8") == before
            assert [t for *_, t in messages(vault / numbered)] == ["a line from march", "a line from december"]


def test_a_file_at_the_name_that_shares_no_message_with_the_chat_stays_apart(tmp_path):
    # The bridge writes the chat under its name with the number added and leaves the file at the
    # name as it was; that file shares the phone number with the chat but holds none of its
    # messages. It may be another chat: the person's LID chat that the database does not hold yet
    # (or holds under the export's minimum), which takes its file back once it is exported, or the
    # chat a number's earlier owner had, when the new owner's chat takes the name saved for that
    # number. Both stay apart, and no line ends up in two files.
    numbered = "Pat Example (+%s).md" % PHONE
    vault, scratch = folders(tmp_path / "later")
    old = chat("Pat Example", LID, dict(OLD_DAY, **MARCH_DAY), ts=1795000000)
    (vault / "Pat Example.md").write_bytes(old.encode("utf-8"))
    phone_chat = chat("Pat Example", PN, {"2026-12-14": [(600, "Pat Example", "a phone line")]}, ts=1797400000)
    export(vault, scratch, {numbered: phone_chat})

    assert names(vault) == [numbered, "Pat Example.md"] and moved(vault) == []
    assert (vault / "Pat Example.md").read_text(encoding="utf-8") == old
    assert [t for *_, t in messages(vault / numbered)] == ["a phone line"]
    # The LID chat comes into the database, not linked to the phone chat, holding the March line
    # again; the bridge numbers it beside the phone chat.
    lid_chat = chat("Pat Example", LID, dict(MARCH_DAY, **DECEMBER_DAY), ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {"Pat Example (%s).md" % LID: lid_chat})

        assert names(vault) == [numbered, "Pat Example.md"] and moved(vault) == []
        assert [t for *_, t in messages(vault / "Pat Example.md")] == [
            "a line from june 2025", "a line from march", "a line from december"]
        assert [t for *_, t in messages(vault / numbered)] == ["a phone line"]

    vault, scratch = folders(tmp_path / "recycled")
    earlier = chat("Pat Example", "99990000555566@lid", {
        "2026-03-01": [(600, "Pat Example", "a line from the number's earlier owner")]}, ts=1795000000)
    (vault / "Pat Example.md").write_bytes(earlier.encode("utf-8"))
    new_owner = chat("Pat Example", PN, {
        "2026-12-15": [(1000, "You", "a first line to the number's new owner")]}, ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {numbered: new_owner})

        assert names(vault) == [numbered, "Pat Example.md"] and moved(vault) == []
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == earlier
        assert [(who, t) for *_, who, t in messages(vault / numbered)] == [
            ("You", "a first line to the number's new owner")]


def test_an_older_copy_of_another_chat_at_the_name_is_never_taken_in(tmp_path):
    # A person's LID chat and phone-number chat, not linked, carry the same name and phone, so the
    # bridge adds each one's id to the name. The LID chat's file has its numbered name already and
    # an older copy of it sits at the plain name: the bridge leaves both where they are. When the
    # phone-number chat gets a message, neither file of the LID chat is taken into it.
    vault, scratch = folders(tmp_path)
    lid_name, pn_name = "Pat Example (%s).md" % LID, "Pat Example (%s).md" % PN
    stale = chat("Pat Example", LID, dict(OLD_DAY), ts=1794000000)
    live = chat("Pat Example", LID, dict(OLD_DAY, **MARCH_DAY), ts=1796000000)
    (vault / "Pat Example.md").write_bytes(stale.encode("utf-8"))
    (vault / lid_name).write_bytes(live.encode("utf-8"))
    new = chat("Pat Example", PN, {"2026-12-15": [(600, "Pat Example", "a phone line")]}, ts=1797500000)
    for _ in range(2):
        export(vault, scratch, {pn_name: new})

        assert names(vault) == sorted([lid_name, pn_name, "Pat Example.md"]) and moved(vault) == []
        assert [t for *_, t in messages(vault / pn_name)] == ["a phone line"]
        assert (vault / "Pat Example.md").read_text(encoding="utf-8") == stale
        assert (vault / lid_name).read_text(encoding="utf-8") == live
