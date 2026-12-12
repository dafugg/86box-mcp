# Software interrupt traces

86Box's `inttrace` automation command records the guest's `INT n` instructions for the vectors
you choose: the registers at each call and on return, bytes behind up to four pointers, and the
timing in emulated ms and CPU cycles. 86box-mcp's tools put names on the calls:

| Tool | What it does |
|---|---|
| `interrupt_trace_start(vectors, capture, timeout_ms)` | Trace e.g. `["10", "21", "33"]`, capturing e.g. `["ds:dx", "ds:si"]` (file names) |
| `interrupt_trace_read(max_calls, vector, ah, failed_only, save)` | The calls since the last read, decoded and named; filter by vector, function or failure (CF set); `save` appends every call to a JSON-lines file |
| `interrupt_trace_counts()` | Calls per function, most frequent first |
| `interrupt_trace_stop()` | Stop; what was traced can still be read |

It sees software interrupts only, not hardware IRQs, INT3 or calls a handler chains with `CALL
FAR`. While a call waits for its return, 86Box interprets instead of recompiling; a call that isn't
back within `timeout_ms` of emulated time (by default 1 s: a program waiting at a prompt for keys
does that) is given up on, so the guest goes back to full speed.

## Running the demo

```sh
BOX86_DOS_BASE_IMG=~/vms/dos622.img python examples/inttrace/demo.py OUT_DIR \
    --w95 PATH/TO/WIN95_VM --wc2 PATH/TO/WC2_VM --wc2-cd "PATH/TO/WC2.cue"
```

Parts 1 and 2 need only the DOS image; 3 and 4 run on copies of the VMs given. With the Docker-run
86Box, `OUT_DIR` must be under `$HOME`, `/tmp` or the repo, or 86Box can't see the VMs made there.

## What it showed

The test image's DOS has no `C:\DOS` folder, hence the "path not found" errors in part 2; the
calls given up there are COMMAND.COM's keyboard input (AH=0Ah), waiting at the prompt for more than
the 1 s timeout.

## 1. One program, five video BIOSes (INT 10h)

A COM program asks for VBE controller information (4F00h), mode information for 101h (4F01h), sets VBE mode 101h (4F02h), then BIOS mode 13h, then text mode 3. AX=004Fh is VBE's success; anything else is the BIOS saying it can't.

| Video BIOS | 4F00h | 4F01h | 4F02h | mode 13h | mode 3 | INT 10h calls in all |
|---|---|---|---|---|---|---|
| IBM VGA | AX=4F00h, 252 cycles | AX=4F01h, 252 cycles | AX=4F02h, 252 cycles | AX=0020h, 4,748,024 cycles | AX=0030h, 2,843,189 cycles | 20 |
| Tseng ET4000AX | AX=4F00h, 81 cycles | AX=4F01h, 81 cycles | AX=4F02h, 81 cycles | AX=0020h, 6,965,076 cycles | AX=0020h, 6,658,401 cycles | 20 |
| Cirrus Logic GD5428 | AX=004Fh, 226,534 cycles | AX=004Fh, 2,528 cycles | AX=004Fh, 13,304,341 cycles | AX=0013h, 722,850 cycles | AX=0003h, 404,693 cycles | 20 |
| S3 Trio64 | AX=004Fh, 975 cycles | AX=004Fh, 1,342 cycles | AX=004Fh, 15,736,778 cycles | AX=0013h, 303,490 cycles | AX=0003h, 325,674 cycles | 20 |
| ATI Mach64 GX | AX=004Fh, 778 cycles | AX=004Fh, 14,002,302 cycles | AX=004Fh, 42,772,355 cycles | AX=0013h, 917,352 cycles | AX=0003h, 939,042 cycles | 20 |

## 2. DOS 6.22: TYPE and DIR (INT 21h, names captured at DS:DX and DS:SI)

186 INT 21h calls; 74 returned with the carry flag set (an error).

`interrupt_trace_read(ah=0x6C)`, DOS 6.22's extended open (the name is at DS:SI):

