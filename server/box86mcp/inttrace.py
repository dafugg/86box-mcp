"""86Box's interrupt trace (`inttrace`): decode its records and name the calls.

Each record is little-endian, ITR_HEAD bytes and then the bytes captured behind a pointer (the
record's size, `recsize`, is the same for all of a trace's records). The layout is in 86Box's
doc/specifications/automation.md, "Interrupt trace".
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

HEAD = 124
_FMT = struct.Struct("<IBBBBQQIIII8I6HI7I2H4B")
assert _FMT.size == HEAD

MODES = ("real", "V86", "protected")
STATES = ("waiting", "returned", "gave up")
REGS = ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp")
SEGS = ("cs", "ds", "es", "fs", "gs", "ss")


@dataclass
class Call:
    seq: int
    vector: int
    mode: str
    depth: int
    state: str
    cycles: int            # CPU cycles since the trace started, at the call
    ret_cycles: int
    ms: int
    ret_ms: int
    eflags: int
    ret_eflags: int
    regs: dict[str, int]   # eax.. esp, cs.. ss, as given
    ret_eip: int
    out: dict[str, int]    # eax.. ebp, ds, es, as returned (with state "returned")
    captured: dict[str, bytes]   # pointer ("ds:dx") -> the bytes there at the call

    @property
    def ah(self) -> int:
        return (self.regs["eax"] >> 8) & 0xFF

    @property
    def al(self) -> int:
        return self.regs["eax"] & 0xFF

    @property
    def returned(self) -> bool:
        return self.state == "returned"

    @property
    def carry(self) -> bool | None:
        return bool(self.ret_eflags & 1) if self.returned else None

    def name(self) -> str:
        return function_name(self.vector, self.ah, self.al)

    def describe(self) -> str:
        r = self.regs
        w = lambda v: f"{v & 0xFFFF:04x}"
        regs = " ".join(f"{n[1:]}={w(r[n])}" for n in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp"))
        line = (f"#{self.seq} t={self.ms}ms INT {self.vector:02X}h AH={self.ah:02X}h {self.name()}"
                f"{' (' + self.mode + ')' if self.mode != 'real' else ''}{'  depth ' + str(self.depth) if self.depth else ''}"
                f"\n    in:  {regs} ds={r['ds']:04x} es={r['es']:04x} from {r['cs']:04x}:{self.ret_eip:04x}")
        ptr = pointer_arg(self.vector, self.ah)
        shown = {ptr: self.captured[ptr]} if ptr in self.captured else {} if ptr else self.captured
        for p, b in shown.items():
            if b:
                line += f"\n    at {p}: {_printable(b)!r}"
        if self.returned:
            o = self.out
            outs = " ".join(f"{n[1:]}={w(o[n])}" for n in ("eax", "ebx", "ecx", "edx", "esi", "edi", "ebp"))
            line += (f"\n    out: {outs} es={o['es']:04x}{'  CF' if self.carry else ''}"
                     f"  ({self.ret_ms - self.ms} ms, {self.ret_cycles - self.cycles} cycles)")
        else:
            line += f"\n    ({self.state})"
        return line


def _printable(b: bytes) -> str:
    """The captured bytes up to a NUL or a '$' (DOS strings end in either), as text."""
    for end in (b"\0", b"$"):
        if end in b:
            b = b[:b.index(end)]
    return b.decode("cp437", errors="replace")


def decode(data: bytes, recsize: int, captures: list[dict] | None = None) -> list[Call]:
    """captures: the trace's capture list, as `inttrace read` gives it ([{"ptr": "ds:dx", "len": 64}])."""
    captures = captures or []
    if recsize != HEAD + sum(c["len"] for c in captures) or len(data) % recsize:
        raise ValueError(f"{len(data)} bytes don't split into {recsize}-byte records with captures {captures}")
    calls = []
    for off in range(0, len(data), recsize):
        f = _FMT.unpack_from(data, off)
        seq, vector, mode, depth, state, cyc, rcyc, ms, rms, efl, refl = f[:11]
        ins, sins, ret_eip, outs, souts, counts = f[11:19], f[19:25], f[25], f[26:33], f[33:35], f[35:39]
        got, pos = {}, off + HEAD
        for c, n in zip(captures, counts):
            got[c["ptr"]] = bytes(data[pos:pos + n])
            pos += c["len"]
        calls.append(Call(
            seq=seq, vector=vector, mode=MODES[mode] if mode < 3 else str(mode), depth=depth,
            state=STATES[state] if state < 3 else str(state), cycles=cyc, ret_cycles=rcyc, ms=ms, ret_ms=rms,
            eflags=efl, ret_eflags=refl, regs={**dict(zip(REGS, ins)), **dict(zip(SEGS, sins))}, ret_eip=ret_eip,
            out={**dict(zip(REGS[:7], outs)), "ds": souts[0], "es": souts[1]},
            captured=got))
    return calls


