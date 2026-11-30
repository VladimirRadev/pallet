"""Write and read OCI image tarballs for QNX containers, without Docker.

``qcmctl image import`` on the QNX target takes an OCI image-layout tarball
(the format ``docker save`` writes). Pallet writes one directly:

    oci-layout                    {"imageLayoutVersion": "1.0.0"}
    index.json                    points at the manifest, carries the name:tag
    manifest.json                 the same image in Docker's `docker load` format
    blobs/sha256/<manifest>       one gzip layer + the image config
    blobs/sha256/<config>
    blobs/sha256/<layer>

The output is reproducible: the same inputs give the same bytes, because
every timestamp is SOURCE_DATE_EPOCH (default 0), owners come from the
Palletfile instead of the build machine, entries are sorted, and JSON is
written with sorted keys.

The reader verifies every blob digest and rebuilds a Layout from the layers,
so ``pallet check`` and ``pallet inspect`` also work on images built by
Docker as described in the QNX Containers user guide.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import posixpath
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .build import Entry, Layout
from .elf import ElfError, is_elf, parse_elf
from .spec import ImageConfig

MT_INDEX = "application/vnd.oci.image.index.v1+json"
MT_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
MT_CONFIG = "application/vnd.oci.image.config.v1+json"
MT_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
MT_INDEXES = (MT_INDEX, "application/vnd.docker.distribution.manifest.list.v2+json")

# QNX arch -> OCI (architecture, variant). The OS field stays "linux": the QNX
# Containers guide builds images with `docker --platform linux/<arch>` because
# Docker has no "qnx" OS, and qcmgr accepts that value.
OCI_ARCH = {"x86_64": ("amd64", None), "aarch64le": ("arm64", "v8")}
OCI_OS = "linux"
LABEL_ARCH = "dev.pallet.qnx.arch"


class ImageError(ValueError):
    """The tarball is not a readable OCI image, or a blob does not match its digest."""


@dataclass(frozen=True)
class ImageInfo:
    path: Path
    ref: str
    manifest_digest: str
    config_digest: str
    layer_digest: str
    size: int


@dataclass
class Image:
    ref: str | None
    manifest_digest: str
    config: dict
    layout: Layout

    @property
    def user(self) -> str:
        return self.config.get("config", {}).get("User", "")

    @property
    def argv(self) -> list[str]:
        c = self.config.get("config", {})
        return (c.get("Entrypoint") or []) + (c.get("Cmd") or [])


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def _desc(media_type: str, data: bytes) -> dict:
    return {"mediaType": media_type, "digest": _sha(data), "size": len(data)}


def source_date_epoch() -> int:
    return int(os.environ.get("SOURCE_DATE_EPOCH", "0"))


def split_ref(ref: str) -> tuple[str, str]:
    """'local/hello:v1' -> ('local/hello', 'v1'); a port in the registry is not a tag."""
    name, sep, tag = ref.rpartition(":")
    if not sep or "/" in tag:
        return ref, "latest"
    return name, tag


def layer_tar(layout: Layout, mtime: int) -> bytes:
    """The uncompressed filesystem layer; parents sort before children."""
    buf = io.BytesIO()
    # shortcut: the layer is built in memory; QNX container images are a few MB. Stream to disk if they grow.
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for e in layout.entries:
            ti = tarfile.TarInfo(e.path.lstrip("/"))
            ti.mode, ti.uid, ti.gid, ti.mtime = e.mode, e.uid, e.gid, mtime
            ti.uname = ti.gname = ""
            if e.kind == "dir":
                ti.type = tarfile.DIRTYPE
                tf.addfile(ti)
            elif e.kind == "symlink":
                ti.type, ti.linkname = tarfile.SYMTYPE, e.link
                tf.addfile(ti)
            else:
                data = e.source.read_bytes()
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def image_config(layout: Layout, config: ImageConfig, diff_id: str, created: str) -> dict:
    arch, variant = OCI_ARCH[layout.arch]
    c: dict = {}
    if config.entrypoint:
        c["Entrypoint"] = config.entrypoint
    if config.cmd:
        c["Cmd"] = config.cmd
    if layout.env:  # the image environment, including the LD_LIBRARY_PATH build.image_env() sets
        c["Env"] = [f"{k}={v}" for k, v in layout.env.items()]
    if config.user:
        c["User"] = config.user
    if config.workdir:
        c["WorkingDir"] = config.workdir
    c["Labels"] = {**config.labels, LABEL_ARCH: layout.arch}
    doc = {
        "architecture": arch,
        "os": OCI_OS,
        "config": c,
        "created": created,
        "rootfs": {"type": "layers", "diff_ids": [diff_id]},
        "history": [{"created": created, "created_by": f"pallet {__version__}"}],
    }
    if variant:
        doc["variant"] = variant
    return doc


def write_image(layout: Layout, config: ImageConfig, ref: str, out: str | Path) -> ImageInfo:
    """Write ``layout`` as an OCI image tarball named ``ref`` (name:tag) to ``out``."""
    out = Path(out)
    mtime = source_date_epoch()
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime))
    layer = layer_tar(layout, mtime)
    gz = bytearray(gzip.compress(layer, compresslevel=9, mtime=mtime))
    gz[9] = 0xFF  # gzip header OS byte: 3 on Python 3.11/3.12, 255 on 3.13; fixed so digests match
    gz = bytes(gz)
    cfg = _json(image_config(layout, config, _sha(layer), created))
    manifest = _json({"schemaVersion": 2, "mediaType": MT_MANIFEST,
                      "config": _desc(MT_CONFIG, cfg), "layers": [_desc(MT_LAYER, gz)]})
    name, tag = split_ref(ref)
    index = _json({"schemaVersion": 2, "mediaType": MT_INDEX, "manifests": [{
        **_desc(MT_MANIFEST, manifest),
        "annotations": {"io.containerd.image.name": f"{name}:{tag}", "org.opencontainers.image.ref.name": tag},
    }]})
    blobs = {_sha(b)[7:]: b for b in (manifest, cfg, gz)}
    docker = _json([{"Config": f"blobs/sha256/{_sha(cfg)[7:]}", "RepoTags": [f"{name}:{tag}"],
                     "Layers": [f"blobs/sha256/{_sha(gz)[7:]}"]}])

    members = [("blobs", None), ("blobs/sha256", None)]
    members += [(f"blobs/sha256/{h}", blobs[h]) for h in sorted(blobs)]
    members += [("index.json", index), ("manifest.json", docker), ("oci-layout", b'{"imageLayoutVersion":"1.0.0"}')]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    with tarfile.open(tmp, "w", format=tarfile.PAX_FORMAT) as tf:
        for name_, data in members:
            ti = tarfile.TarInfo(name_)
            ti.mtime, ti.uname, ti.gname = mtime, "", ""
            if data is None:
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
            else:
                ti.mode, ti.size = 0o644, len(data)
                tf.addfile(ti, io.BytesIO(data))
    tmp.replace(out)
    return ImageInfo(out, f"{name}:{tag}", _sha(manifest), _sha(cfg), _sha(gz), out.stat().st_size)


# --------------------------------------------------------------------- reader
def _pick(manifests: list[dict], arch: str | None, path) -> dict:
    """The descriptor for ``arch`` (QNX name), or the first real platform; attestations are skipped."""
    want = OCI_ARCH[arch][0] if arch in OCI_ARCH else arch
    for d in manifests:
        plat = d.get("platform", {})
        if plat.get("architecture") == "unknown":  # docker's attestation manifests
            continue
        if want is None or plat.get("architecture", want) == want:
            return d
    raise ImageError(f"{path}: no image for {arch or 'any platform'} in the index")


def read_image(path: str | Path, arch: str | None = None) -> Image:
    """Read an OCI (or `docker save`) tarball, verifying every blob it uses. ``arch`` picks the
    platform when the tarball holds several (newer `docker save` nests a per-platform index)."""
    try:
        tf = tarfile.open(path)
    except (OSError, tarfile.TarError) as e:
        raise ImageError(f"{path}: not a readable tar file ({e})") from None
    with tf:
        names = {m.name.removeprefix("./"): m for m in tf.getmembers() if m.isfile()}

        def read(name: str) -> bytes:
            m = names.get(name)
            if m is None:
                raise ImageError(f"{path}: {name} is missing")
            return tf.extractfile(m).read()

        def blob(digest: str) -> bytes:
            algo, _, hexd = digest.partition(":")
            data = read(f"blobs/{algo}/{hexd}")
            if algo != "sha256" or _sha(data) != digest:
                raise ImageError(f"{path}: blob {digest} does not match its digest")
            return data

        ref = None
        if "index.json" in names:
            desc = _pick(json.loads(read("index.json"))["manifests"], arch, path)
            for _ in range(4):  # follow nested indexes; the image name sits on the outermost descriptor
                ann = desc.get("annotations", {})
                ref = ref or ann.get("io.containerd.image.name") or ann.get("org.opencontainers.image.ref.name")
                if desc.get("mediaType") not in MT_INDEXES:
                    break
                desc = _pick(json.loads(blob(desc["digest"]))["manifests"], arch, path)
            manifest_digest = desc["digest"]
            manifest = json.loads(blob(manifest_digest))
            config = json.loads(blob(manifest["config"]["digest"]))
            layers = [blob(layer["digest"]) for layer in manifest["layers"]]
        elif "manifest.json" in names:  # legacy `docker save` (Docker < 25)
            legacy = json.loads(read("manifest.json"))[0]
            ref = (legacy.get("RepoTags") or [None])[0]
            raw = read(legacy["Config"])
            manifest_digest, config = _sha(raw), json.loads(raw)
            layers = [read(p) for p in legacy["Layers"]]
        else:
            raise ImageError(f"{path}: neither index.json nor manifest.json found; not an image tarball")

    entries: dict[str, Entry] = {}
    contents: dict[str, bytes] = {}
    for layer in layers:
        if layer[:2] == b"\x1f\x8b":
            layer = gzip.decompress(layer)
        with tarfile.open(fileobj=io.BytesIO(layer)) as lt:
            for m in lt.getmembers():
                p = posixpath.normpath("/" + m.name.removeprefix("./"))
                base = posixpath.basename(p)
                if base.startswith(".wh."):  # whiteout: a later layer deletes a path
                    d = posixpath.dirname(p)
                    gone = d if base == ".wh..wh..opq" else posixpath.join(d, base[4:])
                    for k in [k for k in entries if k.startswith(gone + "/") or (k == gone and base != ".wh..wh..opq")]:
                        entries.pop(k)
                        contents.pop(k, None)
                    continue
                if p == "/":
                    continue
                e = Entry(p, "file", m.mode, m.uid, m.gid)
                if m.isdir():
                    e.kind = "dir"
                elif m.issym():
                    e.kind, e.link = "symlink", m.linkname
                elif m.islnk():  # hard link: same bytes as an earlier member
                    target = posixpath.normpath("/" + m.linkname.removeprefix("./"))
                    contents[p] = contents.get(target, b"")
                elif m.isfile():
                    contents[p] = lt.extractfile(m).read()
                else:
                    continue  # device nodes and FIFOs are not used by QNX images
                e.size = len(contents.get(p, b""))
                entries[p] = e

    elf = {}
    for p, data in contents.items():
        if is_elf(data):
            try:
                elf[p] = parse_elf(data)
            except ElfError:
                pass  # a damaged ELF is kept as a plain file
    arch = config.get("config", {}).get("Labels", {}).get(LABEL_ARCH)
    if arch is None:
        arch = {v[0]: k for k, v in OCI_ARCH.items()}.get(config.get("architecture"), config.get("architecture", "?"))
    env = dict(kv.split("=", 1) for kv in config.get("config", {}).get("Env", []) if "=" in kv)
    layout = Layout(arch, [entries[p] for p in sorted(entries)], elf, [], env)
    return Image(ref, manifest_digest, config, layout)