```
131 calls read (2 matching); 0 waiting for their return, 3 given up so far
#4 t=5538ms INT 21h AH=6Ch extended open
    in:  ax=6c00 bx=0000 cx=0000 dx=0101 si=a6a6 di=9d6c bp=0091 ds=94c6 es=94c6 from 94c6:217d
    at ds:si: 'C:\\AUTOEXEC.BAT'
    out: ax=0005 bx=0000 cx=0001 dx=0101 si=a6a6 di=9d6c bp=0091 es=94c6  (0 ms, 8017 cycles)
#97 t=8788ms INT 21h AH=6Ch extended open
    in:  ax=6c00 bx=0000 cx=0000 dx=0101 si=a6a6 di=9d6c bp=008c ds=94c6 es=94c6 from 94c6:217d
    at ds:si: 'NOFILE.TXT'
    out: ax=0002 bx=0000 cx=0000 dx=0101 si=a6a6 di=9d6c bp=008c es=94c6  CF  (0 ms, 10203 cycles)
```

`interrupt_trace_read(ah=0x4E)`, find first, from the second DIR (the pattern is at DS:DX):

```
55 calls read (1 matching); 0 waiting for their return, 4 given up so far
#151 t=10429ms INT 21h AH=4Eh find first
    in:  ax=4e20 bx=000d cx=0000 dx=a6a6 si=0091 di=a6b2 bp=0091 ds=94c6 es=94c6 from 94c6:1562
    at ds:dx: 'C:\\DOS\\*.SYS'
    out: ax=0003 bx=000d cx=0000 dx=a6a6 si=0091 di=a6b2 bp=0091 es=94c6  CF  (0 ms, 6913 cycles)
```

Failed calls (CF set) in the saved trace, by function and DOS error code:

- AH=3Eh close: error 6, 59 times
- AH=5Dh server: error 1, 8 times
- AH=44h IOCTL: error 1, 2 times
- AH=4Eh find first: error 3 on `C:\DOS\*.SYS`, 2 times
- AH=3Bh chdir: error 3 on `C:\DOS`, 2 times
- AH=6Ch extended open: error 2 on `NOFILE.TXT`

`interrupt_trace_counts()`:

```
INT 21h: 186 calls
  AH=3Eh      60  close
  AH=40h      39  write
  AH=25h      12  set vector
  AH=29h      12  parse file name
  AH=02h       8  write char
  AH=5Dh       8  server
  AH=38h       6  country
  AH=47h       6  get cwd
  AH=59h       5  extended error
  AH=0Ah       4  buffered input
  AH=19h       4  get drive
  AH=63h       4  lead byte table
  AH=44h       3  IOCTL
  AH=11h       2  find first FCB
  AH=1Ah       2  set DTA
  AH=3Bh       2  chdir
  AH=42h       2  seek
  AH=4Eh       2  find first
  AH=69h       2  disk serial number
  AH=6Ch       2  extended open
  AH=3Fh       1  read
```

## 3. Windows 95 booting (90 s from power-on; INT 21h and 2Fh)

| | real | V86 | protected |
|---|---|---|---|
| INT 21h | 2256 | 5 | 34 |
| INT 2Fh | 489 | 88 | 32 |

States: {'returned': 2897, 'waiting': 2, 'gave up': 5}.

The first protected-mode calls:

- INT 2Fh AH=16h Windows from 009f:0000cab3, returned
- INT 21h AH=33h Ctrl-Break from 009f:0000cffa, returned
- INT 21h AH=33h Ctrl-Break from 009f:0000d005, returned
- INT 21h AH=34h  from 009f:0000d009, returned
- INT 21h AH=19h get drive from 009f:0000d015, returned