# The commonest functions, by vector and AH (Ralf Brown's Interrupt List).
NAMES: dict[int, dict[int, str]] = {
    0x10: {0x00: "set video mode", 0x01: "set cursor shape", 0x02: "set cursor position",
           0x03: "get cursor position", 0x05: "select display page", 0x06: "scroll up", 0x07: "scroll down",
           0x08: "read char and attribute", 0x09: "write char and attribute", 0x0A: "write char",
           0x0B: "set palette", 0x0C: "write pixel", 0x0D: "read pixel", 0x0E: "teletype output",
           0x0F: "get video mode", 0x10: "palette registers", 0x11: "character generator",
           0x12: "alternate select", 0x13: "write string", 0x1A: "display combination", 0x1B: "state information",
           0x1C: "save/restore state", 0x4F: "VESA BIOS extension"},
    0x13: {0x00: "reset disk", 0x01: "get status", 0x02: "read sectors", 0x03: "write sectors",
           0x04: "verify sectors", 0x08: "get drive parameters", 0x15: "get disk type", 0x16: "disk change",
           0x41: "extensions present", 0x42: "extended read", 0x43: "extended write", 0x48: "extended parameters"},
    0x16: {0x00: "read key", 0x01: "check key", 0x02: "shift flags", 0x10: "read extended key",
           0x11: "check extended key", 0x12: "extended shift flags"},
    0x21: {0x01: "read char with echo", 0x02: "write char", 0x06: "direct console I/O", 0x07: "read char raw",
           0x08: "read char", 0x09: "write string", 0x0A: "buffered input", 0x0B: "input status",
           0x0D: "disk reset", 0x0E: "select drive", 0x0F: "open FCB", 0x10: "close FCB",
           0x11: "find first FCB", 0x12: "find next FCB", 0x13: "delete FCB", 0x19: "get drive", 0x1A: "set DTA", 0x25: "set vector", 0x29: "parse file name", 0x2A: "get date",
           0x2C: "get time", 0x2F: "get DTA", 0x30: "get DOS version", 0x31: "stay resident", 0x33: "Ctrl-Break",
           0x35: "get vector", 0x36: "free disk space", 0x37: "switch char", 0x38: "country", 0x39: "mkdir",
           0x3A: "rmdir", 0x3B: "chdir", 0x3C: "create", 0x3D: "open", 0x3E: "close", 0x3F: "read",
           0x40: "write", 0x41: "delete", 0x42: "seek", 0x43: "attributes", 0x44: "IOCTL", 0x45: "dup",
           0x46: "dup2", 0x47: "get cwd", 0x48: "allocate", 0x49: "free", 0x4A: "resize", 0x4B: "exec",
           0x4C: "exit", 0x4D: "return code", 0x4E: "find first", 0x4F: "find next", 0x50: "set PSP",
           0x51: "get PSP", 0x52: "list of lists", 0x56: "rename", 0x57: "file date and time", 0x58: "memory strategy",
           0x59: "extended error", 0x5A: "create temp", 0x5B: "create new", 0x5D: "server", 0x62: "get PSP",
           0x63: "lead byte table", 0x65: "country info", 0x66: "code page", 0x67: "handle count",
           0x68: "commit", 0x69: "disk serial number", 0x6C: "extended open"},
    0x2F: {0x11: "network redirector", 0x12: "DOS internal", 0x15: "CD-ROM (MSCDEX)", 0x16: "Windows",
           0x43: "XMS", 0x4A: "HMA"},
    0x33: {0x00: "reset mouse", 0x01: "show cursor", 0x02: "hide cursor", 0x03: "position and buttons",
           0x04: "set position", 0x07: "horizontal range", 0x08: "vertical range", 0x0B: "motion counters",
           0x0C: "event handler", 0x0F: "mickey ratio", 0x24: "driver info"},
}
# INT 33h takes its function in AX, not AH: name it by AL when AH is 0.
_BY_AL = {0x33}


# Functions that take a string or a buffer at a pointer, and which pointer: so a trace that captures
# several shows the one that matters for each call.
POINTERS: dict[int, dict[int, str]] = {
    0x21: {**{ah: "ds:dx" for ah in (0x09, 0x0A, 0x39, 0x3A, 0x3B, 0x3C, 0x3D, 0x41, 0x43, 0x4B, 0x4E, 0x56,
                                       0x5A, 0x5B)}, 0x6C: "ds:si", 0x47: "ds:si"},
    0x10: {0x13: "es:bp"},
}


def pointer_arg(vector: int, ah: int) -> str | None:
    """The pointer a function takes its string or buffer at, if it's one known to: "ds:dx" etc."""
    return POINTERS.get(vector, {}).get(ah)


def function_name(vector: int, ah: int, al: int = 0) -> str:
    table = NAMES.get(vector, {})
    if vector in _BY_AL and ah == 0:
        return table.get(al, f"function {al:02X}h")
    return table.get(ah, "")
