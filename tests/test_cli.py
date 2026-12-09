import json

import pytest

from elfgen import make_elf
from fakesdp import make_fake_sdp
from pallet import cli


@pytest.fixture()
def project(tmp_path):
    make_fake_sdp(tmp_path / "sdp")
    (tmp_path / "x86_64").mkdir()
    (tmp_path / "x86_64" / "hello").write_bytes(make_elf(needed=("libsocket.so.4",)))
    (tmp_path / "Palletfile.toml").write_text(
        'name = "local/hello"\ntag = "v1"\narch = "x86_64"\n'
        '[config]\nentrypoint = ["/app/hello"]\nuser = "1000:1000"\n'
        '[[file]]\nsrc = "{arch}/hello"\ndst = "/app/hello"\n'
        '[run]\nnetwork = "none"\n'
    )
    return tmp_path


def test_build_writes_image_and_sbom(project, capsys):
    assert cli.main(["build", "-f", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp")]) == 0
    out = capsys.readouterr().out
    assert "QNX SDP 8.0" in out and "com.qnx.qnx800.target.net.base" in out
    image = project / "out" / "hello-x86_64.oci.tar"
    sbom = json.loads((project / "out" / "hello-x86_64.spdx.json").read_text())
    assert image.is_file() and sbom["spdxVersion"] == "SPDX-2.3"

    assert cli.main(["check", str(image)]) == 0
    assert "0 errors, 0 warnings" in capsys.readouterr().out
    assert cli.main(["inspect", str(image)]) == 0
    listing = capsys.readouterr().out
    assert "local/hello:v1" in listing and "/usr/lib/ldqnx-64.so.2 -> ../../proc/boot/ldqnx-64.so.2" in listing


def test_build_refuses_an_image_that_cannot_start(project, capsys):
    (project / "x86_64" / "hello").write_bytes(make_elf(needed=("libnothere.so.1",)))
    assert cli.main(["build", "-f", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp")]) == 1
    assert "PAL-E001" in capsys.readouterr().out
    assert not (project / "out").exists()


def test_check_palletfile_and_explain(project, capsys):
    assert cli.main(["check", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp"), "--explain"]) == 0
    assert "appendix_caveats.html" in capsys.readouterr().out


def test_check_json_is_machine_readable(project, capsys):
    (project / "x86_64" / "hello").write_bytes(make_elf(needed=("libnothere.so.1",)))
    assert cli.main(["check", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp"), "--json"]) == 1
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == 1 and doc["images"][0]["arch"] == "x86_64" and doc["images"][0]["errors"] == 1
    f = doc["images"][0]["findings"][0]
    assert (f["code"], f["severity"], f["rule"]) == ("PAL-E001", "error", "missing-library")
    assert f["path"] == "/app/hello" and "libnothere.so.1" in f["message"] and f["doc"].startswith("https://")
    assert cli.main(["check", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp"), "--json",
                     "--explain"]) == 1
    assert len(json.loads(capsys.readouterr().out)["rules"]) == 11


def test_errors_are_one_line_not_tracebacks(tmp_path, capsys):
    assert cli.main(["build", "-f", str(tmp_path / "missing.toml")]) == 2
    assert capsys.readouterr().err.startswith("pallet: error: cannot read")


def test_run_uses_palletfile_settings_and_overrides(project, monkeypatch):
    cli.main(["build", "-f", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp")])
    seen = {}
    monkeypatch.setattr(cli, "run_image", lambda target, image, ref, run, **kw: seen.update(
        target=target, image=image, ref=ref, run=run, **kw) or 7)
    rc = cli.main(["run", str(project / "Palletfile.toml"), "--target", "root@127.0.0.1:2299", "--key", "/k",
                   "--network", "host", "--mount", "/dev/socket=/dev/socket"])
    assert rc == 7
    assert seen["ref"] == "local/hello:v1" and seen["image"].endswith("out/hello-x86_64.oci.tar")
    assert (seen["target"].port, seen["target"].key) == (2299, "/k")
    assert seen["run"].network == "host" and seen["run"].mounts == {"/dev/socket": "/dev/socket"}


def test_run_before_build_says_what_to_do(project, capsys):
    assert cli.main(["run", str(project / "Palletfile.toml")]) == 2
    assert "pallet build" in capsys.readouterr().err


@pytest.mark.parametrize("extra, msg", [
    (["--user", "app"], "--user"),
    (["--user", "1000:x"], "--user"),
    (["--mount", "foo"], "--mount"),
    (["--mount", "dev/socket=/dev/socket"], "--mount"),
])
def test_bad_run_options_are_one_line_errors(project, capsys, extra, msg):
    cli.main(["build", "-f", str(project / "Palletfile.toml"), "--sdp", str(project / "sdp")])
    capsys.readouterr()
    rc = cli.main(["run", str(project / "Palletfile.toml"), "--target", "root@127.0.0.1:1", *extra])
    err = capsys.readouterr().err
    assert rc == 2 and err.startswith("pallet: error:") and msg in err and err.count("\n") == 1
