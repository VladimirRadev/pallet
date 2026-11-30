"""`pallet run`: start an image on a QNX 8.0 target over ssh with qcmctl.

The steps are exactly the ones in the QNX Containers user guide, done for
you and printed as they run (lines starting with ``target#``):

1. copy the OCI tarball to the target (scp);
2. ``qcmctl image import <tar> -n <name:tag>``;
3. ``qcmctl pod create`` with the network mode from the Palletfile
   (none = 4, host = 2, pod = 0 in ``qnx.network_namespace``);
4. ``qcmctl container create`` and ``qcmctl container start``;
5. poll ``qcmctl container status -O json`` until the container exits,
   print ``qcmctl container logs`` and return the container's exit code;
6. remove the container, pod and tarball again (unless --keep).

A container, pod or image left by an earlier run with the same name is
removed first, because qcmctl refuses duplicates.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Callable

from .oci import split_ref
from .spec import NETWORK_MODES, RunSpec

# (argv, stdin) -> (exit status, stdout+stderr)
Runner = Callable[[list[str], "str | None"], "tuple[int, str]"]
STATE_EXITED = 2  # CRI ContainerState: CREATED=0, RUNNING=1, EXITED=2


class TargetError(RuntimeError):
    pass


def subprocess_runner(argv: list[str], stdin: str | None) -> tuple[int, str]:
    p = subprocess.run(argv, input=stdin, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


@dataclass
class Target:
    host: str = "127.0.0.1"
    port: int = 22
    user: str = "root"
    key: str | None = None
    options: list[str] = field(default_factory=list)  # extra `ssh -o` options

    @classmethod
    def parse(cls, text: str, **kw) -> "Target":
        """'root@127.0.0.1:2222' -> Target(user='root', host='127.0.0.1', port=2222)."""
        m = re.fullmatch(r"(?:([\w.-]+)@)?([A-Za-z0-9.-]+)(?::(\d+))?", text)
        if not m:
            raise TargetError(f"target {text!r} must look like user@host[:port]")
        return cls(m.group(2), int(m.group(3) or 22), m.group(1) or "root", **kw)

    def _opts(self) -> list[str]:
        # One ssh session per run, shared by every step (ControlMaster): opening ~10 sessions in a row
        # to a QEMU target timed out during the banner exchange.
        control = f"{tempfile.gettempdir()}/pallet-ssh-%C"
        opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "LogLevel=ERROR",
                "-o", "ControlMaster=auto", "-o", f"ControlPath={control}", "-o", "ControlPersist=60"]
        for o in self.options:
            opts += ["-o", o]
        return opts + (["-i", self.key] if self.key else [])

    def ssh(self, command: str) -> list[str]:
        return ["ssh", "-p", str(self.port), *self._opts(), f"{self.user}@{self.host}", command]

    def scp(self, local: str, remote: str) -> list[str]:
        return ["scp", "-q", "-P", str(self.port), *self._opts(), local, f"{self.user}@{self.host}:{remote}"]


def pod_config(name: str, run: RunSpec) -> dict:
    return {"config": {"metadata": {"name": name}, "qnx": {"network_namespace": NETWORK_MODES[run.network]}}}


def container_config(name: str, ref: str, run: RunSpec, user: str | None = None) -> dict:
    cfg: dict = {"metadata": {"name": name}, "image": {"image": ref}}
    if run.mounts:
        cfg["mounts"] = [{"container_path": c, "host_path": h} for c, h in sorted(run.mounts.items())]
    if user:
        uid, _, gid = user.partition(":")
        sc = {"run_as_user": int(uid)}
        if gid:
            sc["run_as_group"] = int(gid)
        cfg["qnx"] = {"security_context": sc}
    return {"config": cfg}


def run_image(target: Target, image: str, ref: str, run: RunSpec, *, name: str | None = None,
              user: str | None = None, timeout: float = 60, keep: bool = False,
              runner: Runner = subprocess_runner, echo: Callable[[str], None] = print,
              poll: float = 1.0) -> int:
    """Import ``image`` as ``ref`` on ``target``, run it to completion and return its exit code."""
    base = name or "pallet-" + split_ref(ref)[0].rsplit("/", 1)[-1]
    tmp = f"/tmp/{base}"

    def sh(cmd: str, stdin: str | None = None, show: bool = True, check: bool = True) -> str:
        if show:
            echo(f"target# {cmd}")
        code, out = runner(target.ssh(cmd), stdin)
        if show and out.strip():
            echo(out.rstrip())
        if check and code != 0:
            raise TargetError(f"'{cmd}' failed with exit status {code}" + (f": {out.strip()}" if out.strip() else ""))
        return out

    def cleanup() -> None:
        q = shlex.quote
        sh(f"qcmctl container stop -T 0 {q(base)}; qcmctl container remove {q(base)}; qcmctl pod remove {q(base)}; "
           f"qcmctl image remove {q(ref)}; rm -f {q(tmp)}.oci.tar {q(tmp)}.pod.json {q(tmp)}.ctr.json",
           show=False, check=False)

    code, out = runner(target.ssh("test -e /dev/containers/qcmgr"), None)
    if code == 255:  # ssh's own failure status
        raise TargetError(f"cannot reach {target.user}@{target.host}:{target.port} over ssh: {out.strip()}")
    if code != 0:
        raise TargetError(f"qcmgr is not running on {target.host}:{target.port} (/dev/containers/qcmgr is missing); "
                          "start qrunc and qcmgr, or build the target with `pallet vm create`")
    cleanup()
    echo(f"pallet: copy {image} -> {target.user}@{target.host}:{tmp}.oci.tar")
    code, out = runner(target.scp(image, f"{tmp}.oci.tar"), None)
    if code != 0:
        raise TargetError(f"scp failed with exit status {code}: {out.strip()}")
    try:
        sh(f"qcmctl image import {tmp}.oci.tar -n {shlex.quote(ref)}")
        sh(f"cat > {tmp}.pod.json", json.dumps(pod_config(base, run)), show=False)
        echo(f"pallet: pod {base}, network {run.network} (network_namespace {NETWORK_MODES[run.network]})")
        sh(f"qcmctl pod create -I {tmp}.pod.json")
        sh(f"cat > {tmp}.ctr.json", json.dumps(container_config(base, ref, run, user)), show=False)
        sh(f"qcmctl container create -I {tmp}.ctr.json -p {shlex.quote(base)}")
        sh(f"qcmctl container start {shlex.quote(base)}")
        deadline = time.monotonic() + timeout
        while True:
            status = json.loads(sh(f"qcmctl container status -O json {shlex.quote(base)}", show=False))["status"]
            if status["state"] == STATE_EXITED:
                exit_code = int(status.get("exit_code", 0))
                break
            if time.monotonic() > deadline:
                echo(f"pallet: still running after {timeout:g} s; stopping it")
                sh(f"qcmctl container stop {shlex.quote(base)}", check=False)
                exit_code = 124
                break
            time.sleep(poll)
        echo(f"target# qcmctl container logs {base}")
        echo(sh(f"qcmctl container logs {shlex.quote(base)}", show=False).strip("\n"))
        echo(f"pallet: container {base} exited with code {exit_code}")
        return exit_code
    finally:
        if not keep:
            cleanup()
