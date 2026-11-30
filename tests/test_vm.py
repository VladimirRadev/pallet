import json
import os
from pathlib import Path

import pytest

from pallet import vm


def test_create_places_snippets_and_runs_mkqnximage(tmp_path, monkeypatch):
    monkeypatch.setenv("QNX_TARGET", str(tmp_path))
    monkeypatch.setattr(vm.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw.get("cwd")))
        if argv[0] == "ssh-keygen":
            Path(argv[-1]).write_text("private")
            Path(argv[-1] + ".pub").write_text("ssh-ed25519 AAAA pallet-vm")

    key = vm.create(tmp_path / "vm", run=fake_run)
    snippets = tmp_path / "vm" / "local" / "snippets"
    assert "bin/jail=usr/sbin/jail" in (snippets / "system_files.custom").read_text()
    assert "qcmgr -b qcmgrbr0" in (snippets / "post_start.custom").read_text()
    argv, cwd = calls[-1]
    assert argv[0] == "mkqnximage" and "--type=qemu" in argv and f"--ssh-ident={key}.pub" in argv
    assert cwd == (tmp_path / "vm").absolute()
    assert json.loads((tmp_path / "vm" / vm.STATE).read_text()) == {"key": str(key), "port": 2222}


def test_snippets_survive_the_c_preprocessor():
    # mkqnximage runs the snippets through cpp: an apostrophe would open a character literal
    for name in vm.SNIPPETS:
        assert "'" not in (vm.snippet_dir() / name).read_text()


def test_create_needs_the_sdp_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("QNX_TARGET", raising=False)
    with pytest.raises(vm.VmError, match="qnxsdp-env.sh"):
        vm.create(tmp_path / "vm", run=None)


def test_qemu_command_needs_no_root(tmp_path):
    argv = vm.qemu_command(tmp_path, 2299)
    net = argv[argv.index("-netdev") + 1]
    assert net == "user,id=net0,hostfwd=tcp:127.0.0.1:2299-:22"  # slirp, bound to localhost only
    assert "-daemonize" in argv and str(tmp_path / "qemu.pid") in argv


def test_stop_only_kills_a_qemu_process(tmp_path):
    (tmp_path / "qemu.pid").write_text(str(os.getpid()))  # a live PID that is not QEMU
    assert vm.stop(tmp_path) is False


def test_state_explains_a_missing_vm(tmp_path):
    with pytest.raises(vm.VmError, match="pallet vm create"):
        vm.state(tmp_path)


def test_qcmgr_starts_after_the_interface_has_an_address():
    text = (vm.snippet_dir() / "post_start.custom").read_text()
    assert text.index("if_up -r 30 vtnet0") < text.index("qcmgr -b qcmgrbr0 -i vtnet0")
    assert text.index("qrunc -l") < text.index("qcmgr -b qcmgrbr0 -i vtnet0 -l")  # qcmgr connects to qrunc
