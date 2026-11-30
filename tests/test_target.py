import json

import pytest

from pallet.spec import RunSpec
from pallet.target import Target, TargetError, container_config, pod_config, run_image


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # Target creates ~/.ssh/pallet; never touch the real home


class FakeTarget:
    """Plays the QNX target: records every command and answers like qcmctl does."""

    def __init__(self, states=(1, 2), exit_code=0, qcmgr=True, fail=None):
        self.calls, self.files = [], {}
        self.states, self.exit_code, self.qcmgr, self.fail = list(states), exit_code, qcmgr, fail

    def __call__(self, argv, stdin):
        if argv[0] == "scp":
            self.calls.append(("scp", argv[-2], argv[-1]))
            return 0, ""
        cmd = argv[-1]
        self.calls.append(("ssh", cmd))
        if cmd.startswith("test -e /dev/containers/qcmgr"):
            return (0 if self.qcmgr else 1), ""
        if cmd.startswith("cat > "):
            self.files[cmd[6:]] = json.loads(stdin)
            return 0, ""
        if self.fail and cmd.startswith(self.fail):
            return 1, "Request failed '[Jail operation failed]'"
        if cmd.startswith("qcmctl container status -O json"):
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return 0, json.dumps({"status": {"state": state, "exit_code": self.exit_code}})
        if cmd.startswith("qcmctl container logs"):
            return 0, "Hello from a QNX container!\n"
        return 0, ""

    def commands(self):
        return [c[1] for c in self.calls if c[0] == "ssh"]


def run(fake, **kw):
    lines = []
    code = run_image(Target.parse("root@127.0.0.1:2222", key="/k"), "out/hello.tar", "local/hello:v1",
                     kw.pop("run", RunSpec(network="none")), runner=fake, echo=lines.append, poll=0, **kw)
    return code, lines


def test_runs_the_documented_qcmctl_sequence():
    fake = FakeTarget(exit_code=3)
    code, lines = run(fake)
    assert code == 3
    cmds = fake.commands()
    main = [c for c in cmds if c.startswith("qcmctl") and "remove" not in c]
    assert main == [
        "qcmctl image import /tmp/pallet-hello.oci.tar -n local/hello:v1",
        "qcmctl pod create -I /tmp/pallet-hello.pod.json",
        "qcmctl container create -I /tmp/pallet-hello.ctr.json -p pallet-hello",
        "qcmctl container start pallet-hello",
        "qcmctl container status -O json pallet-hello",
        "qcmctl container status -O json pallet-hello",
        "qcmctl container logs pallet-hello",
    ]
    assert ("scp", "out/hello.tar", "root@127.0.0.1:/tmp/pallet-hello.oci.tar") in fake.calls
    # leftovers from an earlier run are removed before, and everything is removed after
    assert "qcmctl image remove" in cmds[1] and "qcmctl pod remove pallet-hello" in cmds[-1]
    assert fake.files["/tmp/pallet-hello.pod.json"] == pod_config("pallet-hello", RunSpec(network="none"))
    assert "Hello from a QNX container!" in lines
    assert lines[-1] == "pallet: container pallet-hello exited with code 3"


def test_keep_leaves_the_container():
    fake = FakeTarget()
    run(fake, keep=True)
    assert "pod remove" not in fake.commands()[-1]


def test_timeout_stops_the_container():
    fake = FakeTarget(states=(1,))
    code, lines = run(fake, timeout=0)
    assert code == 124 and "qcmctl container stop pallet-hello" in fake.commands()


def test_failed_step_raises_and_still_cleans_up():
    fake = FakeTarget(fail="qcmctl pod create")
    with pytest.raises(TargetError, match="Jail operation failed"):
        run(fake)
    assert "qcmctl pod remove" in fake.commands()[-1]


def test_missing_qcmgr_is_explained():
    with pytest.raises(TargetError, match="qcmgr is not running"):
        run(FakeTarget(qcmgr=False))


def test_ssh_failure_is_explained():
    with pytest.raises(TargetError, match="cannot reach"):
        run(lambda argv, stdin: (255, "Connection refused"))


def test_container_config_mounts_and_user_override():
    cfg = container_config("c", "local/x:1", RunSpec(mounts={"/dev/socket": "/dev/socket"}), user="1001:1002")
    assert cfg["config"]["mounts"] == [{"container_path": "/dev/socket", "host_path": "/dev/socket"}]
    assert cfg["config"]["qnx"]["security_context"] == {"run_as_user": 1001, "run_as_group": 1002}
    assert "qnx" not in container_config("c", "local/x:1", RunSpec())["config"]


@pytest.mark.parametrize("mode, ns", [("none", 4), ("host", 2), ("pod", 0)])
def test_network_modes_map_to_qnx_namespaces(mode, ns):
    assert pod_config("p", RunSpec(network=mode))["config"]["qnx"]["network_namespace"] == ns


def test_target_parse_and_commands():
    t = Target.parse("qnxuser@10.0.0.5", key="/id", options=["StrictHostKeyChecking=no"])
    assert (t.user, t.host, t.port) == ("qnxuser", "10.0.0.5", 22)
    assert t.ssh("ls")[-2:] == ["qnxuser@10.0.0.5", "ls"] and "StrictHostKeyChecking=no" in t.ssh("ls")
    assert t.scp("a", "/b")[-1] == "qnxuser@10.0.0.5:/b"
    assert "ControlMaster=auto" in t.ssh("ls") and "ControlMaster=auto" in t.scp("a", "/b")  # one shared session
    with pytest.raises(TargetError):
        Target.parse("bad target!")


@pytest.mark.parametrize("ref, name", [
    ("evil;touch${IFS}PWNED;x:v1", None),      # name embedded in a third-party tarball
    ("local/hello:v1;reboot", None),            # shell syntax in the tag
    ("local/hello:v1", "x;reboot"),             # --name style override of the container name
    ("local/hello:v1", "-oProxyCommand=sh"),     # option injection into ssh/scp arguments
])
def test_hostile_names_are_rejected_before_anything_is_sent(ref, name):
    sent = []
    with pytest.raises(TargetError, match="not a safe"):
        run_image(Target(), "x.tar", ref, RunSpec(), name=name,
                  runner=lambda argv, stdin: sent.append(argv) or (0, ""), echo=lambda s: None, poll=0)
    assert sent == []


def test_remote_arguments_are_quoted():
    fake = FakeTarget()
    run(fake, name="pallet-hello")
    import shlex
    for cmd in fake.commands():
        shlex.split(cmd)  # every command still parses as shell words
    assert "qcmctl image import /tmp/pallet-hello.oci.tar -n local/hello:v1" in fake.commands()


def test_control_socket_is_private_and_per_key(tmp_path):
    def control(t):
        argv = t.ssh("true")
        return next(o.split("=", 1)[1] for o in argv if o.startswith("ControlPath="))
    a, b = control(Target(key="/keys/a")), control(Target(key="/keys/b"))
    assert a != b  # a master opened with one key is never reused with another
    d = tmp_path / ".ssh" / "pallet"
    assert a.startswith(str(d) + "/")  # not the shared /tmp
    assert d.stat().st_mode & 0o777 == 0o700 and (tmp_path / ".ssh").stat().st_mode & 0o077 == 0
