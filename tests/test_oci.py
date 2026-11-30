import io
import json
import tarfile

import pytest

from elfgen import make_elf
from fakesdp import make_fake_sdp
from pallet.build import assemble
from pallet.oci import ImageError, read_image, split_ref, write_image
from pallet.sdp import Sdp
from pallet.spec import ImageSpec


@pytest.fixture()
def layout_and_spec(tmp_path):
    make_fake_sdp(tmp_path / "sdp")
    sdp = Sdp.locate(tmp_path / "sdp")
    (tmp_path / "app").write_bytes(make_elf(needed=("libsocket.so.4",)))
    (tmp_path / "motd").write_text("hello\n")
    spec = ImageSpec.from_dict({
        "name": "local/demo", "tag": "1.0", "arch": "x86_64",
        "config": {"entrypoint": ["/app/app"], "cmd": ["-v"], "user": "1000:1000", "env": {"A": "1"}},
        "file": [{"src": "app", "dst": "/app/app"}, {"src": "motd", "dst": "/etc/motd", "owner": "1000:1000"}],
    }, base_dir=tmp_path)
    return assemble(spec, sdp, "x86_64"), spec


def test_round_trip_keeps_files_owners_links_and_config(tmp_path, layout_and_spec):
    layout, spec = layout_and_spec
    info = write_image(layout, spec.config, spec.ref, tmp_path / "out" / "demo.oci.tar")
    img = read_image(info.path)
    assert img.ref == "local/demo:1.0" and img.manifest_digest == info.manifest_digest
    got = {e.path: (e.kind, e.mode, e.uid, e.gid, e.link, e.size) for e in img.layout.entries}
    want = {e.path: (e.kind, e.mode, e.uid, e.gid, e.link, e.size) for e in layout.entries}
    assert got == want
    assert img.layout.arch == "x86_64"
    assert img.layout.elf["/proc/boot/libsocket.so.4"].soname == "libsocket.so.4"
    assert img.user == "1000:1000" and img.argv == ["/app/app", "-v"]
    assert img.layout.env == {"LD_LIBRARY_PATH": "/proc/boot", "A": "1"}
    assert img.config["architecture"] == "amd64" and img.config["os"] == "linux"


def test_output_is_reproducible(tmp_path, layout_and_spec, monkeypatch):
    layout, spec = layout_and_spec
    a = write_image(layout, spec.config, spec.ref, tmp_path / "a.tar").path.read_bytes()
    (tmp_path / "motd").touch()  # a newer mtime on the host must not leak into the image
    b = write_image(layout, spec.config, spec.ref, tmp_path / "b.tar").path.read_bytes()
    assert a == b
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    c = write_image(layout, spec.config, spec.ref, tmp_path / "c.tar")
    assert c.path.read_bytes() != a
    assert read_image(c.path).config["created"] == "2023-11-14T22:13:20Z"


def test_layer_paths_are_relative_and_parents_come_first(tmp_path, layout_and_spec):
    layout, spec = layout_and_spec
    info = write_image(layout, spec.config, spec.ref, tmp_path / "x.tar")
    with tarfile.open(info.path) as tf:
        layer = tf.extractfile(f"blobs/sha256/{info.layer_digest[7:]}").read()
    import gzip
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(layer))) as lt:
        names = [m.name.rstrip("/") for m in lt.getmembers()]
    assert all(not n.startswith("/") for n in names)
    for i, n in enumerate(names):
        parent = n.rpartition("/")[0]
        assert not parent or parent in names[:i]


def test_tampered_blob_is_rejected(tmp_path, layout_and_spec):
    layout, spec = layout_and_spec
    info = write_image(layout, spec.config, spec.ref, tmp_path / "x.tar")
    bad = tmp_path / "bad.tar"
    with tarfile.open(info.path) as src, tarfile.open(bad, "w") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read() if m.isfile() else None
            if m.name == f"blobs/sha256/{info.config_digest[7:]}":
                data = data.replace(b"1000:1000", b"0000:0000")
            dst.addfile(m, io.BytesIO(data) if data is not None else None)
    with pytest.raises(ImageError, match=info.config_digest):
        read_image(bad)


