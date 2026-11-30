import pytest

from fakesdp import VERSIONS, make_fake_sdp
from pallet.sdp import Sdp, SdpError


@pytest.fixture()
def sdp(tmp_path):
    make_fake_sdp(tmp_path)
    return Sdp.locate(tmp_path)


def test_locate_accepts_sdp_root_or_qnx_target(tmp_path):
    target = make_fake_sdp(tmp_path)
    assert Sdp.locate(tmp_path).target == target
    assert Sdp.locate(target).target == target


def test_locate_uses_environment(tmp_path, monkeypatch):
    target = make_fake_sdp(tmp_path)
    monkeypatch.setenv("QNX_TARGET", str(target))
    assert Sdp.locate().root == tmp_path


def test_locate_reports_missing_sdp(tmp_path, monkeypatch):
    monkeypatch.delenv("QNX_TARGET", raising=False)
    with pytest.raises(SdpError, match="QNX SDP"):
        Sdp.locate(tmp_path / "nope")


def test_version_and_arches(sdp):
    assert sdp.nto_version == "8.0"
    assert sdp.arches() == ["aarch64le", "x86_64"]


def test_find_library_searches_standard_dirs_per_arch(sdp):
    assert sdp.find_library("x86_64", "libc.so.6") == sdp.target / "x86_64" / "lib" / "libc.so.6"
    assert sdp.find_library("x86_64", "libz.so.2") == sdp.target / "x86_64" / "usr" / "lib" / "libz.so.2"
    assert sdp.find_library("aarch64le", "libc.so.6") == sdp.target / "aarch64le" / "lib" / "libc.so.6"
    assert sdp.find_library("x86_64", "libmissing.so.1") is None


def test_target_file_maps_absolute_target_paths(sdp):
    assert sdp.target_file("x86_64", "/usr/lib/ldqnx-64.so.2") == sdp.target / "x86_64" / "usr" / "lib" / "ldqnx-64.so.2"
    assert sdp.target_file("x86_64", "/does/not/exist") is None


def test_package_attribution_comes_from_assets_lists(sdp):
    ref = sdp.package_of(sdp.target / "x86_64" / "lib" / "libsocket.so.4")
    assert ref.id == "com.qnx.qnx800.target.net.base"
    assert ref.version == VERSIONS["com.qnx.qnx800.target.net.base"]
    assert sdp.package_of(sdp.root / "unrelated.txt") is None


def test_baseline_is_reported(sdp):
    assert sdp.baseline() == "com.qnx.qnx800 8.0.0.00141T202311271501L"


def test_unknown_arch_is_rejected(sdp):
    with pytest.raises(SdpError, match="architecture"):
        sdp.find_library("riscv64", "libc.so.6")


@pytest.mark.parametrize("name", ["../lib/libc.so.6", "/lib/libc.so.6", "dll/libc.so.6"])
def test_library_names_with_a_slash_are_not_looked_up(sdp, name):
    # DT_NEEDED values with "/" are paths, not names to search for; they must not escape the SDP lib dirs
    assert sdp.find_library("x86_64", name) is None
