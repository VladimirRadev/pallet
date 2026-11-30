"""Locate a QNX SDP installation and answer questions about its target files.

An SDP installed by the QNX Software Center has this shape::

    <root>/qnxsdp-env.sh
    <root>/target/qnx/<arch>/{lib,usr/lib,usr/bin,sbin,...}   ($QNX_TARGET/<arch>)
    <root>/.packages/metadata/<package-id>/<version>/assets.list

``assets.list`` names every file a package installed, relative to <root>.
Pallet reads those lists to record, for each file it copies into an image,
the SDP package and version it came from (used by the SBOM).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

ARCHES = ("x86_64", "aarch64le")
# Directories the QNX runtime linker searches by default, relative to $QNX_TARGET/<arch>.
LIB_DIRS = ("lib", "usr/lib", "lib/dll", "usr/lib/dll")


class SdpError(RuntimeError):
    pass


@dataclass(frozen=True)
class PackageRef:
    id: str
    version: str

    def __str__(self) -> str:
        return f"{self.id} {self.version}"


@dataclass(frozen=True)
class Sdp:
    root: Path
    target: Path

    @classmethod
    def locate(cls, path: str | os.PathLike | None = None) -> "Sdp":
        """Find the SDP from ``path`` (SDP root or $QNX_TARGET), else $QNX_TARGET, else ~/qnx800."""
        candidates: list[Path] = []
        if path is not None:
            candidates.append(Path(path))
        else:
            if os.environ.get("QNX_TARGET"):
                candidates.append(Path(os.environ["QNX_TARGET"]))
            candidates.append(Path.home() / "qnx800")
        for c in candidates:
            c = c.expanduser()
            if (c / "target" / "qnx").is_dir():
                return cls(root=c.resolve(), target=(c / "target" / "qnx").resolve())
            if c.name == "qnx" and c.parent.name == "target" and c.is_dir():
                return cls(root=c.parent.parent.resolve(), target=c.resolve())
        tried = ", ".join(str(c) for c in candidates)
        raise SdpError(
            f"QNX SDP not found (tried {tried}). Install QNX SDP 8.0 and run "
            "'source ~/qnx800/qnxsdp-env.sh', or pass --sdp <path>."
        )

    # ------------------------------------------------------------------ facts
    @cached_property
    def nto_version(self) -> str:
        """'8.0' for SDP 8.0, read from sys/nto_version.h."""
        h = self.target / "usr" / "include" / "sys" / "nto_version.h"
        try:
            m = re.search(r"_NTO_VERSION\s+(\d+)", h.read_text(errors="replace"))
        except OSError:
            m = None
        if not m:
            return "unknown"
        v = int(m.group(1))
        return f"{v // 100}.{(v % 100) // 10}"

    def arches(self) -> list[str]:
        return sorted(a for a in ARCHES if (self.target / a).is_dir())

    def baseline(self) -> str | None:
        """Installed baseline package, e.g. 'com.qnx.qnx800 8.0.0.00141T202311271501L'."""
        meta = self.root / ".packages" / "metadata"
        for d in sorted(meta.glob("com.qnx.qnx*")):
            if re.fullmatch(r"com\.qnx\.qnx\d+", d.name):
                versions = sorted(v.name for v in d.iterdir() if v.is_dir())
                if versions:
                    return f"{d.name} {versions[-1]}"
        return None

    # ---------------------------------------------------------------- lookups
    def arch_dir(self, arch: str) -> Path:
        if arch not in ARCHES:
            raise SdpError(f"unsupported architecture {arch!r}; QNX 8.0 targets are {', '.join(ARCHES)}")
        return self.target / arch

    def find_library(self, arch: str, name: str) -> Path | None:
        """Return the SDP file for shared library ``name`` (a DT_NEEDED value) or None."""
        if "/" in name:  # a path, not a name: never search with it (it could leave the SDP, e.g. ../ or /lib)
            return None
        base = self.arch_dir(arch)
        for d in LIB_DIRS:
            p = base / d / name
            if p.is_file():
                return p
        return None

    def target_file(self, arch: str, abs_path: str) -> Path | None:
        """Map an absolute path on the target (e.g. the ELF interpreter) to the SDP copy."""
        p = self.arch_dir(arch) / abs_path.lstrip("/")
        return p if p.is_file() else None

    @cached_property
    def _package_index(self) -> dict[str, PackageRef]:
        index: dict[str, PackageRef] = {}
        meta = self.root / ".packages" / "metadata"
        if not meta.is_dir():
            return index
        for pkg_dir in sorted(meta.iterdir()):
            if not pkg_dir.is_dir():
                continue
            for ver_dir in sorted(pkg_dir.iterdir()):  # newest version wins
                lst = ver_dir / "assets.list"
                if not lst.is_file():
                    continue
                ref = PackageRef(pkg_dir.name, ver_dir.name)
                for line in lst.read_text(errors="replace").splitlines():
                    line = line.strip()
                    if line.startswith("target/") or line.startswith("host/"):
                        index[line] = ref
        return index

    def package_of(self, path: Path) -> PackageRef | None:
        """SDP package that installed ``path``, or None if it is not an SDP file."""
        try:
            rel = Path(path).resolve().relative_to(self.root).as_posix()
        except ValueError:
            return None
        return self._package_index.get(rel)