```
INT 21h: 2295 calls
  AH=3Fh     507  read
  AH=42h     433  seek
  AH=48h     353  allocate
  AH=49h     332  free
  AH=3Eh     129  close
  AH=58h      80  memory strategy
  AH=3Dh      78  open
  AH=44h      69  IOCTL
  AH=52h      50  list of lists
  AH=30h      39  get DOS version
  AH=25h      38  set vector
  AH=35h      29  get vector
  AH=43h      20  attributes
  AH=33h      17  Ctrl-Break
  AH=1Ah      11  set DTA
  AH=29h      11  parse file name
  AH=4Ah      11  resize
  AH=19h      10  get drive
  AH=4Bh       9  exec
  AH=4Eh       7  find first
  AH=51h       6  get PSP
  AH=38h       5  country
  AH=50h       5  set PSP
  AH=62h       4  get PSP
  AH=71h       4  
  AH=34h       3  
  AH=4Fh       3  find next
  AH=5Fh       3  
  AH=09h       2  write string
  AH=0Dh       2  disk reset
  AH=0Eh       2  select drive
  AH=45h       2  dup
  AH=4Dh       2  return code
  AH=55h       2  
  AH=57h       2  file date and time
  AH=63h       2  lead byte table
  AH=73h       2  
  AH=1Ch       1  
  AH=2Bh       1  
  AH=31h       1  stay resident
  AH=37h       1  switch char
  AH=3Ch       1  create
  AH=41h       1  delete
  AH=4Ch       1  exit
  AH=60h       1  
  AH=65h       1  country info
  AH=DCh       1  
  AH=EAh       1  
INT 2Fh: 609 calls
  AH=4Ah     222  HMA
  AH=11h     209  network redirector
  AH=16h      54  Windows
  AH=15h      27  CD-ROM (MSCDEX)
  AH=08h      26  
  AH=12h      24  DOS internal
  AH=43h      23  XMS
  AH=4Bh       4  
  AH=AEh       4  
  AH=19h       3  
  AH=13h       2  
  AH=46h       2  
  AH=55h       2  
  AH=58h       2  
  AH=B7h       2  
  AH=40h       1  
  AH=54h       1  
  AH=56h       1  
```

## 4. Warcraft II starting (30 s; INT 10h, 21h and 33h, file names at DS:DX)

271657 calls read; none lost. The files it opened, in order (the first 15 of 84 opens):

`C:\WAR2X\WAR2.EXE` (exec), `C:\WAR2X\WAR2.EXE`, `C:\WAR2X\WAR2.ETX` (failed, error 2), `vm.vmc` (failed, error 2), `.\AEAABPAB.SWP` (failed, error 2), `c:\war2x\war2.ini`, `c:\war2x\data\maindat.war`, `c:\war2x\data\rezdat.war`, `c:\war2x\data\strdat.war`, `c:\war2x\data\sfxdat.sud`, `MDI.INI`, `SBPRO2.MDI`, `c:\war2x\drivers\warcraft.OPL`, `DIG.INI`, `SB16.DIG`

Its video mode calls:

- AX=4F00h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F00h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh
- AX=4F01h BX=0000h VESA BIOS extension: AX=004Fh

```
INT 10h: 106 calls
  AH=4Fh      71  VESA BIOS extension
  AH=0Eh      30  teletype output
  AH=00h       2  set video mode
  AH=0Fh       1  get video mode
  AH=11h       1  character generator
  AH=1Ah       1  display combination
INT 21h: 271519 calls
  AH=2Ch  267558  get time
  AH=3Fh    2436  read
  AH=42h     586  seek
  AH=FFh     181  
  AH=44h     177  IOCTL
  AH=50h     166  set PSP
  AH=51h      88  get PSP
  AH=3Dh      83  open
  AH=3Eh      80  close
  AH=48h      43  allocate
  AH=3Bh      25  chdir
  AH=35h      14  get vector
  AH=30h      12  get DOS version
  AH=25h      11  set vector
  AH=49h       9  free
  AH=29h       6  parse file name
  AH=4Ah       6  resize
  AH=33h       4  Ctrl-Break
  AH=40h       4  write
  AH=41h       4  delete
  AH=1Ah       3  set DTA
  AH=47h       3  get cwd
  AH=4Fh       3  find next
  AH=34h       2  
  AH=38h       2  country
  AH=3Ch       2  create
  AH=5Dh       2  server
  AH=02h       1  write char
  AH=0Ah       1  buffered input
  AH=19h       1  get drive
  AH=36h       1  free disk space
  AH=43h       1  attributes
  AH=4Bh       1  exec
  AH=4Eh       1  find first
  AH=5Ah       1  create temp
  AH=63h       1  lead byte table
INT 33h: 32 calls
  AH=00h      32  functions 00h-FFh by AX
```
