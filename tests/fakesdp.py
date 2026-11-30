"""A miniature QNX SDP directory tree made of synthetic ELF files.

It mirrors the real layout (target/qnx/<arch>/{lib,usr/lib,usr/bin},
.packages/metadata/<package>/<version>/assets.list) closely enough for
Pallet's resolver and SBOM code, without any QNX-owned bytes.
"""

from __future__ import annotations

from pathlib import Path

from elfgen import make_elf

INTERP = "/usr/lib/ldqnx-64.so.2"

# relative path under target/qnx/<arch> -> (package id, ELF kwargs)
LAYOUT = {
    "usr/lib/ldqnx-64.so.2": ("com.qnx.qnx800.target.base", dict(interpreter=None, needed=(), soname="ldqnx-64.so.2", imports=())),
    "lib/libc.so.6": ("com.qnx.qnx800.target.base", dict(interpreter=None, needed=("libgcc_s.so.1",), soname="libc.so.6", imports=())),
    "lib/libgcc_s.so.1": ("com.qnx.qnx800.target.base", dict(interpreter=None, needed=("libc.so.6",), soname="libgcc_s.so.1", imports=())),
    "lib/libsocket.so.4": ("com.qnx.qnx800.target.net.base", dict(interpreter=None, needed=("libc.so.6",), soname="libsocket.so.4", imports=())),
    "usr/lib/libz.so.2": ("com.qnx.qnx800.target.base.compression.libz", dict(interpreter=None, needed=("libc.so.6",), soname="libz.so.2", imports=())),
    "usr/bin/toybox": ("com.qnx.qnx800.osr.toybox", dict(needed=("libc.so.6",), imports=("printf",))),
    "sbin/shutdown": ("com.qnx.qnx800.target.base.shutdown", dict(needed=("libc.so.6",), imports=("sysmgr_reboot",))),
}
VERSIONS = {
    "com.qnx.qnx800.target.base": "8.0.6.00398T202611040724L",
    "com.qnx.qnx800.target.net.base": "8.0.1.00120T202509011200L",
    "com.qnx.qnx800.target.base.compression.libz": "1.3.1.00010T202508011200L",
    "com.qnx.qnx800.osr.toybox": "0.8.11.00001T202507011200L",
    "com.qnx.qnx800.target.base.shutdown": "8.0.0.00001T202311271501L",
}


def make_fake_sdp(root: Path, arches: tuple[str, ...] = ("x86_64", "aarch64le")) -> Path:
    """Create the tree under ``root`` and return the QNX_TARGET path."""
    target = root / "target" / "qnx"
    assets: dict[str, list[str]] = {}
    for arch in arches:
        for rel, (pkg, kw) in LAYOUT.items():
            p = target / arch / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            kw = dict(kw)
            kw.setdefault("interpreter", INTERP)
            p.write_bytes(make_elf(arch, **kw))
            assets.setdefault(pkg, []).append(f"target/qnx/{arch}/{rel}")
    (target / "usr" / "include" / "sys").mkdir(parents=True, exist_ok=True)
    (target / "usr" / "include" / "sys" / "nto_version.h").write_text("#define _NTO_VERSION 800\n")
    for pkg, files in assets.items():
        meta = root / ".packages" / "metadata" / pkg / VERSIONS[pkg]
        meta.mkdir(parents=True, exist_ok=True)
        (meta / "assets.list").write_text("AssetDescriptor.json\n" + "\n".join(files) + "\nMETA-INF/buildinfo\n")
    baseline = root / ".packages" / "metadata" / "com.qnx.qnx800" / "8.0.0.00141T202311271501L"
    baseline.mkdir(parents=True, exist_ok=True)
    (baseline / "assets.list").write_text("")
    return target
