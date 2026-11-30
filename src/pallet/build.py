"""Turn an ImageSpec into the exact file list of a QNX container image.

What the QNX runtime linker needs inside a container
----------------------------------------------------
A container is a chroot: every path a program opens is resolved inside the
image. A dynamically linked QNX program therefore needs, inside the image,

* its program interpreter at the absolute path stored in ``PT_INTERP``
  (``/usr/lib/ldqnx-64.so.2`` on QNX 8.0), and
* every library named by ``DT_NEEDED``, recursively, in a directory the
  runtime linker searches.

The linker searches ``LD_LIBRARY_PATH``, then the file's ``DT_RUNPATH``, then
the system default ``_CS_LIBPATH``, which the *host* sets at boot and which
differs between targets (``/proc/boot:/system/lib:/system/lib/dll`` on a
mkqnximage QEMU image). Pallet does not rely on the host value: it puts every
library it takes from the SDP in ``/proc/boot``, links the interpreter path
to it, and sets ``LD_LIBRARY_PATH=/proc/boot`` in the image, the same layout
and environment as the base image and Dockerfile in the QNX Containers user
guide. The checks therefore search only ``LD_LIBRARY_PATH`` and ``DT_RUNPATH``.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from pathlib import Path

from .elf import ElfError, ElfInfo, is_elf, parse_elf
from .sdp import PackageRef, Sdp
from .spec import ImageSpec, SpecError

LIB_DIR = "/proc/boot"


@dataclass
class Entry:
    path: str                     # absolute path inside the image
    kind: str                     # "file" | "dir" | "symlink"
    mode: int = 0o755
    uid: int = 0
    gid: int = 0
    source: Path | None = None    # host file to copy (kind == "file")
    link: str | None = None       # symlink target (kind == "symlink")
    origin: str | None = None     # "app" (Palletfile) or "sdp" (QNX SDP)
    reason: str = ""              # why Pallet added it
    package: PackageRef | None = None  # SDP package that installed the source
    size: int = 0


@dataclass
class Layout:
    arch: str
    entries: list[Entry]
    elf: dict[str, ElfInfo] = field(default_factory=dict)
    unresolved: list[tuple[str, str]] = field(default_factory=list)  # (file, missing name)
    env: dict[str, str] = field(default_factory=dict)

    def by_path(self) -> dict[str, Entry]:
        return {e.path: e for e in self.entries}


def image_env(env: dict[str, str]) -> dict[str, str]:
    """The image environment: LD_LIBRARY_PATH always includes /proc/boot, where Pallet puts SDP libraries."""
    ld = env.get("LD_LIBRARY_PATH")
    if not ld:
        return {"LD_LIBRARY_PATH": LIB_DIR, **env}
    return env if LIB_DIR in ld.split(":") else {**env, "LD_LIBRARY_PATH": f"{ld}:{LIB_DIR}"}


def library_dirs(info: ElfInfo, env: dict[str, str]) -> list[str]:
    """Directories inside the image the runtime linker searches for ``info``'s libraries, without
    relying on the target's _CS_LIBPATH."""
    ld = [p for p in env.get("LD_LIBRARY_PATH", "").split(":") if p.startswith("/")]
    return ld + [p for p in info.runpath if p.startswith("/")]


def resolve(paths: dict[str, Entry], path: str) -> Entry | None:
    """The entry ``path`` names inside the image, following symlinks in every component
    (e.g. /usr/lib -> /proc/boot); None if it is missing, dangles or loops."""
    parts = [p for p in path.split("/") if p]
    cur, hops = "/", 0
    while parts:
        nxt = posixpath.join(cur, parts[0])
        e = paths.get(nxt)
        if e is None and len(parts) > 1:  # parent directories may be implicit (added later, or absent in a layer)
            cur, parts = nxt, parts[1:]
            continue
        if e is None or (e.kind == "file" and len(parts) > 1):
            return None
        if e.kind == "symlink":
            hops += 1
            if hops > 16:
                return None
            target = posixpath.normpath(posixpath.join(cur, e.link))  # absolute links restart at the image root
            parts = [p for p in target.split("/") if p] + parts[1:]
            cur = "/"
            continue
        cur, parts = e.path, parts[1:]
    return paths.get(cur)


