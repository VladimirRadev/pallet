---
name: qnx-containers
description: "Covers packaging and running programs as QNX Containers 1.0 images on QNX 8.0 with Pallet: the Palletfile, the library closure in /proc/boot, the 11 PAL-* checks and how to fix each finding, the qcmctl import/pod/container workflow, the NONE/HOST/POD network modes, and a QEMU target that starts qrunc and qcmgr at boot. Read this when asked to containerize a QNX program, when `qcmctl` answers \"Jail operation failed\" or a container exits before printing anything, when a `pallet check` or `pallet build` reports a PAL-E/PAL-W code, or when a QNX container needs an SBOM."
---

# QNX containers with Pallet

Pallet builds QNX 8.0 container images (OCI tarballs) straight from the QNX SDP, without Docker or root, checks them
against the QNX Containers 1.0 caveats, writes an SPDX SBOM, and runs them on a target with `qcmctl` over ssh. This
skill is the workflow an agent should follow, plus the facts that were proven on a QNX 8.0.0 x86_64 QEMU target
(SDP 8.0, QNX Containers 1.0.0.00006, `mkqnximage` 0.6.0) on 30 Nov 2026 (transcripts in `docs/evidence/`). The skill follows the
layout of `qnx/qnx-agent-skills`: copy this directory into that repository's `skills/` to use it there.

## Before you start

Check the host, and stop with the exact missing piece if one check fails:

```bash
source ~/qnx800/qnxsdp-env.sh && which qcc mkqnximage   # SDP 8.0 on PATH
ls $QNX_TARGET/x86_64/usr/bin/qcmgr                       # the QNX Containers package is installed
pallet --version                                          # pip install -e <pallet repo>
```

A target is either a VM made by `pallet vm create DIR` and booted by `pallet vm start DIR` (ssh on 127.0.0.1:2222),
or any QNX 8.0 device that runs `qcmgr`, reached with `--target root@HOST:PORT --key KEY`.

## The workflow

1. Cross-compile with `qcc -Vgcc_ntox86_64` (or `-Vgcc_ntoaarch64le`). Never copy libraries by hand.
2. Write `Palletfile.toml`: `name`, `tag`, `arch`, `[config]` with `entrypoint` and a numeric non-root `user`
   (`"1000:1000"` is `qnxuser` on a `mkqnximage` target), one `[[file]]` per program, `[run] network`.
3. Run `pallet check --json` and fix every finding with severity `error` before anything else (table below).
   The exit status is 1 while an error remains. Warnings are documented caveats: fix them or say why not.
4. Run `pallet build`. It refuses to write an image that has an error. It prints each library it pulled from the SDP
   with the package and version, and writes `out/<name>-<arch>.oci.tar` and `out/<name>-<arch>.spdx.json`.
5. Run `pallet run --vm DIR` (or `--target ... --key ...`). Its exit status is the container's exit code, so report
   that number; `pallet run` prints every `qcmctl` command it ran on the target as a line starting with `target#`.

Report the image digest from step 4 and the exit code from step 5. Do not claim a container works without step 5.

## Fixing check findings

`pallet check --json` prints `{"status", "images": [{"arch", "errors", "warnings", "notes", "findings": [{"code",
"severity", "rule", "path", "message", "doc"}]}]}`. `doc` is the QNX documentation page the rule comes from.

