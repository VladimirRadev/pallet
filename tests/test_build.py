import pytest

from elfgen import make_elf
from fakesdp import make_fake_sdp
from pallet.build import assemble
from pallet.sdp import Sdp
from pallet.spec import ImageSpec, SpecError, load_spec


@pytest.fixture()
def sdp(tmp_path):
    make_fake_sdp(tmp_path / "sdp")
    return Sdp.locate(tmp_path / "sdp")


def write_app(tmp_path, arch="x86_64", **kw):
    d = tmp_path / "build" / arch
    d.mkdir(parents=True, exist_ok=True)
    (d / "app").write_bytes(make_elf(arch, **kw))
    return d / "app"


def spec_for(tmp_path, **over):
    data = {
        "name": "local/demo",
        "tag": "1.0",
        "arch": ["x86_64"],
        "config": {"entrypoint": ["/app/app"], "user": "1000:1000"},
        "file": [{"src": "build/{arch}/app", "dst": "/app/app"}],
    }
    data.update(over)
    return ImageSpec.from_dict(data, base_dir=tmp_path)


def test_closure_pulls_interpreter_and_libraries_from_sdp(tmp_path, sdp):
    write_app(tmp_path, needed=("libsocket.so.4",))
    layout = assemble(spec_for(tmp_path), sdp, "x86_64")
    paths = {e.path: e for e in layout.entries}
    assert paths["/proc/boot/libsocket.so.4"].origin == "sdp"
    assert paths["/proc/boot/libc.so.6"].reason == "needed by /proc/boot/libsocket.so.4"
    assert "/proc/boot/libgcc_s.so.1" in paths
    assert paths["/proc/boot/ldqnx-64.so.2"].package.id == "com.qnx.qnx800.target.base"
    link = paths["/usr/lib/ldqnx-64.so.2"]
    assert link.kind == "symlink" and link.link == "../../proc/boot/ldqnx-64.so.2"
    assert layout.unresolved == []
    # every parent directory exists
    for d in ("/app", "/proc", "/proc/boot", "/usr", "/usr/lib"):
        assert paths[d].kind == "dir"


def test_library_shipped_with_the_app_wins_over_sdp(tmp_path, sdp):
    app = write_app(tmp_path, needed=("libz.so.2", "libmine.so.1"))
    (app.parent / "libmine.so.1").write_bytes(make_elf(interpreter=None, soname="libmine.so.1", needed=("libz.so.2",)))
    spec = spec_for(tmp_path, file=[
        {"src": "build/{arch}/app", "dst": "/app/app"},
        {"src": "build/{arch}/libmine.so.1", "dst": "/proc/boot/libmine.so.1"},
    ])
    layout = assemble(spec, sdp, "x86_64")
    paths = {e.path: e for e in layout.entries}
    assert paths["/proc/boot/libmine.so.1"].origin == "app"
    assert paths["/proc/boot/libz.so.2"].origin == "sdp"
    assert layout.unresolved == []


def test_unresolved_and_wrong_arch_are_recorded_not_fatal(tmp_path, sdp):
    write_app(tmp_path, needed=("libnothere.so.3",))
    (tmp_path / "build" / "x86_64" / "arm.so").write_bytes(make_elf("aarch64le", interpreter=None, soname="arm.so"))
    spec = spec_for(tmp_path, file=[
        {"src": "build/{arch}/app", "dst": "/app/app"},
        {"src": "build/{arch}/arm.so", "dst": "/app/arm.so"},
    ])
    layout = assemble(spec, sdp, "x86_64")
    assert ("/app/app", "libnothere.so.3") in layout.unresolved
    assert layout.elf["/app/arm.so"].machine == "aarch64le"


def test_arch_placeholder_selects_per_arch_inputs(tmp_path, sdp):
    write_app(tmp_path, "x86_64")
    write_app(tmp_path, "aarch64le")
    spec = spec_for(tmp_path, arch=["x86_64", "aarch64le"])
    for arch in ("x86_64", "aarch64le"):
        layout = assemble(spec, sdp, arch)
        assert layout.elf["/app/app"].machine == arch
        assert layout.elf["/proc/boot/libc.so.6"].machine == arch


def test_default_modes_and_owner(tmp_path, sdp):
    write_app(tmp_path)
    (tmp_path / "motd.txt").write_text("hi\n")
    spec = spec_for(tmp_path, file=[
        {"src": "build/{arch}/app", "dst": "/app/app"},
        {"src": "motd.txt", "dst": "/etc/motd", "owner": "1000:1000"},
        {"src": "motd.txt", "dst": "/app/suid", "mode": "4755"},
    ])
    paths = {e.path: e for e in assemble(spec, sdp, "x86_64").entries}
    assert paths["/app/app"].mode == 0o755
    assert paths["/etc/motd"].mode == 0o644 and (paths["/etc/motd"].uid, paths["/etc/motd"].gid) == (1000, 1000)
    assert paths["/app/suid"].mode == 0o4755


def test_explicit_sdp_files_and_symlinks(tmp_path, sdp):
    write_app(tmp_path)
    spec = spec_for(
        tmp_path,
        sdp=[{"path": "usr/bin/toybox", "dst": "/system/bin/toybox"}],
        symlink=[{"path": "/system/bin/ls", "target": "toybox"}],
    )
    paths = {e.path: e for e in assemble(spec, sdp, "x86_64").entries}
    assert paths["/system/bin/toybox"].package.id == "com.qnx.qnx800.osr.toybox"
    assert paths["/system/bin/ls"].link == "toybox"


