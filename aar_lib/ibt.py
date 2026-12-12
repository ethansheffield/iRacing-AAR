"""Reader for iRacing .ibt telemetry files. Pure numpy, no pyirsdk needed, works on any OS.

Layout (irsdk_defines.h):
  header        112 bytes  ver, status, tickRate, sessionInfoUpdate, sessionInfoLen, sessionInfoOffset,
                           numVars, varHeaderOffset, numBuf, bufLen, pad[2], varBuf[4]{tickCount, bufOffset, pad[2]}
  disk header    32 bytes  sessionStartDate (time_t), sessionStartTime, sessionEndTime (double),
                           sessionLapCount, sessionRecordCount (int)
  var headers   144 bytes each: type, offset, count, countAsTime(+3 pad), name[32], desc[64], unit[32]
  session info  YAML text
  samples       sessionRecordCount rows of bufLen bytes starting at varBuf[0].bufOffset

Memory: the sample block is memory-mapped, never read into RAM as a whole. Only the header, variable
table and session info are read up front. Callers that are done with a file should call close(), which
releases the map (on Windows an open map keeps the file locked).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

_TYPES = {0: "u1", 1: "?", 2: "<i4", 3: "<u4", 4: "<f4", 5: "<f8"}
_CHUNK_ROWS = 32768          # rows per pass in channels(); keeps temporary memory small


@dataclass
class IBT:
    path: str
    tick_rate: int
    record_count: int
    start: datetime | None
    session_info_text: str
    vars: dict = field(default_factory=dict)     # name -> (type, offset, count, unit, desc)
    _rows: object = None                         # np.memmap (record_count, buf_len) of uint8
    _si: dict | None = None

    def _col(self, rows, name: str) -> np.ndarray:
        t, off, count, _, _ = self.vars[name]
        dt = np.dtype(_TYPES[t])
        raw = np.array(rows[:, off:off + dt.itemsize * count], order="C", copy=True).view(dt)
        return raw[:, 0] if count == 1 else raw

    def channel(self, name: str, a: int | None = None, b: int | None = None) -> np.ndarray | None:
        """One channel. Pass a and b to read only rows a..b (a single lap); rows are sliced before the
        column is extracted, so only that part of the file is touched."""
        if name not in self.vars or self._rows is None:
            return None
        return self._col(self._rows[a:b], name)

    def channels(self, names: list[str]) -> dict[str, np.ndarray]:
        """Several whole-file channels in one pass over the file, in chunks. Missing names are left out.
        Raises ValueError after close(), since the data is no longer mapped."""
        if self._rows is None:
            raise ValueError(f"IBT file is closed: cannot read channels from {self.path}")
        spec = {}
        for n in names:
            if n in self.vars:
                t, off, count, _, _ = self.vars[n]
                spec[n] = (off, np.dtype(_TYPES[t]), count)
        out = {n: np.empty((self.record_count,) + ((c,) if c > 1 else ()), dtype=dt)
               for n, (_o, dt, c) in spec.items()}
        if self._rows is None:
            return out
        for i in range(0, self.record_count, _CHUNK_ROWS):
            rows = self._rows[i:i + _CHUNK_ROWS]
            for n in spec:
                out[n][i:i + len(rows)] = self._col(rows, n)
        return out

    @property
    def names(self) -> list[str]:
        return list(self.vars)

    def close(self) -> None:
        """Drop the memory map (CPython unmaps it as soon as nothing else holds a slice of it)."""
        self._rows = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def session_info(self) -> dict:
        if self._si is not None:
            return self._si
        import yaml
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)    # libyaml is several times faster when present
        txt = self.session_info_text
        try:
            self._si = yaml.load(txt, Loader=loader) or {}
        except yaml.YAMLError:
            # iRacing writes some names with characters YAML refuses (control characters from Windows-1252
            # text). Drop only those characters, so accented track and car names survive.
            self._si = yaml.load(_quote_odd_values(_yaml_printable(txt)), Loader=loader) or {}
        return self._si


_ODD_START = set(",[]{}#&*!|>'\"%@`?")


def _quote_odd_values(text: str) -> str:
    """Quote 'key: value' lines whose value YAML cannot read bare, e.g. 'CarDesignStr: ,FFF000,000000'
    (a leading comma) or a value containing ': '. iRacing writes these unquoted."""
    import re
    line_re = re.compile(r"^(\s*(?:- )?)([A-Za-z0-9_]+): (.+)$")
    out = []
    for line in text.splitlines():
        m = line_re.match(line)
        if m:
            v = m.group(3).rstrip()
            quoted = len(v) > 1 and v[0] == v[-1] and v[0] in "'\""
            if not quoted and (v[0] in _ODD_START or ": " in v or " #" in v):
                line = f"{m.group(1)}{m.group(2)}: '" + v.replace("'", "''") + "'"
        out.append(line)
    return "\n".join(out)


_NON_PRINTABLE = None


def _yaml_printable(text: str) -> str:
    """Remove the characters YAML does not allow (it allows tab, newline, CR, printable ASCII, NEL and most of
    Unicode from U+00A0 up)."""
    global _NON_PRINTABLE
    if _NON_PRINTABLE is None:
        import re
        _NON_PRINTABLE = re.compile(r"[^\x09\x0A\x0D\x20-\x7E\x85\xA0-\uD7FF\uE000-\uFFFD]")
    return _NON_PRINTABLE.sub("", text)


def decode_session_info(raw: bytes) -> str:
    """Session info text. UTF-8 when it is valid UTF-8, otherwise Windows-1252 (what iRacing writes for names
    like 'Autódromo José Carlos Pace'). Never falls back to ASCII, which turned accents into '?'."""
    raw = raw.split(b"\0", 1)[0]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def read(path: str | Path) -> IBT:
    p = Path(path)
    size = p.stat().st_size
    with open(p, "rb") as f:
        head = f.read(144)
        (ver, status, tick_rate, _siu, si_len, si_off, num_vars, vh_off, num_buf, buf_len) = struct.unpack_from("<10i", head, 0)
        buf_offset = struct.unpack_from("<i", head, 48 + 4)[0]       # varBuf[0].bufOffset
        start_ts, _st, _et, _laps, rec_count = struct.unpack_from("<qddii", head, 112)
        f.seek(vh_off)
        vh = f.read(num_vars * 144)
        f.seek(si_off)
        si_raw = f.read(si_len)
    vars_ = {}
    for i in range(num_vars):
        o = i * 144
        t, off, count = struct.unpack_from("<3i", vh, o)
        name = vh[o + 16:o + 48].split(b"\0", 1)[0].decode("latin-1")
        desc = vh[o + 48:o + 112].split(b"\0", 1)[0].decode("latin-1")
        unit = vh[o + 112:o + 144].split(b"\0", 1)[0].decode("latin-1")
        vars_[name] = (t, off, count, unit, desc)
    # some files are cut short (sim crash); trust the bytes that exist
    avail = (size - buf_offset) // buf_len if buf_len else 0
    rec_count = min(rec_count, avail) if rec_count > 0 else avail
    if rec_count > 0 and buf_len:
        rows = np.memmap(p, dtype=np.uint8, mode="r", offset=buf_offset, shape=(rec_count, buf_len))
    else:
        rec_count = 0
        rows = np.zeros((0, max(buf_len, 1)), dtype=np.uint8)
    si = decode_session_info(si_raw)
    ibt = IBT(str(path), tick_rate, rec_count,
              datetime.fromtimestamp(start_ts, tz=timezone.utc) if start_ts > 0 else None, si, vars_)
    ibt._rows = rows
    return ibt