def _layer(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def test_reads_legacy_docker_save_with_whiteouts(tmp_path):
    base = _layer([("./bin/sh", make_elf()), ("./etc/old", b"x")])
    top = _layer([("etc/.wh.old", b""), ("hello", b"hi")])
    cfg = json.dumps({"architecture": "arm64", "os": "linux", "config": {"User": "0"}}).encode()
    path = tmp_path / "legacy.tar"
    with tarfile.open(path, "w") as tf:
        for name, data in [("1/layer.tar", base), ("2/layer.tar", top), ("cfg.json", cfg),
                           ("manifest.json", json.dumps([{"Config": "cfg.json", "RepoTags": ["qnx-base:800"],
                                                          "Layers": ["1/layer.tar", "2/layer.tar"]}]).encode())]:
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    img = read_image(path)
    paths = img.layout.by_path()
    assert img.ref == "qnx-base:800" and img.layout.arch == "aarch64le"
    assert "/etc/old" not in paths and "/hello" in paths
    assert img.layout.elf["/bin/sh"].machine == "x86_64"


def test_not_an_image(tmp_path):
    (tmp_path / "x.tar").write_bytes(b"nope")
    with pytest.raises(ImageError, match="not a readable tar"):
        read_image(tmp_path / "x.tar")


@pytest.mark.parametrize("ref, want", [
    ("local/hello:v1", ("local/hello", "v1")),
    ("local/hello", ("local/hello", "latest")),
    ("localhost:5000/hello", ("localhost:5000/hello", "latest")),
    ("localhost:5000/hello:2", ("localhost:5000/hello", "2")),
])
def test_split_ref(ref, want):
    assert split_ref(ref) == want


def test_layer_digest_is_pinned_across_python_versions(tmp_path):
    # Python 3.11/3.12 write gzip OS byte 3, 3.13 writes 255; Pallet forces 255 so the digest never moves.
    from pallet.build import Entry, Layout
    from pallet.spec import ImageConfig
    (tmp_path / "f").write_bytes(b"pallet\n")
    lay = Layout("x86_64", [Entry("/app", "dir"), Entry("/app/f", "file", 0o644, source=tmp_path / "f", size=7)])
    info = write_image(lay, ImageConfig(entrypoint=["/app/f"]), "local/pin:1", tmp_path / "x.tar")
    assert info.layer_digest == "sha256:58fc61e6449bd9ea5e1290fbd5ad0d8368bb29b9bda5a53cea3f603d8a6dbe31"


def test_reads_docker_save_with_a_nested_platform_index(tmp_path):
    # docker save with the containerd image store: index.json -> index (per platform + attestation) -> manifest
    import gzip
    import hashlib
    from pallet.oci import MT_CONFIG, MT_INDEX, MT_LAYER, MT_MANIFEST
    blobs = {}

    def put(data):
        d = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[d] = data
        return {"digest": d, "size": len(data)}

    mans = [{"mediaType": MT_MANIFEST, **put(b'{"schemaVersion":2}'),  # attestation: must never be chosen
             "platform": {"architecture": "unknown", "os": "unknown"}}]
    for oci_arch, machine in (("arm64", "aarch64le"), ("amd64", "x86_64")):
        layer = gzip.compress(_layer([("app", make_elf(machine))]))
        cfg = json.dumps({"architecture": oci_arch, "os": "linux", "config": {"User": "1000"}}).encode()
        man = json.dumps({"schemaVersion": 2, "mediaType": MT_MANIFEST, "config": {"mediaType": MT_CONFIG, **put(cfg)},
                          "layers": [{"mediaType": MT_LAYER, **put(layer)}]}).encode()
        mans.append({"mediaType": MT_MANIFEST, **put(man), "platform": {"architecture": oci_arch, "os": "linux"}})
    nested = json.dumps({"schemaVersion": 2, "mediaType": MT_INDEX, "manifests": mans}).encode()
    index = json.dumps({"schemaVersion": 2, "mediaType": MT_INDEX, "manifests": [
        {"mediaType": MT_INDEX, **put(nested), "annotations": {"io.containerd.image.name": "docker.io/library/app:v0"}}]})
    path = tmp_path / "containerd.tar"
    with tarfile.open(path, "w") as tf:
        files = {"index.json": index.encode(), "oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}
        files.update({f"blobs/sha256/{d[7:]}": b for d, b in blobs.items()})
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    x86 = read_image(path, arch="x86_64")
    assert x86.ref == "docker.io/library/app:v0" and x86.layout.arch == "x86_64"
    assert x86.layout.elf["/app"].machine == "x86_64"
    assert read_image(path).layout.arch == "aarch64le"  # no arch asked: the first real platform
    with pytest.raises(ImageError, match="riscv"):
        read_image(path, arch="riscv64")
