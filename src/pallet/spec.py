"""The Palletfile: a small TOML file that describes one QNX container image.

Example::

    name = "local/hello"          # image name used by `qcmctl image import -n`
    tag = "v1"
    arch = ["x86_64", "aarch64le"] # {arch} in a src path selects the per-CPU build

    [config]                       # becomes the OCI image config
    entrypoint = ["/app/hello"]
    user = "1000:1000"
    env = { GREETING = "hi" }

    [[file]]                       # files from your build, copied into the image
    src = "{arch}/hello"
    dst = "/app/hello"

    [[sdp]]                        # extra files taken from $QNX_TARGET/<arch>
    path = "usr/bin/toybox"
    dst = "/system/bin/toybox"

    [[symlink]]
    path = "/system/bin/ls"
    target = "toybox"

    [run]                          # how `pallet run` starts it on the target
    network = "none"               # none | host | pod
    mounts = { "/dev/socket" = "/dev/socket" }

Shared libraries and the program interpreter are not listed: ``pallet build``
finds them from the ELF headers (see build.py).
"""

from __future__ import annotations

import posixpath
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .sdp import ARCHES

# qnx.network_namespace values from the QNX Containers pod configuration appendix.
NETWORK_MODES = {"pod": 0, "host": 2, "none": 4}

_NAME_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*")
_TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")


class SpecError(ValueError):
    """The Palletfile is invalid, or a file it names does not exist."""


@dataclass(frozen=True)
class FileSpec:
    src: str
    dst: str
    mode: int | None = None
    uid: int | None = None
    gid: int | None = None


@dataclass(frozen=True)
class SdpFileSpec:
    path: str
    dst: str
    mode: int | None = None
    uid: int | None = None
    gid: int | None = None


@dataclass(frozen=True)
class SymlinkSpec:
    path: str
    target: str


@dataclass(frozen=True)
class ImageConfig:
    entrypoint: list[str] = field(default_factory=list)
    cmd: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    user: str = ""
    workdir: str = ""
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RunSpec:
    network: str = "none"
    mounts: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ImageSpec:
    name: str
    tag: str
    arches: list[str]
    config: ImageConfig
    files: list[FileSpec]
    sdp: list[SdpFileSpec]
    symlinks: list[SymlinkSpec]
    run: RunSpec
    base_dir: Path

    @property
    def ref(self) -> str:
        return f"{self.name}:{self.tag}"

    @classmethod
    def from_dict(cls, data: dict, base_dir: str | Path) -> "ImageSpec":
        _keys(data, "Palletfile", {"name", "tag", "arch", "config", "file", "sdp", "symlink", "run"})
        name = _str(data, "name", "Palletfile", required=True)
        if not _NAME_RE.fullmatch(name):
            raise SpecError(f"name {name!r} is not a valid image name (lower case, e.g. 'local/hello')")
        tag = _str(data, "tag", "Palletfile") or "latest"
        if not _TAG_RE.fullmatch(tag):
            raise SpecError(f"tag {tag!r} is not a valid image tag")

        arch = data.get("arch", "x86_64")
        arches = [arch] if isinstance(arch, str) else arch
        if not isinstance(arches, list) or not arches:
            raise SpecError("arch must be a string or a non-empty list")
        for a in arches:
            if a not in ARCHES:
                raise SpecError(f"arch {a!r} is not a QNX 8.0 target; use one of {', '.join(ARCHES)}")

        c = data.get("config", {})
        _keys(c, "[config]", {"entrypoint", "cmd", "env", "user", "workdir", "labels"})
        config = ImageConfig(
            entrypoint=_strlist(c, "entrypoint", "[config]"),
            cmd=_strlist(c, "cmd", "[config]"),
            env=_strmap(c, "env", "[config]"),
            user=str(c.get("user", "")),
            workdir=_str(c, "workdir", "[config]"),
            labels=_strmap(c, "labels", "[config]"),
        )

        files = []
        for i, f in enumerate(_tables(data, "file")):
            where = f"file[{i}]"
            _keys(f, where, {"src", "dst", "mode", "owner"})
            files.append(FileSpec(_str(f, "src", where, required=True), _dst(f, "dst", where),
                                  _mode(f, where), *_owner(f, where)))
        sdp = []
        for i, f in enumerate(_tables(data, "sdp")):
            where = f"sdp[{i}]"
            _keys(f, where, {"path", "dst", "mode", "owner"})
            path = _str(f, "path", where, required=True).lstrip("/")
            dst = _dst(f, "dst", where) if "dst" in f else _dst({"dst": "/" + path}, "dst", where)
            sdp.append(SdpFileSpec(path, dst, _mode(f, where), *_owner(f, where)))
        symlinks = []
        for i, s in enumerate(_tables(data, "symlink")):
            where = f"symlink[{i}]"
            _keys(s, where, {"path", "target"})
            symlinks.append(SymlinkSpec(_dst(s, "path", where), _str(s, "target", where, required=True)))

        r = data.get("run", {})
        _keys(r, "[run]", {"network", "mounts"})
        network = _str(r, "network", "[run]") or "none"
        if network not in NETWORK_MODES:
            raise SpecError(f"[run] network must be one of {', '.join(NETWORK_MODES)}, not {network!r}")
        mounts = _strmap(r, "mounts", "[run]")
        for p in mounts:
            _dst({"mounts": p}, "mounts", "[run]")

        return cls(name, tag, list(arches), config, files, sdp, symlinks, RunSpec(network, mounts), Path(base_dir))


