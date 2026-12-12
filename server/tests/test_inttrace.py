"""The interrupt trace: decoding 86Box's records, and the tools against DOS through an MCP client."""

from __future__ import annotations

import os
import struct

import pytest

from box86mcp import inttrace as IT
from box86mcp.protocol import AutomationError
from conftest import make_dos_vm
from test_sound import run


def test_decode_a_record_with_captures():
    regs_in = [0x6C00, 0, 0, 0x0101, 0xA6A6, 0x9D6C, 0x91, 0xFFF0]          # eax ebx ecx edx esi edi ebp esp
    segs_in = [0x94C6, 0x94C6, 0x94C6, 0, 0, 0x94C6]                       # cs ds es fs gs ss
    regs_out = [5, 0, 1, 0x0101, 0xA6A6, 0x9D6C, 0x91]
    head = struct.pack("<IBBBBQQIIII8I6HI7I2H4B", 29, 0x21, 0, 0, 1, 1000, 9017, 5537, 5537, 0x202, 0x203,
                       *regs_in, *segs_in, 0x217D, *regs_out, 0x94C6, 0x94C6, 3, 15, 0, 0)
    caps = [{"ptr": "ds:dx", "len": 4}, {"ptr": "ds:si", "len": 16}]
    rec = head + b"abc\0" + b"C:\\AUTOEXEC.BAT\0"
    (c,) = IT.decode(rec, IT.HEAD + 20, caps)
    assert (c.seq, c.vector, c.ah, c.mode, c.state) == (29, 0x21, 0x6C, "real", "returned")
    assert c.name() == "extended open" and c.carry is True
    assert c.captured == {"ds:dx": b"abc", "ds:si": b"C:\\AUTOEXEC.BAT"}
    assert c.out["eax"] == 5 and c.regs["cs"] == 0x94C6 and c.ret_eip == 0x217D
    text = c.describe()
    assert "INT 21h AH=6Ch extended open" in text and "C:\\\\AUTOEXEC.BAT" in text and "CF" in text
    with pytest.raises(ValueError):
        IT.decode(rec, IT.HEAD, caps)                      # recsize doesn't match the captures


def test_names_by_ah_and_mouse_by_ax():
    assert IT.function_name(0x10, 0x00) == "set video mode"
    assert IT.function_name(0x21, 0x3D) == "open"
    assert IT.function_name(0x33, 0x00, 0x03) == "position and buttons"    # INT 33h numbers by AX
    assert IT.function_name(0x99, 0x01) == ""


def test_dos_file_calls_through_mcp(tmp_path):
    """TYPE opens AUTOEXEC.BAT with INT 21h AH=6Ch (name at DS:SI), and fails to open a missing file."""
    from box86mcp.vm import VM

    probe = VM(make_dos_vm(tmp_path / "probe"))
    probe.start(held=True)
    try:
        probe.auto.inttrace_off()
    except AutomationError:
        pytest.skip("86Box without the automation inttrace command")
    finally:
        probe.stop()

    vm_dir = make_dos_vm(tmp_path / "vm")
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path / "cache"))

    async def script(call):
        out = {}
        await call("vm_start", vm_dir=str(vm_dir))
        await call("wait_for_text", text="C:\\>", timeout_ms=60000)
        out["start"] = await call("interrupt_trace_start", vectors=["10", "21"], capture=["ds:dx", "ds:si"])
        await call("type_text", text="TYPE C:\\AUTOEXEC.BAT\n")
        await call("step", ms=1000)
        out["open"] = await call("interrupt_trace_read", vector="21", ah=0x6C, save=str(tmp_path / "t.jsonl"))
        await call("type_text", text="TYPE NOFILE.TXT\n")
        await call("step", ms=1000)
        out["failed"] = await call("interrupt_trace_read", failed_only=True)
        out["counts"] = await call("interrupt_trace_counts")
        out["stop"] = await call("interrupt_trace_stop")
        await call("vm_stop")
        return out

    out = run(env, script)
    assert "tracing INT 10h, 21h" in out["start"], out["start"]
    assert "AH=6Ch extended open" in out["open"] and "C:\\\\AUTOEXEC.BAT" in out["open"], out["open"]
    assert "NOFILE.TXT" in out["failed"] and "CF" in out["failed"], out["failed"]
    assert "INT 10h:" in out["counts"] and "INT 21h:" in out["counts"], out["counts"]
    assert (tmp_path / "t.jsonl").read_text().count("\n") > 10
