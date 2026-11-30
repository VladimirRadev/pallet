import hashlib
import json

from elfgen import make_elf
from fakesdp import VERSIONS, make_fake_sdp
from pallet.build import assemble
from pallet.oci import write_image
from pallet.sbom import make_sbom
from pallet.sdp import Sdp
from pallet.spec import ImageSpec


def build(tmp_path):
    make_fake_sdp(tmp_path / "sdp")
    sdp = Sdp.locate(tmp_path / "sdp")
    (tmp_path / "app").write_bytes(make_elf(needed=("libsocket.so.4",)))
    spec = ImageSpec.from_dict({"name": "local/demo", "tag": "1", "arch": "x86_64",
                                "config": {"entrypoint": ["/app"]}, "file": [{"src": "app", "dst": "/app"}]},
                               base_dir=tmp_path)
    layout = assemble(spec, sdp, "x86_64")
    info = write_image(layout, spec.config, spec.ref, tmp_path / "demo.tar")
    return make_sbom(layout, info, sdp), layout, info


def test_sdp_files_are_grouped_by_package_with_versions(tmp_path):
    doc, layout, info = build(tmp_path)
    pkgs = {p["name"]: p for p in doc["packages"]}
    assert pkgs["local/demo:1"]["versionInfo"] == info.manifest_digest
    assert pkgs["com.qnx.qnx800.target.net.base"]["versionInfo"] == VERSIONS["com.qnx.qnx800.target.net.base"]
    assert pkgs["com.qnx.qnx800.target.base"]["supplier"] == "Organization: BlackBerry QNX"
    assert "QNX SDP 8.0 (com.qnx.qnx800 8.0.0.00141T202311271501L)" in pkgs["local/demo:1"]["comment"]
    files = {f["fileName"]: f for f in doc["files"]}
    assert set(files) == {"./app", "./proc/boot/ldqnx-64.so.2", "./proc/boot/libc.so.6",
                          "./proc/boot/libgcc_s.so.1", "./proc/boot/libsocket.so.4"}
    want = hashlib.sha256(layout.by_path()["/proc/boot/libc.so.6"].source.read_bytes()).hexdigest()
    assert {"algorithm": "SHA256", "checksumValue": want} in files["./proc/boot/libc.so.6"]["checksums"]
    by_id = {f["SPDXID"]: f["fileName"] for f in doc["files"]}
    owners = {by_id[r["relatedSpdxElement"]]: r["spdxElementId"] for r in doc["relationships"]
              if r["relatedSpdxElement"] in by_id}
    assert owners["./app"] == "SPDXRef-Image"
    assert owners["./proc/boot/libsocket.so.4"] == "SPDXRef-Package-com.qnx.qnx800.target.net.base"


def test_every_relationship_points_at_a_defined_element(tmp_path):
    doc, _, _ = build(tmp_path)
    ids = {"SPDXRef-DOCUMENT"} | {p["SPDXID"] for p in doc["packages"]} | {f["SPDXID"] for f in doc["files"]}
    for r in doc["relationships"]:
        assert r["spdxElementId"] in ids and r["relatedSpdxElement"] in ids
    assert len(ids) == 1 + len(doc["packages"]) + len(doc["files"])  # SPDX ids are unique


def test_sbom_is_reproducible(tmp_path):
    a, _, _ = build(tmp_path / "a")
    b, _, _ = build(tmp_path / "b")
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_packages_that_contain_files_are_not_marked_unanalysed(tmp_path):
    # SPDX 2.3: a package with filesAnalyzed false must not have files (CONTAINS relationships to files)
    doc, _, _ = build(tmp_path)
    containers = {r["spdxElementId"] for r in doc["relationships"] if r["relationshipType"] == "CONTAINS"}
    for p in doc["packages"]:
        if p["SPDXID"] in containers:
            assert p.get("filesAnalyzed", True) is not False, p["SPDXID"]
