"""Read the parts of an ELF file that matter for packaging a QNX container.

QNX 8.0 targets (x86_64 and aarch64le) use 64-bit little-endian ELF.
For every executable or shared library Pallet needs to know:

* which CPU it was built for (``e_machine``), so an aarch64 library never
  lands in an x86_64 image;
* the program interpreter (``PT_INTERP``, on QNX ``/usr/lib/ldqnx-64.so.2``);
* the shared libraries it loads (``DT_NEEDED``), its own name (``DT_SONAME``)
  and its library search path (``DT_RUNPATH`` / ``DT_RPATH``);
* the dynamic symbols it imports, to spot calls such as ``fork`` that the
  QNX Containers documentation warns about;
* how many bytes of ``.debug_*`` sections it carries.

Only the Python standard library is used, so the reader runs on any host.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

ELF_MAGIC = b"\x7fELF"
MACHINES = {62: "x86_64", 183: "aarch64le"}
_ET = {1: "rel", 2: "exec", 3: "dyn", 4: "core"}

PT_DYNAMIC, PT_INTERP, PT_LOAD = 2, 3, 1
SHT_DYNAMIC, SHT_DYNSYM = 6, 11
DT_NULL, DT_NEEDED, DT_STRTAB, DT_SONAME, DT_RPATH, DT_RUNPATH = 0, 1, 5, 14, 15, 29


class ElfError(ValueError):
    """The data is not a 64-bit little-endian ELF file Pallet can read."""


@dataclass(frozen=True)
class ElfInfo:
    machine: str
    elf_type: str
    interpreter: str | None
    needed: tuple[str, ...]
    soname: str | None
    runpath: tuple[str, ...]
    imports: frozenset[str]
    debug_bytes: int

    @property
    def is_executable(self) -> bool:
        """True for programs (they request an interpreter); False for libraries."""
        return self.interpreter is not None or self.elf_type == "exec"


def is_elf(data: bytes) -> bool:
    return data[:4] == ELF_MAGIC


def _cstr(data: bytes, off: int) -> str:
    end = data.find(b"\0", off)
    if off < 0 or off >= len(data) or end < 0:
        raise ElfError(f"string at offset {off} is outside the file")
    return data[off:end].decode("utf-8", "replace")


def _unpack(fmt: str, data: bytes, off: int) -> tuple:
    size = struct.calcsize(fmt)
    if off < 0 or off + size > len(data):
        raise ElfError(f"structure at offset {off} ({size} bytes) is outside the file ({len(data)} bytes)")
    return struct.unpack_from(fmt, data, off)


def parse_elf(data: bytes) -> ElfInfo:
    """Parse ``data`` (the whole file) and return its packaging-relevant facts."""
    if len(data) < 64 or not is_elf(data):
        raise ElfError("not an ELF file or truncated header")
    if data[4] != 2:
        raise ElfError("only 64-bit ELF is supported (QNX 8.0 targets are 64-bit)")
    if data[5] != 1:
        raise ElfError("only little-endian ELF is supported")

    (e_type, e_machine, _ver, _entry, e_phoff, e_shoff, _flags, _ehsize, e_phentsize, e_phnum, e_shentsize,
     e_shnum, e_shstrndx) = _unpack("<HHIQQQIHHHHHH", data, 16)
    machine = MACHINES.get(e_machine, f"unknown({e_machine})")

    # Program headers: interpreter, dynamic segment and loadable segments.
    interpreter = None
    loads: list[tuple[int, int, int]] = []  # (vaddr, offset, filesz)
    dyn_seg: tuple[int, int] | None = None
    if e_phnum and e_phentsize < 56:
        raise ElfError("program header entries are too small")
    for i in range(e_phnum):
        p_type, _pf, p_offset, p_vaddr, _pa, p_filesz, _pm, _al = _unpack("<IIQQQQQQ", data, e_phoff + i * e_phentsize)
        if p_type == PT_INTERP:
            interpreter = _cstr(data, p_offset)
        elif p_type == PT_LOAD:
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == PT_DYNAMIC:
            dyn_seg = (p_offset, p_filesz)

    # Section headers: dynamic symbols and debug sections (optional in stripped files).
    sections: list[tuple] = []
    if e_shnum and e_shentsize < 64:
        raise ElfError("section header entries are too small")
    for i in range(e_shnum):
        sections.append(_unpack("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize))
    shstr_off = sections[e_shstrndx][4] if sections and e_shstrndx < len(sections) else None

    def sec_name(sec: tuple) -> str:
        return _cstr(data, shstr_off + sec[0]) if shstr_off is not None else ""

    def vaddr_to_offset(vaddr: int) -> int:
        for v, o, sz in loads:
            if v <= vaddr < v + sz:
                return o + (vaddr - v)
        raise ElfError(f"address {vaddr:#x} is not inside a loadable segment")

    # Dynamic entries come from PT_DYNAMIC (always present in dynamically linked files).
    needed: list[str] = []
    soname = None
    runpath: tuple[str, ...] = ()
    if dyn_seg is not None:
        entries = []
        off, size = dyn_seg
        for j in range(size // 16):
            tag, val = _unpack("<qQ", data, off + j * 16)
            if tag == DT_NULL:
                break
            entries.append((tag, val))
        strtab = next((val for tag, val in entries if tag == DT_STRTAB), None)
        if strtab is None:
            raise ElfError("dynamic segment has no DT_STRTAB")
        stroff = vaddr_to_offset(strtab)
        rpath = None
        for tag, val in entries:
            if tag == DT_NEEDED:
                needed.append(_cstr(data, stroff + val))
            elif tag == DT_SONAME:
                soname = _cstr(data, stroff + val)
            elif tag == DT_RUNPATH or (tag == DT_RPATH and rpath is None):
                rpath = _cstr(data, stroff + val)
        if rpath:
            runpath = tuple(p for p in rpath.split(":") if p)

    imports: set[str] = set()
    debug_bytes = 0
    for sec in sections:
        name = sec_name(sec)
        if name.startswith(".debug_") or name.startswith(".zdebug_"):
            debug_bytes += sec[5]
        if sec[1] == SHT_DYNSYM:
            link = sec[6]
            if link >= len(sections):
                raise ElfError("dynamic symbol table links to a missing string table")
            str_base = sections[link][4]
            entsize = sec[9] or 24
            for k in range(1, sec[5] // entsize):
                st_name, _info, _other, st_shndx, _value, _size = _unpack("<IBBHQQ", data, sec[4] + k * entsize)
                if st_shndx == 0 and st_name:
                    imports.add(_cstr(data, str_base + st_name))

    return ElfInfo(
        machine=machine,
        elf_type=_ET.get(e_type, f"type({e_type})"),
        interpreter=interpreter,
        needed=tuple(needed),
        soname=soname,
        runpath=runpath,
        imports=frozenset(imports),
        debug_bytes=debug_bytes,
    )