def load_spec(path: str | Path) -> ImageSpec:
    """Read a Palletfile; relative ``src`` paths are relative to its directory."""
    path = Path(path).absolute()
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except OSError as e:
        raise SpecError(f"cannot read {path}: {e.strerror}") from None
    except tomllib.TOMLDecodeError as e:
        raise SpecError(f"{path}: {e}") from None
    return ImageSpec.from_dict(data, base_dir=path.parent)


# ----------------------------------------------------------------- validation
def _keys(d: object, where: str, allowed: set[str]) -> None:
    if not isinstance(d, dict):
        raise SpecError(f"{where} must be a table")
    extra = sorted(set(d) - allowed)
    if extra:
        raise SpecError(f"{where}: unknown key {extra[0]!r} (allowed: {', '.join(sorted(allowed))})")


def _str(d: dict, key: str, where: str, required: bool = False) -> str:
    if key not in d:
        if required:
            raise SpecError(f"{where}: '{key}' is required")
        return ""
    if not isinstance(d[key], str):
        raise SpecError(f"{where}: '{key}' must be a string")
    return d[key]


def _strlist(d: dict, key: str, where: str) -> list[str]:
    v = d.get(key, [])
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise SpecError(f"{where}: '{key}' must be a list of strings")
    return list(v)


def _strmap(d: dict, key: str, where: str) -> dict[str, str]:
    v = d.get(key, {})
    if not isinstance(v, dict) or not all(isinstance(x, str) for x in v.values()):
        raise SpecError(f"{where}: '{key}' must be a table of strings")
    return dict(v)


def _tables(data: dict, key: str) -> list[dict]:
    v = data.get(key, [])
    if not isinstance(v, list):
        raise SpecError(f"'{key}' must be an array of tables ([[{key}]])")
    return v


def _dst(d: dict, key: str, where: str) -> str:
    """An absolute, normalised path inside the image; never '/' and never escaping it."""
    p = _str(d, key, where, required=True)
    if not p.startswith("/") or p == "/" or posixpath.normpath(p) != p or p.startswith("//"):
        raise SpecError(f"{where}: {key} {p!r} must be an absolute, normalised path below / (no '..')")
    return p


def _mode(d: dict, where: str) -> int | None:
    if "mode" not in d:
        return None
    m = d["mode"]
    try:
        m = int(m, 8) if isinstance(m, str) else m
    except ValueError:
        m = None
    if not isinstance(m, int) or not 0 <= m <= 0o7777:
        raise SpecError(f"{where}: mode must be an octal string such as \"0755\"")
    return m


def _owner(d: dict, where: str) -> tuple[int | None, int | None]:
    if "owner" not in d:
        return None, None
    m = re.fullmatch(r"(\d+):(\d+)", str(d["owner"]))
    if not m:
        raise SpecError(f"{where}: owner must be 'uid:gid' with numbers, e.g. \"1000:1000\"")
    return int(m.group(1)), int(m.group(2))