| Code | Means | Fix |
| --- | --- | --- |
| PAL-E001 missing-library | A `DT_NEEDED` library is in neither the image nor the SDP for this CPU. | Install the SDP package that ships it, or add the library with `[[file]]`. |
| PAL-E002 missing-interpreter | The `PT_INTERP` path is absent. | Build with `qcc` (interpreter `/usr/lib/ldqnx-64.so.2`); Pallet links it. |
| PAL-E003 wrong-arch | An ELF file for another CPU. | Rebuild with the right `-V` variant or fix `src = "{arch}/..."`. |
| PAL-E004 no-entrypoint | No entrypoint, or it is not in the image. | Set `[config] entrypoint` to a path a `[[file]]` installs. |
| PAL-E005 unreadable-by-user | The container user cannot execute a program or enter a directory. | Change `mode`/`owner` of that `[[file]]`, or the `user`. |
| PAL-W101 root-user | No user, or uid 0. | Set `user = "1000:1000"`. Root in a container can shut down the whole host. |
| PAL-W102 setuid-ignored | setuid/setgid bits. | Remove them: `qrunc` runs every process as the container user. |
| PAL-W103 privileged-tool | `shutdown`, `slay`, `mount`... | Remove the tool; it acts on the host. |
| PAL-W104 fork-exec-network-jail | `fork`/`exec*` in a NONE or POD pod. | Children can leave the pod's network jail; use `network = "host"` or avoid spawning. |
| PAL-W105 socket-not-mounted | Socket calls without `/dev/socket`. | Add `mounts = { "/dev/socket" = "/dev/socket" }` to `[run]`. |
| PAL-I201 debug-info | Debug sections. | Optional: strip with `ntox86_64-strip`. |

## Proven facts about QNX Containers 1.0

**NONE and POD pods need `jail` on the target.** Symptom: `qcmctl pod create` answers
`Request failed '[Jail operation failed]'`, while HOST pods work; `qcmgr` logs `Process spawn failed [No such file or
directory]`. Cause: `qcmgr` starts `/usr/sbin/jail` (package `com.qnx.qnx800.target.net.utils`) with `posix_spawnp()`,
and the default `mkqnximage` image does not contain it. Fix: add `jail` to the image (`pallet vm create` does) or copy
it to a directory on `PATH`. Re-check on the target:

```bash
which jail                                      # expect /system/bin/jail (or another directory on PATH)
slog2info | grep "Process spawn failed"         # expect no output
```

**POD mode needs a bridge before `qcmgr` starts**, passed with `-b`; without it `qcmgr` reports `Invalid argument`.
`ifconfig bridge create name qcmgrbr0`, then `qcmgr -b qcmgrbr0 ...`. Re-check: `ifconfig -l | grep qcmgrbr0`.

**`qcmgr -i vtnet0` exits at boot if DHCP has not finished**: it reads the IPv4 address of `vtnet0`, which DHCP
assigns a few seconds into boot. Wait with `if_up -r 30 vtnet0` first. Re-check: `ls /dev/containers` lists both `qcmgr` and `qrunc`.

**A container is a chroot.** Every library path is resolved inside the image. Pallet puts libraries in `/proc/boot`,
links `/usr/lib/ldqnx-64.so.2` to the copy there and sets `LD_LIBRARY_PATH=/proc/boot` in the image, the layout of the
QNX guide's base image. Re-check: `pallet inspect out/<image>.oci.tar | grep -E "ldqnx|LD_LIBRARY_PATH"`.

**`network_namespace` values** in the pod JSON: 4 = NONE, 2 = HOST, 0 = POD. A POD pod gets an address from
172.17.0.0/16 on an `epair` interface attached to the bridge. Re-check: `qcmctl pod status <pod>`.

**Names are unique and images are not re-imported.** Remove the container, the pod and the image
(`qcmctl container remove`, `pod remove`, `image remove`) before running the same name again; `pallet run` does this
itself unless `--keep` is given.

**Real-time scheduling and native IPC work inside a container as uid 1000**: `SCHED_FIFO` priority 20, timer pulses
to a channel, `MsgSend`/`MsgReceive`/`MsgReply` (Pallet's `examples/pulse-jitter`, evidence
`docs/evidence/03-pulse-jitter.txt`). Timings under QEMU without KVM say nothing about real hardware; never quote them
as QNX performance.

## When something fails

- `pallet: error: ...` is one line naming the file, key or command that is wrong; fix that and rerun.
- The container exits with a code other than 0: `pallet run` printed its log; read it before changing the image.
- Nothing printed and exit code 127 or a spawn error: run `pallet check` on the tarball; a library or the interpreter
  is usually missing (PAL-E001, PAL-E002).
- ssh refuses or times out: `pallet vm start DIR` again; the VM is stopped by `pallet vm stop DIR`.
