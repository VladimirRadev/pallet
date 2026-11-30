"""A QNX 8.0 x86_64 QEMU target with the container stack, built and booted without root.

``pallet vm create DIR`` runs mkqnximage (part of QNX SDP 8.0) in DIR after
placing two snippets in DIR/local/snippets:

* system_files.custom adds qcmgr, qrunc, qcmctl, their libraries and the
  ``jail`` utility to the system partition;
* post_start.custom starts qrunc and qcmgr at boot (with a bridge for POD
  networking), so the target is ready for ``qcmctl`` as soon as it is up.

``pallet vm start DIR`` boots it with QEMU user-mode networking: the
target's sshd is forwarded to 127.0.0.1:<port> and nothing needs root, KVM
or a tap device. ``pallet vm stop DIR`` stops that QEMU process by its PID.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

SNIPPETS = ("system_files.custom", "post_start.custom")
STATE = "pallet-vm.json"


class VmError(RuntimeError):
    pass


def snippet_dir() -> Path:
    return Path(__file__).with_name("snippets")


def mkqnximage_command(pub_key: Path, hostname: str = "qnxpallet") -> list[str]:
    return ["mkqnximage", "--type=qemu", "--arch=x86_64", f"--hostname={hostname}",
            f"--ssh-ident={pub_key}", "--noprompt"]


def create(vm_dir: Path, key: Path | None = None, run=subprocess.run) -> Path:
    """Build the image in ``vm_dir``; returns the private key that logs in as root."""
    if not os.environ.get("QNX_TARGET") or not shutil.which("mkqnximage"):
        raise VmError("mkqnximage not found: run 'source ~/qnx800/qnxsdp-env.sh' (QNX SDP 8.0) first")
    vm_dir = vm_dir.absolute()
    if (vm_dir / "output").exists():
        raise VmError(f"{vm_dir} already holds an image; use another directory or delete it")
    (vm_dir / "local" / "snippets").mkdir(parents=True, exist_ok=True)
    for name in SNIPPETS:
        shutil.copyfile(snippet_dir() / name, vm_dir / "local" / "snippets" / name)
    if key is None:
        key = vm_dir / "id_ed25519"
        if not key.exists():
            run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "pallet-vm", "-f", str(key)], check=True)
    key = key.absolute()
    pub = Path(str(key) + ".pub")
    if not pub.is_file():
        raise VmError(f"public key {pub} not found")
    run(mkqnximage_command(pub), cwd=vm_dir, check=True)
    (vm_dir / STATE).write_text(json.dumps({"key": str(key), "port": 2222}))
    return key


def state(vm_dir: Path) -> dict:
    try:
        return json.loads((vm_dir / STATE).read_text())
    except OSError:
        raise VmError(f"{vm_dir} is not a Pallet VM (no {STATE}); create it with 'pallet vm create'") from None


def qemu_command(vm_dir: Path, port: int, ram: str = "1G", smp: int = 2) -> list[str]:
    out = vm_dir / "output"
    return [
        "qemu-system-x86_64", "-smp", str(smp), "-cpu", "max", "-m", ram,
        "-kernel", str(out / "ifs.bin"),
        "-drive", f"file={out / 'disk-qemu.vmdk'},if=ide,id=drv0",
        "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{port}-:22",
        "-device", "virtio-net-pci,netdev=net0",
        "-object", "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-pci,rng=rng0",
        "-display", "none", "-serial", f"file:{vm_dir / 'serial.log'}",
        "-pidfile", str(vm_dir / "qemu.pid"), "-daemonize",
    ]


def start(vm_dir: Path, port: int = 2222, timeout: float = 180, run=subprocess.run) -> int:
    """Boot the VM in the background and wait for its start-up script; returns QEMU's PID."""
    vm_dir = vm_dir.absolute()
    st = state(vm_dir)
    if _qemu_pid(vm_dir):
        raise VmError(f"the VM in {vm_dir} is already running (pid {_qemu_pid(vm_dir)})")
    log = vm_dir / "serial.log"
    log.unlink(missing_ok=True)
    run(qemu_command(vm_dir, port), check=True)
    deadline = time.monotonic() + timeout
    while "Startup complete" not in (log.read_text(errors="replace") if log.exists() else ""):
        if time.monotonic() > deadline or not _qemu_pid(vm_dir):
            raise VmError(f"the QNX target did not finish booting; see {log}")
        time.sleep(1)
    st["port"] = port
    (vm_dir / STATE).write_text(json.dumps(st))
    return _qemu_pid(vm_dir)


def _qemu_pid(vm_dir: Path) -> int | None:
    """PID from qemu.pid, only if that process is still a QEMU (PIDs get reused)."""
    try:
        pid = int((vm_dir / "qemu.pid").read_text().strip())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    return pid if b"qemu-system" in cmdline else None


def stop(vm_dir: Path, timeout: float = 10) -> bool:
    """Stop the VM's QEMU process; returns False if it was not running."""
    pid = _qemu_pid(vm_dir.absolute())
    if pid is None:
        return False
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while _qemu_pid(vm_dir) and time.monotonic() < deadline:
        time.sleep(0.2)
    if _qemu_pid(vm_dir):
        os.kill(pid, signal.SIGKILL)
    (vm_dir / "qemu.pid").unlink(missing_ok=True)
    return True
