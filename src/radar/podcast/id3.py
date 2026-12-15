"""Minimal ID3v2.3 writer: title/artist/album/artwork plus chapter frames (CHAP + CTOC).

Car head units (Android Auto via AntennaPod, Bluetooth AVRCP displays) read title and cover art from
here, and chapter-aware players show each story as a named, skippable chapter. No dependencies."""

from __future__ import annotations

import struct
from pathlib import Path


def _syncsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def _frame(fid: str, data: bytes) -> bytes:
    return fid.encode("ascii") + struct.pack(">I", len(data)) + b"\x00\x00" + data


def _text(fid: str, value: str) -> bytes:
    return _frame(fid, b"\x01" + value.encode("utf-16"))  # UTF-16 with BOM


def _url(desc: str, url: str) -> bytes:
    return _frame("WXXX", b"\x00" + desc.encode("latin-1", "replace") + b"\x00" + url.encode("latin-1", "replace"))


def build_tag(*, title: str, artist: str, album: str, year: str, chapters: list[dict], total_ms: int,
              cover_png: bytes | None = None) -> bytes:
    frames = [_text("TIT2", title), _text("TPE1", artist), _text("TALB", album), _text("TYER", year),
              _text("TCON", "Podcast")]
    if cover_png:
        frames.append(_frame("APIC", b"\x00image/png\x00\x03\x00" + cover_png))
    chapters = chapters[:255]
    ids = [f"ch{i}".encode("ascii") for i in range(len(chapters))]
    if chapters:
        frames.append(_frame("CTOC", b"toc\x00" + b"\x03" + bytes([len(ids)]) + b"".join(i + b"\x00" for i in ids)))
    for i, ch in enumerate(chapters):
        start = int(ch["start_s"] * 1000)
        end = int(chapters[i + 1]["start_s"] * 1000) if i + 1 < len(chapters) else total_ms
        sub = _text("TIT2", (ch.get("title") or f"Chapter {i + 1}")[:200])
        if ch.get("url"):
            sub += _url("source", ch["url"])
        frames.append(_frame("CHAP", ids[i] + b"\x00" + struct.pack(">IIII", start, end, 0xFFFFFFFF, 0xFFFFFFFF) + sub))
    body = b"".join(frames)
    return b"ID3\x03\x00\x00" + _syncsafe(len(body)) + body


def strip_existing(mp3: bytes) -> bytes:
    if mp3[:3] == b"ID3" and len(mp3) > 10:
        size = (mp3[6] << 21) | (mp3[7] << 14) | (mp3[8] << 7) | mp3[9]
        footer = 10 if mp3[5] & 0x10 else 0
        return mp3[10 + size + footer:]
    return mp3


def tag_file(path: Path, **kw) -> None:  # noqa: ANN003
    audio = strip_existing(path.read_bytes())
    path.write_bytes(build_tag(**kw) + audio)
