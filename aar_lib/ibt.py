"""Reader for iRacing .ibt telemetry files. Pure numpy, no pyirsdk needed, works on any OS.

Layout (irsdk_defines.h):
  header        112 bytes  ver, status, tickRate, sessionInfoUpdate, sessionInfoLen, sessionInfoOffset,
                           numVars, varHeaderOffset, numBuf, bufLen, pad[2], varBuf[4]{tickCount, bufOffset, pad[2]}
  disk header    32 bytes  sessionStartDate (time_t), sessionStartTime, sessionEndTime (double),
                           sessionLapCount, sessionRecordCount (int)
  var headers   144 bytes each: type, offset, count, countAsTime(+3 pad), name[32], desc[64], unit[32]
  session info  YAML text
  samples       sessionRecordCount rows of bufLen bytes starting at varBuf[0].bufOffset
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

_TYPES = {0: "u1", 1: "?", 2: "<i4", 3: "<u4", 4: "<f4", 5: "<f8"}


@dataclass
class IBT:
    path: str
    tick_rate: int
    record_count: int
    start: datetime | None
    session_info_text: str
    vars: dict = field(default_factory=dict)     # name -> (type, offset, count, unit, desc)
    _data: np.ndarray | None = None
    _mm: object = None

    def channel(self, name: str) -> np.ndarray | None:
        if name not in self.vars:
            return None
        t, off, count, _, _ = self.vars[name]
        col = self._rows[:, off:off + np.dtype(_TYPES[t]).itemsize * count]
        arr = np.ascontiguousarray(col).view(_TYPES[t])
        return arr[:, 0] if count == 1 else arr

    @property
    def names(self) -> list[str]:
        return list(self.vars)

    def session_info(self) -> dict:
        import yaml
        txt = self.session_info_text
        try:
            return yaml.safe_load(txt) or {}
        except yaml.YAMLError:
            # iRacing writes some names with characters YAML dislikes; quote-free fallback
            return yaml.safe_load(txt.encode("ascii", "replace").decode()) or {}


def read(path: str | Path) -> IBT:
    raw = Path(path).read_bytes()
    (ver, status, tick_rate, _siu, si_len, si_off, num_vars, vh_off, num_buf, buf_len) = struct.unpack_from("<10i", raw, 0)
    buf_offset = struct.unpack_from("<i", raw, 48 + 4)[0]       # varBuf[0].bufOffset
    start_ts, _st, _et, _laps, rec_count = struct.unpack_from("<qddii", raw, 112)
    vars_ = {}
    for i in range(num_vars):
        o = vh_off + i * 144
        t, off, count = struct.unpack_from("<3i", raw, o)
        name = raw[o + 16:o + 48].split(b"\0", 1)[0].decode("latin-1")
        desc = raw[o + 48:o + 112].split(b"\0", 1)[0].decode("latin-1")
        unit = raw[o + 112:o + 144].split(b"\0", 1)[0].decode("latin-1")
        vars_[name] = (t, off, count, unit, desc)
    # some files are cut short (sim crash); trust the bytes that exist
    avail = (len(raw) - buf_offset) // buf_len if buf_len else 0
    rec_count = min(rec_count, avail) if rec_count > 0 else avail
    rows = np.frombuffer(raw, dtype=np.uint8, count=rec_count * buf_len, offset=buf_offset).reshape(rec_count, buf_len)
    si = raw[si_off:si_off + si_len].split(b"\0", 1)[0].decode("latin-1")
    ibt = IBT(str(path), tick_rate, rec_count,
              datetime.fromtimestamp(start_ts, tz=timezone.utc) if start_ts > 0 else None, si, vars_)
    ibt._rows = rows
    return ibt
