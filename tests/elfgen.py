"""Build tiny, valid ELF64 little-endian files for tests.

The files are not runnable. They contain exactly the structures Pallet
reads: the ELF header, a PT_INTERP segment, a dynamic section with
DT_NEEDED / DT_SONAME / DT_RUNPATH entries, a dynamic symbol table with
undefined (imported) symbols, and optionally a .debug_info section.
Using generated files keeps QNX SDP binaries out of the repository.
"""

from __future__ import annotations

import struct

EM = {"x86_64": 62, "aarch64le": 183}
ET_EXEC, ET_DYN = 2, 3
PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
SHT_PROGBITS, SHT_STRTAB, SHT_DYNAMIC, SHT_DYNSYM = 1, 3, 6, 11
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ, DT_SONAME, DT_RUNPATH = 0, 1, 5, 10, 14, 29


class _Strtab:
    def __init__(self) -> None:
        self.data = bytearray(b"\0")
        self.index: dict[str, int] = {}

    def add(self, s: str) -> int:
        if s not in self.index:
            self.index[s] = len(self.data)
            self.data += s.encode() + b"\0"
        return self.index[s]


def make_elf(
    machine: str = "x86_64",
    *,
    interpreter: str | None = "/usr/lib/ldqnx-64.so.2",
    needed: tuple[str, ...] = ("libc.so.6",),
    soname: str | None = None,
    runpath: str | None = None,
    imports: tuple[str, ...] = ("printf",),
    exports: tuple[str, ...] = (),
    debug_bytes: int = 0,
    elf_type: int | None = None,
) -> bytes:
    """Return the bytes of a minimal ELF64 LE file with the given dynamic info."""
    dynstr = _Strtab()
    for n in needed:
        dynstr.add(n)
    if soname:
        dynstr.add(soname)
    if runpath:
        dynstr.add(runpath)
    for s in imports + exports:
        dynstr.add(s)

    # dynamic symbol table: index 0 is the null symbol
    dynsym = bytearray(struct.pack("<IBBHQQ", 0, 0, 0, 0, 0, 0))
    for s in imports:  # undefined: st_shndx = 0
        dynsym += struct.pack("<IBBHQQ", dynstr.add(s), 0x12, 0, 0, 0, 0)
    for s in exports:  # defined in section 1
        dynsym += struct.pack("<IBBHQQ", dynstr.add(s), 0x12, 0, 1, 0x1000, 8)

    interp = (interpreter.encode() + b"\0") if interpreter else b""
    debug = b"\xab" * debug_bytes

    shstr = _Strtab()
    names = {n: shstr.add(n) for n in (".interp", ".dynstr", ".dynsym", ".dynamic", ".debug_info", ".shstrtab")}

    # Layout: header (64) | phdrs | interp | dynstr | dynsym | dynamic | debug | shstrtab | shdrs
    nph = 2 + (1 if interp else 0)
    off = 64 + 56 * nph
    interp_off = off
    off += len(interp)
    dynstr_off = off
    off += len(dynstr.data)
    off = (off + 7) & ~7
    dynsym_off = off
    off += len(dynsym)
    dynamic_off = off

    dyn = bytearray()
    for n in needed:
        dyn += struct.pack("<qQ", DT_NEEDED, dynstr.index[n])
    if soname:
        dyn += struct.pack("<qQ", DT_SONAME, dynstr.index[soname])
    if runpath:
        dyn += struct.pack("<qQ", DT_RUNPATH, dynstr.index[runpath])
    dyn += struct.pack("<qQ", DT_STRTAB, dynstr_off)  # vaddr == file offset (identity PT_LOAD)
    dyn += struct.pack("<qQ", DT_STRSZ, len(dynstr.data))
    dyn += struct.pack("<qQ", DT_NULL, 0)
    off += len(dyn)
    debug_off = off
    off += len(debug)
    shstr_off = off
    off += len(shstr.data)
    off = (off + 7) & ~7
    shoff = off

    sections = [(0, 0, 0, 0, 0, 0)]  # name, type, offset, size, link, entsize
    if interp:
        sections.append((names[".interp"], SHT_PROGBITS, interp_off, len(interp), 0, 0))
    dynstr_idx = len(sections)
    sections.append((names[".dynstr"], SHT_STRTAB, dynstr_off, len(dynstr.data), 0, 0))
    sections.append((names[".dynsym"], SHT_DYNSYM, dynsym_off, len(dynsym), dynstr_idx, 24))
    sections.append((names[".dynamic"], SHT_DYNAMIC, dynamic_off, len(dyn), dynstr_idx, 16))
    if debug:
        sections.append((names[".debug_info"], SHT_PROGBITS, debug_off, len(debug), 0, 0))
    shstrndx = len(sections)
    sections.append((names[".shstrtab"], SHT_STRTAB, shstr_off, len(shstr.data), 0, 0))

    if elf_type is None:
        elf_type = ET_DYN
    total = shoff + 64 * len(sections)
    out = bytearray(total)
    ident = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
    out[0:64] = ident + struct.pack(
        "<HHIQQQIHHHHHH", elf_type, EM[machine], 1, 0, 64, shoff, 0, 64, 56, nph, 64, len(sections), shstrndx
    )
    ph = bytearray()
    ph += struct.pack("<IIQQQQQQ", PT_LOAD, 5, 0, 0, 0, total, total, 0x1000)
    if interp:
        ph += struct.pack("<IIQQQQQQ", PT_INTERP, 4, interp_off, interp_off, interp_off, len(interp), len(interp), 1)
    ph += struct.pack("<IIQQQQQQ", PT_DYNAMIC, 6, dynamic_off, dynamic_off, dynamic_off, len(dyn), len(dyn), 8)
    out[64 : 64 + len(ph)] = ph
    out[interp_off : interp_off + len(interp)] = interp
    out[dynstr_off : dynstr_off + len(dynstr.data)] = dynstr.data
    out[dynsym_off : dynsym_off + len(dynsym)] = dynsym
    out[dynamic_off : dynamic_off + len(dyn)] = dyn
    out[debug_off : debug_off + len(debug)] = debug
    out[shstr_off : shstr_off + len(shstr.data)] = shstr.data
    sh = bytearray()
    for name, typ, soff, size, link, entsize in sections:
        sh += struct.pack("<IIQQQQIIQQ", name, typ, 0, soff, soff, size, link, 0, 1, entsize)
    out[shoff : shoff + len(sh)] = sh
    return bytes(out)
