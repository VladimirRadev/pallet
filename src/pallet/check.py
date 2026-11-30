"""Check a QNX container image against the QNX Containers 1.0 documentation.

Every rule comes from a statement in the QNX Containers user guide for
QNX SDP 8.0 (chapter and wording in RULES below). The checks run on a
Layout, so they work both on an image Pallet is about to build and on any
OCI tarball read back with oci.read_image (for example one built by Docker).

Errors stop ``pallet build``: the container would not start. Warnings are
documented caveats that make a container misbehave or weaken isolation.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from .build import LIB_DIR, Layout, find_library, library_dirs, resolve
from .spec import RunSpec

GUIDE = "https://www.qnx.com/developers/docs/8.0/com.qnx.doc.containers.user_guide/topic/"

# code: (severity, short name, documentation page)
RULES = {
    "PAL-E001": ("error", "missing-library", "u_qhost_01_build_base_image.html"),
    "PAL-E002": ("error", "missing-interpreter", "u_qhost_01_build_base_image.html"),
    "PAL-E003": ("error", "wrong-arch", "u_qtarget_01_pull_qconapp_image.html"),
    "PAL-E004": ("error", "no-entrypoint", "appendix_container_config.html"),
    "PAL-E005": ("error", "unreadable-by-user", "u_qtarget_03_create_qcontainer.html"),
    "PAL-W101": ("warning", "root-user", "appendix_security_policies.html"),
    "PAL-W102": ("warning", "setuid-ignored", "appendix_caveats.html"),
    "PAL-W103": ("warning", "privileged-tool", "appendix_caveats.html"),
    "PAL-W104": ("warning", "fork-exec-network-jail", "appendix_caveats.html"),
    "PAL-W105": ("warning", "socket-not-mounted", "u_qtarget_03_create_qcontainer.html"),
    "PAL-I201": ("info", "debug-info", ""),
}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}

FORK_EXEC = {"fork", "vfork", "execl", "execle", "execlp", "execv", "execve", "execvp", "execvpe", "daemon"}
SOCKET_CALLS = {"socket", "connect", "bind", "listen", "accept", "getaddrinfo", "gethostbyname"}
# Tools that act on the whole QNX host when run as root (the guide's example is shutdown).
PRIVILEGED_TOOLS = {"shutdown", "slay", "mount", "umount", "sysctl", "pfctl", "on"}
PRIVILEGED_CALLS = {"sysmgr_reboot"}


@dataclass(frozen=True)
class Finding:
    code: str
    path: str
    message: str

    @property
    def severity(self) -> str:
        return RULES[self.code][0]

    @property
    def doc(self) -> str:
        page = RULES[self.code][2]
        return GUIDE + page if page else ""

    def __str__(self) -> str:
        return f"{self.severity:<7} {self.code} {RULES[self.code][1]}: {self.path}: {self.message}"


def parse_user(user: str) -> tuple[int | None, int | None]:
    """OCI 'User' -> (uid, gid); names cannot be resolved without the target's passwd file."""
    m = re.fullmatch(r"(\d+)(?::(\d+))?", user.strip())
    if not m:
        return (0, 0) if user.strip() == "root" else (None, None)
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


def _allows(mode: int, owner: tuple[int, int], uid: int, gid: int | None, need: int) -> bool:
    if uid == 0:
        return True
    bits = mode >> 6 if owner[0] == uid else mode >> 3 if gid is not None and owner[1] == gid else mode
    return bits & need == need


def check(layout: Layout, user: str, argv: list[str], run: RunSpec | None = None) -> list[Finding]:
    """Return the findings for ``layout``; ``run`` (from the Palletfile) enables the pod rules."""
    out: list[Finding] = []
    paths = layout.by_path()
    uid, gid = parse_user(user)

    # --- the container must be able to start
    for path, info in sorted(layout.elf.items()):
        if info.machine != layout.arch:
            out.append(Finding("PAL-E003", path, f"built for {info.machine}, but the image is for {layout.arch}; "
                                                 "the QNX loader refuses it"))
        if info.interpreter and resolve(paths, info.interpreter) is None:
            out.append(Finding("PAL-E002", path, f"interpreter {info.interpreter} is not in the image"))
        dirs = library_dirs(info, layout.env)
        for name in info.needed:
            if find_library(paths, name, dirs) is None:
                hint = (f"; it is in {LIB_DIR}, which only the target's default library path may include: "
                        f"set LD_LIBRARY_PATH={LIB_DIR}") if find_library(paths, name, [LIB_DIR]) else ""
                out.append(Finding("PAL-E001", path, f"needs {name}, not found in LD_LIBRARY_PATH or "
                                                     f"DT_RUNPATH ({':'.join(dirs) or 'both empty'}){hint}"))
    if not argv:
        out.append(Finding("PAL-E004", "/", "no entrypoint or cmd: the container has no process to start"))
    elif argv[0].startswith("/") and resolve(paths, argv[0]) is None:
        out.append(Finding("PAL-E004", argv[0], "the entrypoint is not in the image"))
    if uid is not None:
        for e in layout.entries:
            need = 1 if e.kind == "dir" else 5 if e.path in layout.elf else 0
            if need and not _allows(e.mode, (e.uid, e.gid), uid, gid, need):
                what = "enter" if e.kind == "dir" else "read and execute"
                out.append(Finding("PAL-E005", e.path, f"uid {uid} cannot {what} it (mode {e.mode & 0o7777:04o}, "
                                                       f"owner {e.uid}:{e.gid})"))

    # --- documented caveats
    if uid is None and not user:
        out.append(Finding("PAL-W101", "/", "the image sets no user, so container creation fails unless the "
                                            "container configuration sets run_as_user; set [config] user, "
                                            "e.g. \"1000:1000\""))
    elif uid == 0:
        out.append(Finding("PAL-W101", "/", "the container runs as root; QNX Containers do not stop a root "
                                            "process from affecting the host"))
    for e in layout.entries:
        if e.kind == "file" and e.mode & 0o6000:
            out.append(Finding("PAL-W102", e.path, f"setuid/setgid bit (mode {e.mode:04o}) is ignored: qrunc runs "
                                                   "the process as the container user, not the file owner"))
    for path, info in sorted(layout.elf.items()):
        calls = sorted(info.imports & PRIVILEGED_CALLS)
        if posixpath.basename(path) in PRIVILEGED_TOOLS or calls:
            why = f"calls {', '.join(calls)}" if calls else "is a host administration tool"
            out.append(Finding("PAL-W103", path, f"{why}; run as root in a container it acts on the whole host"))
        forks = sorted(info.imports & FORK_EXEC)
        if forks and (run is None or run.network != "host"):
            out.append(Finding("PAL-W104", path, f"calls {', '.join(forks)}: a child made this way can lose the "
                                                 "pod's network jail; use posix_spawn() or procmgr_daemon()"))
        if run is not None and info.imports & SOCKET_CALLS and "/dev/socket" not in run.mounts:
            out.append(Finding("PAL-W105", path, "uses sockets but /dev/socket is not mounted; add "
                                                 "mounts = { \"/dev/socket\" = \"/dev/socket\" } to [run]"))
        if info.debug_bytes:
            out.append(Finding("PAL-I201", path, f"carries {info.debug_bytes} bytes of debug sections; "
                                                 "strip it to shrink the image"))

    return sorted(out, key=lambda f: (SEVERITY_ORDER[f.severity], f.code, f.path))


def has_errors(findings: list[Finding]) -> bool:
    return any(f.severity == "error" for f in findings)