def find_library(paths: dict[str, Entry], name: str, dirs: list[str]) -> str | None:
    for d in dirs:
        p = posixpath.join(d, name)
        hit = resolve(paths, p)
        if hit is not None and hit.kind == "file":
            return p
    return None


def assemble(spec: ImageSpec, sdp: Sdp, arch: str) -> Layout:
    """Compute every file, directory and symlink of the image for ``arch``."""
    if arch not in spec.arches:
        raise SpecError(f"arch {arch!r} is not listed in the Palletfile (arch = {spec.arches})")
    paths: dict[str, Entry] = {}
    elf: dict[str, ElfInfo] = {}
    env = image_env(spec.config.env)

    def add_file(dst: str, src: Path, origin: str, reason: str, mode, uid, gid, package=None) -> None:
        data = src.read_bytes()
        info = None
        if is_elf(data):
            try:
                info = parse_elf(data)
            except ElfError as e:
                raise SpecError(f"{src}: {e}") from None
            elf[dst] = info
        if mode is None:
            mode = 0o755 if info is not None else 0o644
        paths[dst] = Entry(dst, "file", mode, uid or 0, gid or 0, src, None, origin, reason, package, len(data))

    for i, f in enumerate(spec.files):
        rel = f.src.replace("{arch}", arch)
        src = spec.base_dir / rel
        if not src.is_file():
            raise SpecError(f"file[{i}]: source {rel} not found (looked for {src})")
        add_file(f.dst, src, "app", "listed in Palletfile", f.mode, f.uid, f.gid)
    for i, f in enumerate(spec.sdp):
        src = sdp.target_file(arch, f.path)
        if src is None:
            raise SpecError(f"sdp[{i}]: {f.path} is not in the SDP ({sdp.arch_dir(arch)})")
        add_file(f.dst, src, "sdp", "listed in Palletfile", f.mode, f.uid, f.gid, sdp.package_of(src))
    for s in spec.symlinks:
        paths[s.path] = Entry(s.path, "symlink", 0o777, link=s.target, origin="app", reason="listed in Palletfile")

    # Breadth-first closure over interpreters and DT_NEEDED, in a stable order.
    unresolved: list[tuple[str, str]] = []
    queue = sorted(elf)
    while queue:
        path = queue.pop(0)
        info = elf[path]
        added: list[str] = []
        if info.interpreter and resolve(paths, info.interpreter) is None:
            src = sdp.target_file(arch, info.interpreter)
            base = posixpath.join(LIB_DIR, posixpath.basename(info.interpreter))
            if src is None:
                unresolved.append((path, info.interpreter))
            else:
                if base not in paths:
                    add_file(base, src, "sdp", f"interpreter of {path}", None, 0, 0, sdp.package_of(src))
                    added.append(base)
                if resolve(paths, info.interpreter) is None and info.interpreter not in paths:
                    rel = posixpath.relpath(base, posixpath.dirname(info.interpreter))
                    paths[info.interpreter] = Entry(info.interpreter, "symlink", 0o777, link=rel, origin="sdp",
                                                    reason=f"interpreter of {path}")
        for name in info.needed:
            if find_library(paths, name, library_dirs(info, env)):
                continue
            dst = posixpath.join(LIB_DIR, name)
            src = sdp.find_library(arch, name)
            if src is None or dst in paths:  # dst taken by a non-library entry: report, never re-add
                if (path, name) not in unresolved:
                    unresolved.append((path, name))
                continue
            add_file(dst, src, "sdp", f"needed by {path}", None, 0, 0, sdp.package_of(src))
            added.append(dst)
        queue.extend(p for p in added if p in elf)

    # Every parent directory exists in the layer, owned by root.
    for p in list(paths):
        d = posixpath.dirname(p)
        while d != "/" and d not in paths:
            paths[d] = Entry(d, "dir", 0o755)
            d = posixpath.dirname(d)

    return Layout(arch, [paths[p] for p in sorted(paths)], elf, unresolved, env)
