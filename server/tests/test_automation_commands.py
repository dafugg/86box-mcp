"""Tests for automation socket commands: wake, step paced, type, PC-98 text/keys, rdisk, mo, usb, serial_lines."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading

import pytest

from box86mcp import keys as K
from box86mcp import server
from box86mcp.protocol import Automation, AutomationError
from box86mcp.vm import AttachedVM, VM


class ScriptedBox:
    """TCP automation stub that records raw request lines (without stripping trailing spaces) and replies."""

    def __init__(self, handler):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.endpoint = f"tcp:127.0.0.1:{self.srv.getsockname()[1]}"
        self.handler = handler
        self.seen: list[str] = []
        self._stop = False
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        with conn:
            buf = b""
            while not self._stop:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    if raw.endswith(b"\r"):
                        raw = raw[:-1]
                    line = raw.decode("latin-1")
                    self.seen.append(line)
                    if line.startswith("media put "):
                        parts = line.split(" ")
                        size = int(parts[3])
                        while len(buf) < size:
                            more = conn.recv(65536)
                            if not more:
                                return
                            buf += more
                        payload, buf = buf[:size], buf[size:]
                        reply = self.handler(line, payload)
                    else:
                        reply = self.handler(line, None)
                    if reply is None:
                        return
                    conn.sendall((json.dumps(reply) + "\n").encode("utf-8"))

    def close(self):
        self._stop = True
        self.srv.close()


def _attach_box(handler):
    box = ScriptedBox(handler)
    vm = AttachedVM(box.endpoint)
    return box, vm


def _base_handler(extra=None, *, bios_mode=3, serial=None):
    def handle(line, payload):
        if line == "info":
            return {"ok": True, "machine_name": "Test PC", "floppy": [], "cdrom": [], "serial": serial or []}
        if line == "status":
            return {"ok": True, "protocol": 1, "version": "5.0", "ms": 100, "frames": 5, "held": True,
                    "paused": False, "ff": False, "w": 640, "h": 400, "bios_mode": bios_mode,
                    "quantum_ms": 1, "reasons_back": []}
        if extra:
            res = extra(line, payload)
            if res is not None:
                return res
        return {"ok": False, "error": "unknown command or wrong arguments"}

    return handle


def test_wake_sleep_and_reasons_back():
    def extra(line, _):
        if line == "step 50":
            return {"ok": True, "ms": 120, "frames": 6, "held": True, "stopped": "sleep"}
        if line == "wake":
            return {"ok": True, "ms": 120, "frames": 6, "held": True}
        if line == "release":
            return {"ok": True, "ms": 120, "frames": 6, "held": False, "reasons_back": ["user", "focus"]}
        return None

    box, vm = _attach_box(_base_handler(extra))
    old_vm, old_held = server._vm, server._held
    server._vm, server._held = vm, True
    try:
        step_out = server.step(50)
        assert "ACPI sleep" in step_out and "wake" in step_out
        wake_out = server.wake()
        assert "t=120ms" in wake_out
        rel_out = server.release()
        assert "paused by user, focus" in rel_out
        assert "wake" in box.seen
    finally:
        server._vm, server._held = old_vm, old_held
        vm.stop()
        box.close()


def test_step_paced_and_chunked():
    def extra(line, _):
        if line.startswith("step "):
            return {"ok": True, "ms": 500, "frames": 10, "held": True}
        return None

    box, vm = _attach_box(_base_handler(extra))
    try:
        vm.auto.step(100)
        vm.auto.step(100, paced=True)
        vm.auto.chunk_ms = 200
        vm.auto.step(500, paced=True)
        steps = [s for s in box.seen if s.startswith("step ")]
        assert steps == ["step 100", "step 100 paced", "step 200 paced", "step 200 paced", "step 100 paced"]
    finally:
        vm.stop()
        box.close()


def test_type_text_encoding_chunking_and_validation():
    def extra(line, _):
        if line.startswith("type "):
            return {"ok": True, "ms": 150, "frames": 7, "held": True}
        return None

    box, vm = _attach_box(_base_handler(extra))
    try:
        vm.auto.type_text("  A:\\DIR\t1\b\x1b\n ")
        typed = [s for s in box.seen if s.startswith("type ")]
        assert typed == [r"type \s A:\\DIR\t1\b\e\n\s"]

        vm.auto.type_text("   ")
        assert box.seen[-1] == r"type \s \s"

        before = len(box.seen)
        vm.auto.type_text("")
        assert box.seen[-1] == "status" and len(box.seen) == before + 1

        # Invalid chars fail before sending anything.
        before = len(box.seen)
        with pytest.raises(ValueError, match="cannot type"):
            vm.auto.type_text("ok\x00bad")
        with pytest.raises(ValueError, match="cannot type"):
            vm.auto.type_text("日本語")
        assert len(box.seen) == before

        # Long strings with escapes are chunked safely inside REQ_MAX without splitting escapes.
        long_text = "\\n" * 2000  # 2000 literal backslashes + 'n' -> 6000 wire bytes
        before = len(box.seen)
        vm.auto.type_text(long_text)
        chunks = [s for s in box.seen[before:] if s.startswith("type ")]
        assert len(chunks) >= 2
        assert all(len(c) <= 3510 for c in chunks)
        assert "".join(c[5:] for c in chunks) == r"\\n" * 2000
    finally:
        vm.stop()
        box.close()


def test_server_type_text_fallback_on_older_86box():
    def extra(line, _):
        if line.startswith("key "):
            return {"ok": True, "ms": 110, "frames": 5, "held": True}
        if line.startswith("step "):
            return {"ok": True, "ms": 130, "frames": 6, "held": True}
        return None

    box, vm = _attach_box(_base_handler(extra))
    old_vm, old_held = server._vm, server._held
    server._vm, server._held = vm, True
    try:
        out = server.type_text("Ab")
        assert "typed 2 chars" in out
        assert getattr(vm.auto, "has_type") is False
        assert any(s.startswith("type ") for s in box.seen)
        assert any(s.startswith("key down ") for s in box.seen)
        # Second call skips probing `type` once cached.
        before = len(box.seen)
        server.type_text("c")
        assert not any(s.startswith("type ") for s in box.seen[before:])
    finally:
        server._vm, server._held = old_vm, old_held
        vm.stop()
        box.close()


def test_pc98_text_wait_text_dos_run_and_keys():
    sjis_line = "A:\\>テスト".encode("cp932").ljust(80, b"\x00")
    prompt_line = "A:\\>".encode("cp932").ljust(80, b"\x00")
    blank = bytes(80)
    calls = {"text": 0}

    def extra(line, _):
        if line == "text":
            calls["text"] += 1
            if calls["text"] == 1:
                return {"ok": True, "mode": -1, "cols": 80, "rows": 2, "cursor": [-1, -1],
                        "charset": "shift_jis", "chars": [sjis_line.hex(), blank.hex()],
                        "attrs": [blank.hex(), blank.hex()]}
            return {"ok": True, "mode": -1, "cols": 80, "rows": 2, "cursor": [0, 4],
                    "charset": "shift_jis", "chars": [prompt_line.hex(), blank.hex()],
                    "attrs": [blank.hex(), blank.hex()]}
        if line.startswith("wait text "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "matched": True}
        if line.startswith(("type ", "step ")):
            return {"ok": True, "ms": 120, "frames": 6, "held": True}
        return None

    box, vm = _attach_box(_base_handler(extra, bios_mode=-1))
    old_vm, old_held = server._vm, server._held
    server._vm, server._held = vm, True
    try:
        scr = vm.auto.text()
        assert scr.mode == -1 and scr.charset == "shift_jis"
        assert scr.lines[0].startswith("A:\\>テスト")
        rendered = scr.render()
        assert "[pc98 80x2, cursor off]" in rendered

        # Non-ASCII wait_text encodes as Shift JIS on PC-98.
        r = vm.auto.wait_text("テスト", 1000)
        assert r["matched"] is True
        expected_wire = "テスト".encode("cp932").decode("latin-1")
        assert f"wait text 1000 {expected_wire}" in box.seen

        # dos_run works on PC-98 (bios_mode == -1) and uses native `type`.
        out = server.dos_run("DIR", timeout_ms=500, poll_ms=50)
        assert "A:\\>" in out and "[pc98 80x2, cursor row 0 col 4]" in out
        assert r"type DIR\n" in box.seen

        # Japanese 106-key / PC-98 scancodes exist in keys.py.
        assert K.scancode("kana") == 0x70
        assert K.scancode("ro") == 0x73
        assert K.scancode("xfer") == K.scancode("henkan") == 0x79
        assert K.scancode("nfer") == K.scancode("muhenkan") == 0x7B
        assert K.scancode("yen") == 0x7D
        assert K.scancode("kp_equals") == 0x59
        assert K.scancode("kp_comma") == 0x7E
    finally:
        server._vm, server._held = old_vm, old_held
        vm.stop()
        box.close()


def test_rdisk_mo_usb_floppy_left_out_and_serial_lines(tmp_path):
    img = tmp_path / "disk.img"
    img.write_bytes(b"\x00" * 512)
    mounted_floppies: list[dict] = []

    def extra(line, payload):
        if line == "media remove .":
            return {"ok": False, "error": "bad name"}
        if line.startswith("media remove "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line.startswith("media put "):
            name = line.split(" ")[2]
            return {"ok": True, "bytes": len(payload), "path": f"/remote/automation-media/{name}"}
        if line == "info":
            return {"ok": True, "machine_name": "Test PC", "floppy": mounted_floppies, "cdrom": [],
                    "serial": [{"port": 1, "device": "automation", "pos": 0}]}
        if line.startswith("fdd load "):
            parts = line.split(" ", 3)
            mounted_floppies[:] = [{"drive": int(parts[2]), "file": parts[3]}]
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "left_out": ["space", "root"]}
        if line.startswith("fdd eject "):
            mounted_floppies.clear()
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line.startswith("rdisk load "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "left_out": ["space"]}
        if line.startswith("rdisk eject "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line.startswith("mo load "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "left_out": ["read"]}
        if line.startswith("mo eject "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line == "usb ports":
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "ports": [
                {"port": "1", "state": "empty"},
                {"port": "1.2", "state": "flash", "image": "/remote/automation-media/disk.img",
                 "wp": True, "online": True},
            ]}
        if line.startswith("usb plug "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True, "left_out": ["space"]}
        if line.startswith("usb unplug "):
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line.startswith("serial lines "):
            return {"ok": True, "port": 1, "ms": 100, "dtr": 1, "rts": 0, "break": 0,
                    "cts": 1, "dsr": 0, "dcd": 1, "ri": 1}
        return None

    box = ScriptedBox(lambda l, p: extra(l, p) or _base_handler()(l, p))
    vm = AttachedVM(box.endpoint)
    old_vm, old_held = server._vm, server._held
    server._vm, server._held = vm, True
    try:
        # Floppy with drive C: (index 2), write_protect, and left_out reporting.
        out = server.floppy_insert(str(img), drive="C", write_protect=True)
        assert "in C:" in out and "space, root" in out
        assert "fdd load 2 wp:///remote/automation-media/disk.img" in box.seen
        assert server.floppy_eject("C") == "ejected C:"
        assert "fdd eject 2" in box.seen

        # Removable disk (rdisk) with wp:// prefix and media put over AttachedVM.
        out = server.rdisk_insert(f"wp://{img}", drive=1)
        assert "removable disk drive 1" in out and "space" in out
        assert "rdisk load 1 wp:///remote/automation-media/disk.img" in box.seen
        assert "ejected removable disk drive 1" in server.rdisk_eject(1)
        assert "rdisk eject 1" in box.seen

        # Magneto-optical (mo).
        out = server.mo_insert("/remote/folder", drive=0, write_protect=True)
        assert "M.O. drive 0" in out and "read" in out
        assert "mo load 0 wp:///remote/folder" in box.seen
        assert "ejected M.O. drive 0" in server.mo_eject(0)
        assert "mo eject 0" in box.seen

        # USB ports, plug, unplug.
        ports = server.usb_ports()
        assert len(ports) == 2 and ports[1]["port"] == "1.2" and ports[1]["state"] == "flash"
        out = server.usb_plug("1.2", str(img), write_protect=True)
        assert "USB port 1.2" in out and "space" in out
        assert "usb plug 1.2 wp:///remote/automation-media/disk.img" in box.seen
        assert "unplugged USB port 1.2" in server.usb_unplug("1.2")
        assert "usb unplug 1.2" in box.seen

        with pytest.raises(ValueError, match="USB port"):
            server.usb_plug("1 2", str(img))

        # media remove wrapper.
        vm.auto.remove_file("disk.img")
        assert "media remove disk.img" in box.seen

        # serial_lines tool.
        lines = server.serial_lines(port=1, cts=True, dsr=False, dcd=True, ri=True)
        assert lines["dtr"] == 1 and lines["ri"] == 1
        assert "serial lines 1 1 0 1 1" in box.seen
    finally:
        server._vm, server._held = old_vm, old_held
        vm.stop()
        box.close()


def test_vm_start_seed_flag(tmp_path, monkeypatch):
    """VM.start(seed=...) passes --automation-seed to 86Box."""
    vm_dir = tmp_path / "vm"
    vm_dir.mkdir()
    (vm_dir / "86box.cfg").write_text("[General]\nvid_renderer = qt_software\n")
    fake_bin = tmp_path / "86Box"
    fake_bin.write_text("#!/bin/sh\n")
    fake_bin.chmod(0o755)

    captured_cmd = []

    class DummyProc:
        stdin = None

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def fake_popen(cmd, **kwargs):
        captured_cmd.extend(cmd)
        return DummyProc()

    monkeypatch.setattr("box86mcp.vm.subprocess.Popen", fake_popen)
    v = VM(vm_dir, binary=fake_bin)
    monkeypatch.setattr(v.auto, "connect", lambda wait=60: None)
    monkeypatch.setattr(v.auto, "status", lambda: {"protocol": 1, "version": "5.0", "ms": 0})
    try:
        v.start(held=True, seed=0x1234)
        idx = captured_cmd.index("--automation-seed")
        assert captured_cmd[idx + 1] == str(0x1234)
    finally:
        v.stop()


def test_mcp_stdio_exposes_all_new_tools(tmp_path):
    """Real MCP ClientSession sees all new tools/schemas and can invoke them against a stub 86Box."""
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    def extra(line, _):
        if line == "wake":
            return {"ok": True, "ms": 100, "frames": 5, "held": True}
        if line == "step 25 paced":
            return {"ok": True, "ms": 125, "frames": 6, "held": True}
        if line == "usb ports":
            return {"ok": True, "ms": 125, "frames": 6, "held": True, "ports": [{"port": "1", "state": "empty"}]}
        if line == "type hello\\n":
            return {"ok": True, "ms": 149, "frames": 7, "held": True}
        return None

    box = ScriptedBox(_base_handler(extra))
    env = dict(os.environ, XDG_CACHE_HOME=str(tmp_path / "cache"), LOCALAPPDATA=str(tmp_path / "cache"))
    params = StdioServerParameters(command=sys.executable, args=["-m", "box86mcp.server"], env=env)

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name: t for t in (await s.list_tools()).tools}
                for name in ("wake", "serial_lines", "rdisk_insert", "rdisk_eject",
                             "mo_insert", "mo_eject", "usb_ports", "usb_plug", "usb_unplug"):
                    assert name in tools, f"missing MCP tool {name}"
                assert "paced" in tools["step"].input_schema["properties"]
                assert "paced" in tools["step_all"].input_schema["properties"]
                assert "seed" in tools["vm_start"].input_schema["properties"]

                res = await s.call_tool("vm_attach", {"endpoint": box.endpoint})
                assert not res.is_error, res
                res = await s.call_tool("wake", {})
                assert not res.is_error and "t=100ms" in res.content[0].text
                res = await s.call_tool("step", {"ms": 25, "paced": True})
                assert not res.is_error and "t=125ms" in res.content[0].text
                res = await s.call_tool("usb_ports", {})
                assert not res.is_error and '"port": "1"' in res.content[0].text
                res = await s.call_tool("type_text", {"text": "hello\n"})
                assert not res.is_error and "typed 6 chars" in res.content[0].text
                await s.call_tool("vm_stop", {"power_off": False})

    try:
        asyncio.run(go())
    finally:
        box.close()