def test_missing_source_is_a_spec_error(tmp_path, sdp):
    with pytest.raises(SpecError, match="build/x86_64/app"):
        assemble(spec_for(tmp_path), sdp, "x86_64")


@pytest.mark.parametrize("dst", ["relative/path", "/app/../../etc/passwd", "/"])
def test_bad_destinations_are_rejected(tmp_path, dst):
    with pytest.raises(SpecError):
        spec_for(tmp_path, file=[{"src": "x", "dst": dst}])


def test_load_spec_from_toml(tmp_path):
    (tmp_path / "Palletfile.toml").write_text(
        'name = "local/hello"\ntag = "v1"\narch = "x86_64"\n'
        '[config]\nentrypoint = ["/hello"]\nenv = { A = "1" }\n'
        '[[file]]\nsrc = "hello"\ndst = "/hello"\n'
    )
    spec = load_spec(tmp_path / "Palletfile.toml")
    assert spec.name == "local/hello" and spec.tag == "v1"
    assert spec.arches == ["x86_64"]
    assert spec.config.env == {"A": "1"}
    assert spec.base_dir == tmp_path


def test_unknown_keys_are_reported(tmp_path):
    with pytest.raises(SpecError, match="unknown key"):
        ImageSpec.from_dict({"name": "a/b", "arch": "x86_64", "colour": "blue"}, base_dir=tmp_path)


@pytest.mark.parametrize("over, msg", [
    ({"arch": "riscv64"}, "not a QNX 8.0 target"),
    ({"name": "Local/Hello"}, "not a valid image name"),
    ({"run": {"network": "bridge"}}, "network must be one of"),
    ({"file": [{"src": "a", "dst": "/a", "owner": "root"}]}, "owner must be"),
    ({"file": [{"src": "a", "dst": "/a", "mode": "rwx"}]}, "mode must be"),
])
def test_invalid_values_are_explained(tmp_path, over, msg):
    with pytest.raises(SpecError, match=msg):
        spec_for(tmp_path, **over)


def test_bad_toml_names_the_file(tmp_path):
    (tmp_path / "Palletfile.toml").write_text("name = \n")
    with pytest.raises(SpecError, match="Palletfile.toml"):
        load_spec(tmp_path / "Palletfile.toml")


def test_ld_library_path_counts_as_search_dir(tmp_path, sdp):
    app = write_app(tmp_path, needed=("libmine.so.1",))
    (app.parent / "libmine.so.1").write_bytes(make_elf(interpreter=None, soname="libmine.so.1", needed=()))
    spec = spec_for(tmp_path, config={"entrypoint": ["/app/app"], "env": {"LD_LIBRARY_PATH": "/app/lib"}},
                    file=[{"src": "build/{arch}/app", "dst": "/app/app"},
                          {"src": "build/{arch}/libmine.so.1", "dst": "/app/lib/libmine.so.1"}])
    assert assemble(spec, sdp, "x86_64").unresolved == []


@pytest.mark.parametrize("path, want", [
    ("/usr/lib/ldqnx-64.so.2", "/proc/boot/ldqnx-64.so.2"),  # absolute link on a parent directory
    ("/lib/libc.so.6", "/proc/boot/libc.so.6"),               # relative link on a parent directory
    ("/lib64/libc.so.6", "/proc/boot/libc.so.6"),             # link to a link
    ("/usr/lib/nope.so", None),
    ("/loop/x", None),                                        # symlink loop
    ("/proc/boot/libc.so.6/x", None),                         # a file used as a directory
    ("/opt/implicit/f", "/opt/implicit/f"),                   # parent directories without entries
])
def test_resolve_follows_symlinked_directories(path, want):
    from pallet.build import Entry, resolve
    ents = [Entry("/proc", "dir"), Entry("/proc/boot", "dir"), Entry("/proc/boot/ldqnx-64.so.2", "file"),
            Entry("/proc/boot/libc.so.6", "file"), Entry("/usr", "dir"),
            Entry("/usr/lib", "symlink", link="/proc/boot"), Entry("/lib", "symlink", link="proc/boot"),
            Entry("/lib64", "symlink", link="lib"), Entry("/loop", "symlink", link="/loop"),
            Entry("/opt/implicit/f", "file")]
    hit = resolve({e.path: e for e in ents}, path)
    assert (hit.path if hit else None) == want


def test_interpreter_link_is_not_added_below_a_linked_directory(tmp_path, sdp):
    write_app(tmp_path)
    spec = spec_for(tmp_path, symlink=[{"path": "/usr/lib", "target": "/proc/boot"}])
    paths = {e.path: e for e in assemble(spec, sdp, "x86_64").entries}
    assert "/usr/lib/ldqnx-64.so.2" not in paths  # /usr/lib -> /proc/boot already provides it
    assert paths["/proc/boot/ldqnx-64.so.2"].kind == "file"


@pytest.mark.parametrize("env, want", [
    ({}, "/proc/boot"),                                    # default, like the QNX guide's Dockerfile
    ({"LD_LIBRARY_PATH": "/app/lib"}, "/app/lib:/proc/boot"),  # Pallet's SDP libraries must stay findable
    ({"LD_LIBRARY_PATH": "/proc/boot:/x"}, "/proc/boot:/x"),
])
def test_image_sets_ld_library_path(tmp_path, sdp, env, want):
    write_app(tmp_path)
    spec = spec_for(tmp_path, config={"entrypoint": ["/app/app"], "user": "1000:1000", "env": env})
    assert assemble(spec, sdp, "x86_64").env["LD_LIBRARY_PATH"] == want
