import pytest

from elfgen import make_elf
from fakesdp import make_fake_sdp
from pallet.build import assemble
from pallet.check import check, has_errors, parse_user
from pallet.sdp import Sdp
from pallet.spec import ImageSpec, RunSpec


@pytest.fixture()
def sdp(tmp_path):
    make_fake_sdp(tmp_path / "sdp")
    return Sdp.locate(tmp_path / "sdp")


def layout(tmp_path, sdp, files, **cfg):
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    spec = ImageSpec.from_dict({
        "name": "local/t", "arch": "x86_64",
        "config": {"entrypoint": ["/app/app"], "user": "1000:1000", **cfg},
        "file": [{"src": n, "dst": f"/app/{n}"} for n in files],
    }, base_dir=tmp_path)
    return assemble(spec, sdp, "x86_64"), spec


def codes(findings):
    return sorted({f.code for f in findings})


def test_clean_image_has_no_findings(tmp_path, sdp):
    lay, spec = layout(tmp_path, sdp, {"app": make_elf()})
    assert check(lay, "1000:1000", ["/app/app"], RunSpec()) == []


def test_missing_library_and_interpreter_are_errors(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf(interpreter="/lib/ld-other.so", needed=("libnothere.so.3",))})
    found = check(lay, "1000:1000", ["/app/app"])
    assert codes(found) == ["PAL-E001", "PAL-E002"]
    assert "libnothere.so.3" in str(found[0]) and has_errors(found)


def test_wrong_arch(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf(), "arm.so": make_elf("aarch64le", interpreter=None, needed=())})
    found = check(lay, "1000:1000", ["/app/app"])
    assert [f.path for f in found if f.code == "PAL-E003"] == ["/app/arm.so"]


@pytest.mark.parametrize("argv, path", [([], "/"), (["/app/nope"], "/app/nope")])
def test_entrypoint_must_exist(tmp_path, sdp, argv, path):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf()})
    assert [(f.code, f.path) for f in check(lay, "1000:1000", argv)] == [("PAL-E004", path)]


def test_files_the_user_cannot_execute(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf()})
    lay.by_path()["/app/app"].mode = 0o750
    lay.by_path()["/proc/boot"].mode = 0o700
    found = check(lay, "1000:1000", ["/app/app"])
    assert [(f.code, f.path) for f in found] == [("PAL-E005", "/app/app"), ("PAL-E005", "/proc/boot")]
    assert check(lay, "0:0", ["/app/app"])[0].code == "PAL-W101"  # root is not blocked by modes


def test_group_permission_counts(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf()})
    e = lay.by_path()["/app/app"]
    e.mode, e.gid = 0o750, 1000
    assert check(lay, "1000:1000", ["/app/app"]) == []


@pytest.mark.parametrize("user, message", [("", "container creation fails"), ("0:0", "runs as root"), ("root", "runs as root")])
def test_root_user_warnings(tmp_path, sdp, user, message):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf()})
    found = check(lay, user, ["/app/app"])
    assert codes(found) == ["PAL-W101"] and message in found[0].message


def test_setuid_privileged_fork_and_debug(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {
        "app": make_elf(imports=("fork", "printf"), debug_bytes=64),
        "shutdown": make_elf(imports=("sysmgr_reboot",)),
    })
    lay.by_path()["/app/app"].mode = 0o4755
    found = check(lay, "1000:1000", ["/app/app"], RunSpec(network="none"))
    assert codes(found) == ["PAL-I201", "PAL-W102", "PAL-W103", "PAL-W104"]
    assert [f.severity for f in found] == ["warning", "warning", "warning", "info"]
    # fork only matters when the pod has a network jail
    assert "PAL-W104" not in codes(check(lay, "1000:1000", ["/app/app"], RunSpec(network="host")))


def test_socket_users_need_dev_socket_mounted(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf(imports=("socket", "connect"))})
    assert codes(check(lay, "1000:1000", ["/app/app"], RunSpec(network="pod"))) == ["PAL-W105"]
    mounted = RunSpec(network="pod", mounts={"/dev/socket": "/dev/socket"})
    assert check(lay, "1000:1000", ["/app/app"], mounted) == []
    assert check(lay, "1000:1000", ["/app/app"]) == []  # no run settings: rule skipped


def test_findings_link_to_the_qnx_guide(tmp_path, sdp):
    lay, _ = layout(tmp_path, sdp, {"app": make_elf(imports=("fork",))})
    f = check(lay, "1000:1000", ["/app/app"])[0]
    assert f.doc.endswith("appendix_caveats.html") and f.doc.startswith("https://www.qnx.com/")


@pytest.mark.parametrize("user, want", [("1000:1000", (1000, 1000)), ("7", (7, None)), ("qnxuser", (None, None))])
def test_parse_user(user, want):
    assert parse_user(user) == want


def test_symlinked_library_directory_is_followed():
    # reviewer's case: /usr/lib -> /proc/boot made the interpreter look missing (false PAL-E002)
    from pallet.build import Entry, Layout
    from pallet.elf import ElfInfo
    app = ElfInfo("x86_64", "dyn", "/usr/lib/ldqnx-64.so.2", ("libc.so.6",), None, (), frozenset(), 0)
    lib = ElfInfo("x86_64", "dyn", None, (), "libc.so.6", (), frozenset(), 0)
    ents = [Entry("/app", "dir"), Entry("/app/x", "file"), Entry("/proc", "dir"), Entry("/proc/boot", "dir"),
            Entry("/proc/boot/ldqnx-64.so.2", "file"), Entry("/proc/boot/libc.so.6", "file"),
            Entry("/usr", "dir"), Entry("/usr/lib", "symlink", 0o777, link="/proc/boot")]
    lay = Layout("x86_64", ents, {"/app/x": app, "/proc/boot/libc.so.6": lib, "/proc/boot/ldqnx-64.so.2": lib},
                 env={"LD_LIBRARY_PATH": "/usr/lib"})
    assert check(lay, "1000:1000", ["/app/x"]) == []


def test_libraries_in_proc_boot_need_ld_library_path(tmp_path, sdp):
    # an image (e.g. from docker save) that relies on the target's default library path
    lay, _ = layout(tmp_path, sdp, {"app": make_elf()})
    lay.env = {}
    found = check(lay, "1000:1000", ["/app/app"])
    assert {f.code for f in found} == {"PAL-E001"}
    assert "set LD_LIBRARY_PATH=/proc/boot" in found[0].message
