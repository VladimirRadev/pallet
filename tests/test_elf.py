import os
import shutil

import pytest

from elfgen import make_elf
from pallet.elf import ElfError, is_elf, parse_elf


def test_executable_dynamic_info():
    info = parse_elf(
        make_elf(
            "x86_64",
            interpreter="/usr/lib/ldqnx-64.so.2",
            needed=("libc.so.6", "libsocket.so.4"),
            imports=("printf", "fork", "socket"),
        )
    )
    assert info.machine == "x86_64"
    assert info.interpreter == "/usr/lib/ldqnx-64.so.2"
    assert info.needed == ("libc.so.6", "libsocket.so.4")
    assert info.imports == frozenset({"printf", "fork", "socket"})
    assert info.soname is None
    assert info.is_executable


def test_shared_library_has_soname_and_no_interpreter():
    info = parse_elf(
        make_elf("aarch64le", interpreter=None, needed=("libc.so.6",), soname="libfoo.so.1", exports=("foo",))
    )
    assert info.machine == "aarch64le"
    assert info.soname == "libfoo.so.1"
    assert info.interpreter is None
    assert not info.is_executable
    assert "foo" not in info.imports  # defined symbols are exports, not imports


def test_runpath_is_split_on_colons():
    info = parse_elf(make_elf(runpath="/opt/app/lib:/proc/boot"))
    assert info.runpath == ("/opt/app/lib", "/proc/boot")


def test_debug_info_is_measured():
    assert parse_elf(make_elf(debug_bytes=4096)).debug_bytes == 4096
    assert parse_elf(make_elf()).debug_bytes == 0


def test_is_elf_magic():
    assert is_elf(make_elf())
    assert not is_elf(b"#!/bin/sh\necho hi\n")
    assert not is_elf(b"")


@pytest.mark.parametrize(
    "blob",
    [b"\x7fELF", b"\x7fELF" + bytes([1, 1, 1]) + b"\0" * 60, b"\x7fELF" + bytes([2, 2, 1]) + b"\0" * 60],
    ids=["truncated", "elf32", "big-endian"],
)
def test_rejects_unsupported_or_broken_files(blob):
    with pytest.raises(ElfError):
        parse_elf(blob)


def test_rejects_offsets_outside_file():
    data = bytearray(make_elf())
    data[40:48] = (len(data) + 1000).to_bytes(8, "little")  # e_shoff beyond the end
    with pytest.raises(ElfError):
        parse_elf(bytes(data))


@pytest.mark.skipif(not os.path.exists("/bin/ls") or shutil.which("ls") is None, reason="needs a host ELF")
def test_parses_a_real_host_binary():
    real = os.path.realpath(shutil.which("ls"))
    with open(real, "rb") as f:
        data = f.read()
    if not is_elf(data):
        pytest.skip("host ls is not ELF")
    info = parse_elf(data)
    assert info.machine in {"x86_64", "aarch64le"}
    assert any(n.startswith("libc.so") for n in info.needed)
