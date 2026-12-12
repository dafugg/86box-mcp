"""Software interrupt traces through 86box-mcp's tools (interrupt_trace_*), as an agent would use them.

  1. The same program on five video BIOSes: how each answers the VESA calls and a mode set (INT 10h).
  2. DOS 6.22's TYPE and DIR: the files they open, find and fail on (INT 21h, names captured).
  3. Windows 95 booting: INT 21h and 2Fh in real, V86 and protected mode.
  4. Warcraft II starting: its file opens, video mode sets and mouse calls (INT 10h, 21h, 33h).

Usage: python demo.py OUT_DIR [--w95 VM_DIR] [--wc2 VM_DIR --wc2-cd CUE]
Needs an 86Box with the automation inttrace command, and BOX86_DOS_BASE_IMG (a bootable DOS 6.22
disk image) for parts 1 and 2. The VMs given for 3 and 4 are copied, not changed. Prints a
Markdown report.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

# A tiny COM program: VBE controller info, mode info for 101h, set VBE mode 101h (640x480x256),
# then BIOS mode 13h, then back to text mode 3.
VBE_COM = bytes([
    0xB8, 0x00, 0x4F, 0xBF, 0x00, 0x02, 0xCD, 0x10,              # mov ax,4F00h; mov di,200h; int 10h
    0xB8, 0x01, 0x4F, 0xB9, 0x01, 0x01, 0xBF, 0x00, 0x04, 0xCD, 0x10,  # 4F01h, cx=101h, di=400h
    0xB8, 0x02, 0x4F, 0xBB, 0x01, 0x01, 0xCD, 0x10,              # 4F02h, bx=101h
    0xB8, 0x13, 0x00, 0xCD, 0x10,                                # mode 13h
    0xB8, 0x03, 0x00, 0xCD, 0x10,                                # mode 3
    0xC3,
])

CARDS = [("vga", "IBM VGA"), ("et4000ax", "Tseng ET4000AX"), ("cl_gd5428_migrated_vlb", "Cirrus Logic GD5428"),
         ("s3_trio64_vlb", "S3 Trio64"), ("mach64gx_vlb", "ATI Mach64 GX")]


def mcp_session(script):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-m", "box86mcp.server"], env=dict(os.environ))

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()

                async def call(tool, **args):
                    res = await s.call_tool(tool, args)
                    text = "".join(c.text for c in res.content if c.type == "text")
                    if res.is_error:
                        raise RuntimeError(f"{tool}: {text}")
                    return text

                return await script(call)

    return asyncio.run(go())


def calls_of(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def set_card(vm_dir: Path, card: str) -> None:
    cfg = vm_dir / "86box.cfg"
    cfg.write_text("".join(f"gfxcard = {card}\n" if line.startswith("gfxcard =") else line
                           for line in cfg.read_text().splitlines(True)))


def part_bioses(out: Path) -> list[str]:
    lines = ["## 1. One program, five video BIOSes (INT 10h)", "",
             "A COM program asks for VBE controller information (4F00h), mode information for 101h "
             "(4F01h), sets VBE mode 101h (4F02h), then BIOS mode 13h, then text mode 3. "
             "AX=004Fh is VBE's success; anything else is the BIOS saying it can't.", "",
             "| Video BIOS | 4F00h | 4F01h | 4F02h | mode 13h | mode 3 | INT 10h calls in all |",
             "|---|---|---|---|---|---|---|"]
    (out / "VBE.COM").write_bytes(VBE_COM)
    for card, label in CARDS:
        vm_dir, trace = out / f"vm-{card}", out / f"bios-{card}.jsonl"
        shutil.rmtree(vm_dir, ignore_errors=True)            # the demo's own VM, made afresh
        trace.unlink(missing_ok=True)

        async def script(call):
            await call("dos_create_vm", vm_dir=str(vm_dir))
            set_card(vm_dir, card)
            await call("vm_start", vm_dir=str(vm_dir))
            await call("wait_for_text", text="C:\\>", timeout_ms=60000)
            await call("dos_put_floppy", paths=[str(out / "VBE.COM")])
            await call("interrupt_trace_start", vectors=["10"])
            await call("type_text", text="A:\\VBE\n")
            await call("step", ms=3000)
            await call("interrupt_trace_read", max_calls=0, save=str(trace))
            await call("vm_stop")

        mcp_session(script)
        calls = calls_of(trace)

        def find(ax):
            c = next((c for c in calls if c["regs"]["eax"] & 0xFFFF == ax), None)
            if c is None:
                return "not called"
            if c["state"] != "returned":
                return c["state"]
            return f"AX={c['out']['eax'] & 0xFFFF:04X}h, {c['ret_cycles'] - c['cycles']:,} cycles"

        lines.append(f"| {label} | {find(0x4F00)} | {find(0x4F01)} | {find(0x4F02)} | {find(0x0013)} | "
                     f"{find(0x0003)} | {len(calls)} |")
    return lines + [""]


def part_dos(out: Path) -> list[str]:
    vm_dir, trace = out / "vm-dos", out / "dos.jsonl"
    shutil.rmtree(vm_dir, ignore_errors=True)
    trace.unlink(missing_ok=True)
    shown = {}

    async def script(call):
        await call("dos_create_vm", vm_dir=str(vm_dir))
        await call("vm_start", vm_dir=str(vm_dir))
        await call("wait_for_text", text="C:\\>", timeout_ms=60000)
        await call("interrupt_trace_start", vectors=["21"], capture=["ds:dx", "ds:si"])
        for cmd in ("TYPE C:\\AUTOEXEC.BAT", "DIR C:\\DOS\\*.SYS /W", "TYPE NOFILE.TXT"):
            await call("type_text", text=cmd + "\n")
            await call("step", ms=1500)
        shown["open"] = await call("interrupt_trace_read", ah=0x6C, max_calls=3, save=str(trace))
        await call("type_text", text="DIR C:\\DOS\\*.SYS /W\n")
        await call("step", ms=1500)
        shown["find"] = await call("interrupt_trace_read", ah=0x4E, max_calls=1, save=str(trace))
        shown["counts"] = await call("interrupt_trace_counts")
        await call("vm_stop")

    mcp_session(script)
    calls = calls_of(trace)
    from box86mcp.inttrace import pointer_arg

    failed = [c for c in calls if c["state"] == "returned" and c["ret_eflags"] & 1]
    lines = ["## 2. DOS 6.22: TYPE and DIR (INT 21h, names captured at DS:DX and DS:SI)", "",
             f"{len(calls)} INT 21h calls; {len(failed)} returned with the carry flag set (an error).", "",
             "`interrupt_trace_read(ah=0x6C)`, DOS 6.22's extended open (the name is at DS:SI):", "",
             "```", shown["open"], "```", "",
             "`interrupt_trace_read(ah=0x4E)`, find first, from the second DIR (the pattern is at DS:DX):", "",
             "```", shown["find"], "```", "",
             "Failed calls (CF set) in the saved trace, by function and DOS error code:", ""]
    groups = Counter()
    for c in failed:
        ah = (c["regs"]["eax"] >> 8) & 0xFF
        ptr = pointer_arg(0x21, ah)
        name = bytes.fromhex(c["captured"].get(ptr, "")).split(b"\0")[0].decode("cp437", "replace") if ptr else ""
        groups[(ah, c["name"], c["out"]["eax"] & 0xFFFF, name)] += 1
    for (ah, fn, err, name), n in groups.most_common():
        lines.append(f"- AH={ah:02X}h {fn}: error {err}" + (f" on `{name}`" if name else "") + (f", {n} times" if n > 1 else ""))
    return lines + ["", "`interrupt_trace_counts()`:", "", "```", shown["counts"], "```", ""]


def part_w95(out: Path, src: Path, ms: int = 90000) -> list[str]:
    vm_dir, trace = out / "vm-w95", out / "w95.jsonl"
    shutil.rmtree(vm_dir, ignore_errors=True)
    shutil.copytree(src, vm_dir)
    trace.unlink(missing_ok=True)
    shown = {}

    async def script(call):
        await call("vm_start", vm_dir=str(vm_dir))
        await call("interrupt_trace_start", vectors=["21", "2F"])
        for _ in range(ms // 5000):           # read as it goes, so the ring never overflows
            await call("step", ms=5000)
            await call("interrupt_trace_read", max_calls=0, save=str(trace))
        shown["counts"] = await call("interrupt_trace_counts")
        await call("vm_stop")

    mcp_session(script)
    calls = calls_of(trace)
    by = Counter((c["vector"], c["mode"]) for c in calls)
    states = Counter(c["state"] for c in calls)
    lines = [f"## 3. Windows 95 booting ({ms // 1000} s from power-on; INT 21h and 2Fh)", "",
             "| | real | V86 | protected |", "|---|---|---|---|"]
    for v in (0x21, 0x2F):
        lines.append(f"| INT {v:02X}h | " + " | ".join(str(by.get((v, m), 0)) for m in ("real", "V86", "protected")) + " |")
    lines += ["", f"States: {dict(states)}.", ""]
    pm = [c for c in calls if c["mode"] == "protected"][:5]
    if pm:
        lines += ["The first protected-mode calls:", ""]
        for c in pm:
            lines.append(f"- INT {c['vector']:02X}h AH={(c['regs']['eax'] >> 8) & 0xFF:02X}h {c['name']} from "
                         f"{c['regs']['cs']:04x}:{c['ret_eip']:08x}, {c['state']}")
    return lines + ["", "```", shown["counts"], "```", ""]


def part_wc2(out: Path, src: Path, cue: str) -> list[str]:
    vm_dir, trace = out / "vm-wc2", out / "wc2.jsonl"
    shutil.rmtree(vm_dir, ignore_errors=True)
    shutil.copytree(src, vm_dir)
    trace.unlink(missing_ok=True)
    shown = {}

    async def script(call):
        await call("vm_start", vm_dir=str(vm_dir))
        await call("cdrom_insert", image=cue)
        await call("step", ms=30000)
        await call("interrupt_trace_start", vectors=["10", "21", "33"], capture=["ds:dx"])
        await call("type_text", text="CD \\WAR2X\nWAR2\n")
        for _ in range(30):                   # it polls the clock ~9000 times a second: read often
            await call("step", ms=1000)
            shown["last"] = await call("interrupt_trace_read", max_calls=0, save=str(trace))
        shown["counts"] = await call("interrupt_trace_counts")
        await call("vm_stop")

    mcp_session(script)
    calls = calls_of(trace)
    opens = []
    for c in calls:
        if c["vector"] == 0x21 and (c["regs"]["eax"] >> 8) & 0xFF in (0x3D, 0x4B) and c["captured"].get("ds:dx"):
            name = bytes.fromhex(c["captured"]["ds:dx"]).split(b"\0")[0].decode("cp437", "replace")
            failed = c["state"] == "returned" and c["ret_eflags"] & 1
            opens.append(f"`{name}`" + (" (exec)" if (c["regs"]["eax"] >> 8) & 0xFF == 0x4B else "")
                         + (f" (failed, error {c['out']['eax'] & 0xFFFF})" if failed else ""))
    video = [c for c in calls if c["vector"] == 0x10 and (c["regs"]["eax"] & 0xFF00) in (0x0000, 0x4F00)]
    lines = ["## 4. Warcraft II starting (30 s; INT 10h, 21h and 33h, file names at DS:DX)", "",
             f"{len(calls)} calls read; {shown['last'].split(';')[-1].strip() if 'LOST' in shown['last'] else 'none lost'}. "
             f"The files it opened, in order (the first 15 of {len(opens)} opens):", "",
             ", ".join(list(dict.fromkeys(opens))[:15]), "",
             "Its video mode calls:", ""]
    for c in video[:8]:
        lines.append(f"- AX={c['regs']['eax'] & 0xFFFF:04X}h BX={c['regs']['ebx'] & 0xFFFF:04X}h {c['name']}: "
                     + (f"AX={c['out']['eax'] & 0xFFFF:04X}h" if c["state"] == "returned" else c["state"]))
    return lines + ["", "```", shown["counts"], "```", ""]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--w95")
    ap.add_argument("--wc2")
    ap.add_argument("--wc2-cd")
    ap.add_argument("--parts", default="1234")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = ["# Software interrupt traces through 86box-mcp", ""]
    if "1" in a.parts:
        report += part_bioses(out)
    if "2" in a.parts:
        report += part_dos(out)
    if "3" in a.parts and a.w95:
        report += part_w95(out, Path(a.w95))
    if "4" in a.parts and a.wc2:
        report += part_wc2(out, Path(a.wc2), a.wc2_cd)
    (out / "report.md").write_text("\n".join(report))
    print("\n".join(report))


if __name__ == "__main__":
    main()
