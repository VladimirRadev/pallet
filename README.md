# Pallet

[![CI](https://github.com/VladimirRadev/pallet/actions/workflows/ci.yml/badge.svg)](https://github.com/VladimirRadev/pallet/actions/workflows/ci.yml)
![QNX SDP 8.0](https://img.shields.io/badge/QNX%20SDP-8.0-0b5cad)
![Python 3.11+, stdlib only](https://img.shields.io/badge/python-3.11%2B%20stdlib%20only-3776ab)
[![MIT](https://img.shields.io/badge/licence-MIT-green)](LICENSE)

**[Codelab](https://vladimirradev.github.io/pallet/qnx-containers-qemu-pallet/)** (step by step, about 60 min) ·
**[Demo video](https://youtu.be/d83KtHA584g)** · **[Evidence transcripts](docs/evidence/)** ·
**[Agent skill](skills/qnx-containers/SKILL.md)** · [Devpost](https://devpost.com/software/pallet)

Pallet builds QNX 8.0 container images straight from the QNX SDP, without Docker and without root, checks them
against the documented QNX Containers caveats, writes an SPDX bill of materials with the exact SDP package versions,
and runs them on a QNX target with one command.

```
$ pallet build                      # Palletfile.toml -> out/hello-x86_64.oci.tar + out/hello-x86_64.spdx.json
$ pallet run --vm ~/qnx-vm/pallet   # import, create pod, create and start container, print its output
...                                 # (the qcmctl commands it runs on the target, see docs/evidence/02-hello.txt)
Hello from a QNX container!
  system  QNX 8.0.0 x86pc
  user    uid=1000 gid=1000
```

Category: **Developer Tooling & Host Tools**. QNX version: **QNX SDP 8.0** (QNX OS 8.0.0) with **QNX Containers 1.0**.
Target: **QEMU x86_64**, built with `mkqnximage` from SDP 8.0. Toolchain: **qcc** from SDP 8.0 (GCC 12.2.0,
`qcc -Vgcc_ntox86_64` and `qcc -Vgcc_ntoaarch64le`). Host: Linux (tested on Ubuntu 22.04 under WSL2), Python 3.11 or
newer, standard library only.

![Your Linux host builds the image with qcc and Pallet from the SDP; pallet run copies it over ssh to a QNX 8.0 target in QEMU, where qcmctl asks qcmgr and qrunc to start it in a pod](docs/img/overview.png)

## Where to look (for judges)

| Question | Where the answer is |
| --- | --- |
| Does it really run on QNX? | Five unedited transcripts from a QNX 8.0 target in [`docs/evidence/`](docs/evidence/), one per claim (list in [Evidence of QNX use](#evidence-of-qnx-use)). |
| What is QNX-specific? | ELF interpreter `ldqnx-64.so.2` and `/proc/boot` layout, SDP 8.0 package metadata, `qcmctl` and `qnx.network_namespace`, `mkqnximage` snippets; files listed in [Evidence of QNX use](#evidence-of-qnx-use). |
| Something hard that was solved? | NONE and POD pods fail on a fresh `mkqnximage` target; the root cause (`qcmgr` spawns `jail`, which is missing) and the fix: [Why NONE and POD pods failed](#why-none-and-pod-pods-failed-and-the-fix). |
| Does QNX real time survive the container? | [`examples/pulse-jitter`](examples/pulse-jitter/): timer pulses, `MsgSend` round trips and `SCHED_FIFO` as uid 1000 in a NONE pod. |
| Can I try it myself? | The [codelab](https://vladimirradev.github.io/pallet/qnx-containers-qemu-pallet/): from an installed SDP to a running container, every step with its real output. |
| Is it tested? | 121 unit tests in CI on Python 3.11 and 3.13; no SDP needed ([Tests](#tests)). |
| What does it not do? | [Known limits](#known-limits). |

## The problem

QNX SDP 8.0 ships QNX Containers: `qcmgr` and `qrunc` run OCI images on a QNX target, and `qcmctl` imports and
starts them. The official way to make an image ([QNX Containers user guide][guide]) is:

1. hand-write a shell script that copies a list of libraries from `$QNX_TARGET` into a temporary root file system
   (`libc.so.6`, `libgcc_s.so.1`, `ldqnx-64.so.2`, ...) and runs `sudo chown -R root:root` on it;
2. `docker import` that tree with `--platform linux/<arch>`, then `docker build` a Dockerfile on top of it;
3. `docker save` the result, copy it to the target, and type the `qcmctl` commands and two JSON files by hand.

That needs Docker and root on the build machine, the library list is maintained by hand (a forgotten library is
only discovered when the container fails to start on the target), and nothing records which SDP patch level went
into the image. On top of that, the guide lists caveats that silently break containers: setuid bits are ignored,
`fork`/`exec` children can lose the pod's network jail, root in a container can shut down the host, a networking
application needs `/dev/socket` mounted. And on a fresh QEMU image from `mkqnximage`, pods in the NONE and POD
network modes do not start at all (see [Network modes](#why-none-and-pod-pods-failed-and-the-fix)).

## What Pallet does

| Step | What happens | Code |
| --- | --- | --- |
| Describe | A short TOML file (`Palletfile.toml`) names your binaries, the image config and how to run it. | `src/pallet/spec.py` |
| Resolve | Reads `PT_INTERP` and `DT_NEEDED` from every ELF file (stdlib ELF reader), finds each library in the SDP for the right CPU, follows dependencies recursively, puts them in `/proc/boot`, links `/usr/lib/ldqnx-64.so.2` to the interpreter and sets `LD_LIBRARY_PATH=/proc/boot`. | `src/pallet/elf.py`, `src/pallet/sdp.py`, `src/pallet/build.py` (`assemble`) |
| Check | 11 rules taken from the QNX Containers guide; errors stop the build. | `src/pallet/check.py` |
| Package | Writes the OCI image-layout tarball that `qcmctl image import` reads, byte-for-byte reproducible. | `src/pallet/oci.py` (`write_image`) |
| Account | SPDX 2.3 SBOM: every file with SHA-1/SHA-256, SDP files grouped by the Software Center package and version that installed them. | `src/pallet/sbom.py` (`make_sbom`) |
| Run | Copies the image to the target over ssh and drives `qcmctl` (import, pod, container, start, status, logs); returns the container's exit code. | `src/pallet/target.py` (`run_image`) |
| Target | `mkqnximage` snippets that add the container stack and `jail` to a QEMU image and start it at boot; QEMU with user-mode networking, so no root. | `src/pallet/snippets/`, `src/pallet/vm.py` |

## Build and run

### Prerequisites

* QNX SDP 8.0 installed with the **QNX Containers** package group (`com.qnx.qnx800.target.containers.group`, tested
  with 1.0.0.00006) and `mkqnximage` (tested with 0.6.0). A free non-commercial licence from myQNX is enough.
* `qemu-system-x86_64` (tested with QEMU 6.2) and `ssh`/`scp`.
* Python 3.11 or newer with its `venv` module. Pallet itself has no third-party dependencies; `pytest` is needed
  only for the tests. Check with `${PYTHON:-python3} --version`. Ubuntu 22.04 ships Python 3.10, so either install
  a newer one from the deadsnakes PPA (`sudo add-apt-repository ppa:deadsnakes/ppa && sudo apt install python3.12
  python3.12-venv`, then `export PYTHON=python3.12`), or, without root, use [uv](https://docs.astral.sh/uv/)
  (`curl -LsSf https://astral.sh/uv/install.sh | sh`) and replace the second install line below with
  `uv venv --python 3.12 .venv && uv pip install -e ".[test]"`. On Ubuntu 24.04, `sudo apt install python3-venv`
  is enough.

### Install

```bash
git clone https://github.com/VladimirRadev/pallet.git && cd pallet
${PYTHON:-python3} -m venv .venv && .venv/bin/pip install -e ".[test]"
export PATH=$PWD/.venv/bin:$PATH
source ~/qnx800/qnxsdp-env.sh          # sets QNX_TARGET, QNX_HOST and puts qcc and mkqnximage on PATH
```

### Create and boot a QNX 8.0 target in QEMU

```bash
pallet vm create ~/qnx-vm/pallet       # mkqnximage --type=qemu --arch=x86_64 + Pallet snippets, about 10 s
pallet vm start ~/qnx-vm/pallet        # boots in the background; ssh is forwarded to 127.0.0.1:2222
```

### Build and run the examples

```bash
cd examples/hello && make && pallet build && pallet run --vm ~/qnx-vm/pallet
cd ../pulse-jitter && make && pallet build && pallet run --vm ~/qnx-vm/pallet
pallet vm stop ~/qnx-vm/pallet
```

`make` cross-compiles with `qcc` for x86_64 and aarch64le. `pallet build` writes `out/<name>-<arch>.oci.tar` and
`out/<name>-<arch>.spdx.json` for each CPU. `pallet run` runs the x86_64 image on the QEMU target. To use any other
QNX 8.0 target that runs `qcmgr`, pass `--target root@<host>:<port> --key <ssh key>` instead of `--vm`.

The step-by-step version of this is the codelab: [docs/codelab.md](docs/codelab.md).

## The Palletfile

```toml
name = "local/hello"                 # image name for qcmctl image import -n
tag = "v1"
arch = ["x86_64", "aarch64le"]       # {arch} in src selects the per-CPU build output

[config]                             # OCI image config
entrypoint = ["/app/hello"]
cmd = []                             # default arguments
env = { GREETING = "hi" }
user = "1000:1000"                   # never root, see PAL-W101
workdir = "/"

[[file]]                             # your files; mode and owner are optional
src = "{arch}/hello"
dst = "/app/hello"
mode = "0755"
owner = "0:0"

[[sdp]]                              # extra files from $QNX_TARGET/<arch>; their libraries are resolved too
path = "usr/bin/toybox"
dst = "/system/bin/toybox"

[[symlink]]
path = "/system/bin/ls"
target = "toybox"

[run]                                # used by pallet run and by the pod rules of pallet check
network = "none"                     # none | host | pod
mounts = { "/dev/socket" = "/dev/socket" }
```

Shared libraries and the program interpreter are never listed: Pallet derives them. Unknown keys, relative or
escaping destinations (`/app/../../etc/passwd`) and invalid modes are rejected with the key that is wrong.

## Commands

| Command | Purpose |
| --- | --- |
| `pallet build [-f Palletfile.toml] [--arch A] [--out DIR] [--sdp PATH]` | Resolve, check, write image and SBOM per CPU. Exit status 1 if a check error would stop the container from starting. |
| `pallet check [Palletfile.toml or image.tar] [--explain] [--json]` | Lint a Palletfile, or any QNX OCI tarball, including one made by `docker save`. `--explain` lists the rules and their QNX documentation pages; `--json` prints the findings as one JSON document for CI jobs and coding agents. Exit status 1 while an error remains. |
| `pallet inspect image.tar` | Show image name, digest, CPU, user, command and every file with mode, owner, size and ELF dependencies. Blob digests are verified. |
| `pallet run [Palletfile.toml or image.tar] [--vm DIR or --target user@host:port --key KEY] [--network none,host,pod] [--mount C=H] [--user UID:GID] [--timeout S] [--keep]` | Run on a QNX target and return the container's exit code. |
| `pallet vm create DIR`, `pallet vm start DIR [--port P]`, `pallet vm stop DIR` | The QEMU x86_64 target with the container stack. |

## How it works

**Library closure.** A container is a chroot, so the runtime linker resolves every path inside the image. It looks
in `LD_LIBRARY_PATH`, then the file's `DT_RUNPATH`, then the system library path `_CS_LIBPATH`, which the QNX host
sets at boot and which differs between targets (`/proc/boot:/system/lib:/system/lib/dll` on a `mkqnximage` image).
Pallet does not rely on the host's value: `assemble()` copies each SDP library to `/proc/boot`, links the
`PT_INTERP` path (`/usr/lib/ldqnx-64.so.2`) to `/proc/boot/ldqnx-64.so.2`, and sets `LD_LIBRARY_PATH=/proc/boot` in
the image environment, the same layout and variable as the base image and Dockerfile in the QNX Containers guide.
If the Palletfile sets its own `LD_LIBRARY_PATH`, `/proc/boot` is appended to it. The checks therefore search only
`LD_LIBRARY_PATH` and `DT_RUNPATH`, and they follow symbolic links in every path component (for example
`/usr/lib -> /proc/boot`). Libraries you ship yourself win over the SDP. Every file records why it was added
(`needed by /app/hello`, `interpreter of /app/hello`) and from which SDP package.

**Reproducible images.** All timestamps are `SOURCE_DATE_EPOCH` (default 0), owners and modes come from the
Palletfile rather than the build machine, entries are sorted and JSON keys are sorted. Two builds give the same
SHA-256 (shown in `docs/evidence/02-hello.txt`). The OCI config uses `architecture` `amd64`/`arm64` and `os` `linux`,
the values the QNX guide's `docker --platform linux/<arch>` produces and `qcmgr` accepts.

**SBOM.** `make_sbom()` reads `.packages/metadata/<package>/<version>/assets.list` of the SDP, so the SBOM of the
hello image says, for example, that `libc.so.6` comes from `com.qnx.qnx800.target.microkernel.core
2.8.0.00047T202610300907L` and `libgcc_s.so.1` from `com.qnx.qnx800.target.tools.cpp 12.2.0.01008T202610011452L`.

**Checks** (`pallet check --explain`), each from the [QNX Containers user guide][guide]:

| Rule | Severity | Finds |
| --- | --- | --- |
| PAL-E001 missing-library | error | A `DT_NEEDED` library is not found through `LD_LIBRARY_PATH` or `DT_RUNPATH`. |
| PAL-E002 missing-interpreter | error | The `PT_INTERP` path does not exist in the image. |
| PAL-E003 wrong-arch | error | An ELF file for another CPU (the guide: a wrong-arch image fails to start). |
| PAL-E004 no-entrypoint | error | No entrypoint/cmd, or the entrypoint is not in the image. |
| PAL-E005 unreadable-by-user | error | A program or directory the container user cannot execute or enter (the guide: ownership or permissions must match the UID/GID, else the container fails to start). |
| PAL-W101 root-user | warning | No user set, so container creation fails without `run_as_user` (Container Configuration appendix), or uid 0 (Security Policies appendix; Caveats: privileged applications). |
| PAL-W102 setuid-ignored | warning | setuid/setgid bits, which `qrunc` overrides (Caveats: setuid applications). |
| PAL-W103 privileged-tool | warning | `shutdown`, `slay`, `mount`, ... or calls to `sysmgr_reboot` (Caveats: privileged applications). |
| PAL-W104 fork-exec-network-jail | warning | Imports of `fork`/`exec*`/`daemon` in a jailed pod (Caveats: network jails). |
| PAL-W105 socket-not-mounted | warning | Socket calls without `/dev/socket` mounted (Creating a QNX Container). |
| PAL-I201 debug-info | info | Bytes of `.debug_*` sections that could be stripped. |

**Target stack.** `pallet vm create` places two files in `<dir>/local/snippets/` before running `mkqnximage`:
`system_files.custom` adds `qcmgr`, `qrunc`, `qcmctl`, `libqcmgr.so.1`, `libqrunc.so.1`, `libcontainer.so.1` and
`jail` to the system partition; `post_start.custom` creates `/var/lib` and `/var/run`, the bridge `qcmgrbr0`,
enables the packet filter and IP forwarding, waits for `vtnet0` to get its DHCP address, and starts `qrunc` and
`qcmgr -b qcmgrbr0 -i vtnet0` with logging to `slogger2`. These snippets work with any `mkqnximage` QEMU image, with
or without Pallet.

## Why NONE and POD pods failed, and the fix

On a QEMU image built by `mkqnximage` with the container stack copied in, HOST-mode pods worked but
`qcmctl pod create` for NONE and POD pods answered `Request failed '[Jail operation failed]'`, and `qcmgr` logged
`Process spawn failed [No such file or directory]`.

Root cause: for NONE and POD pods `qcmgr` creates a network jail by starting the `jail` utility with
`posix_spawnp()`, which searches `PATH` (the strings `posix_spawnp`, `jail` and `Process spawn failed [%s]` are in
the `qcmgr` binary). `jail` is `/usr/sbin/jail` from the package `com.qnx.qnx800.target.net.utils`, and the default
`mkqnximage` image does not contain it (zero matches in its `ifs.build` and `system.build`). HOST pods create no
jail, so they worked. The QNX guide mentions in a note that `jail` and `tar` must exist on the target; the error
message does not say which program is missing. POD mode additionally needs the bridge created before `qcmgr` starts
and passed with `-b` (without it: `Invalid argument`).

A second, boot-time problem appeared once the stack was started by the boot script: `qcmgr -i vtnet0` exits with
`Interface 'vtnet0' get address ioctl failed` when it starts before DHCP has configured `vtnet0`.

Fix (in `src/pallet/snippets/`): `jail` is added to `/system/bin`, the bridge is created first, and `if_up -r 30
vtnet0` waits for the address before `qcmgr` starts. Evidence: `docs/evidence/04-network-modes.txt` reproduces the
failure with `docs/evidence/repro-missing-jail.sh` (which starts `qcmgr` with a `PATH` that lacks `jail`), then runs
`hello` in NONE, HOST and POD mode on the fixed target; the POD pod gets `172.17.0.2` on its own `epair` interface.

## Examples

**`examples/hello`** prints the OS, release and user it runs as. It shows the whole path from `qcc` to a running
container in an isolated NONE pod as uid 1000.

**`examples/exit-code`** fails on purpose: it packages the QNX Korn shell straight from the SDP (`[[sdp]]`, no
compile step) and runs `exit 3`, to show that `pallet run` reports the container's exit code and exits with it.

**`examples/pulse-jitter`** uses only native QNX facilities. A periodic POSIX timer delivers **pulses** to a private
**channel**; the main thread runs at **SCHED_FIFO** priority 20 (allowed for a non-root user on QNX), receives each
pulse with `MsgReceivePulse()` and time-stamps it with `ClockCycles()`, whose rate it reads from the **system page**
(`SYSPAGE_ENTRY(qtime)->cycles_per_sec`); it also reads the kernel tick with `ClockPeriod()`. The second half measures
**synchronous message passing**: a server thread answers `MsgSend()` with `MsgReceive()`/`MsgReply()`, the mechanism
every QNX resource manager is built on. It runs as uid 1000 in a NONE pod, which shows that a container keeps QNX's
real-time scheduling and IPC:

```
pulse-jitter: uid 1000, SCHED_FIFO priority 20 (set), kernel tick 1000000 ns, ClockCycles 1879053290 Hz
timer pulses: 2000 periods of 1000 us received with MsgReceivePulse()
  interval               min       5.9  p50     999.0  p99    2019.1  max   15700.0  mean    1037.4  us
  |interval - period|    min       0.0  p50      42.7  p99    1019.1  max   14700.0  mean     118.1  us
message passing: 10000 MsgSend/MsgReceive/MsgReply round trips between two threads
  round trip             min      14.3  p50      41.9  p99     123.4  max    5846.5  mean      44.1  us
```

These numbers come from QEMU without hardware acceleration (TCG emulation) on a laptop: they show that the
mechanisms work inside a container, not what QNX achieves on real hardware. The same transcript also runs the binary
directly on the QNX host for comparison.

## For AI coding agents

* `pallet check --json` gives an agent (or a CI job) every finding with its code, severity, file path, message and
  the QNX documentation page it comes from; the exit status says whether an error remains:

  ```console
  $ pallet check examples/exit-code/out/exit-code-x86_64.oci.tar --json
  {
   "pallet": "0.1.0",
   "source": "examples/exit-code/out/exit-code-x86_64.oci.tar",
   "status": 0,
   "images": [
    {
     "arch": "x86_64",
     "errors": 0,
     "warnings": 1,
     "notes": 1,
     "findings": [
      {
       "code": "PAL-W104",
       "severity": "warning",
       "rule": "fork-exec-network-jail",
       "path": "/bin/sh",
       "message": "calls execve, fork: a child made this way can lose the pod's network jail; use posix_spawn() or procmgr_daemon()",
       "doc": "https://www.qnx.com/developers/docs/8.0/com.qnx.doc.containers.user_guide/topic/appendix_caveats.html"
      },
      ...
  ```
* [`skills/qnx-containers/SKILL.md`](skills/qnx-containers/SKILL.md) is an agent skill in the format of
  [qnx/qnx-agent-skills](https://github.com/qnx/qnx-agent-skills): the workflow (qcc, Palletfile, `check --json`,
  `build`, `run`), how to fix each `PAL-` code, and the proven facts about QNX Containers on a QEMU target, each with
  the command that re-checks it. Copy the folder into that repository's `skills/` and an agent follows it.

## Evidence of QNX use

* **Runs on QNX 8.0.** Unedited terminal transcripts, recorded with `docs/evidence/record.sh` (each command after
  `$ `, then its complete output and exit status):
  * `docs/evidence/01-qemu-target.txt`: `pallet vm create` builds a QNX 8.0 x86_64 image with `mkqnximage` and the
    Pallet snippets; after `pallet vm start` the target (`QNX qnxpallet 8.0.0 ... x86_64`) runs `qrunc` and `qcmgr`
    started by the snippet, with `jail`, `qcmctl` and the bridge `qcmgrbr0` present.
  * `docs/evidence/02-hello.txt`: `qcc` builds for x86_64 and aarch64le; `pallet build` resolves the libraries from
    the SDP with package versions; a second build is byte-identical; `pallet inspect` and `pallet check`;
    `pallet run` imports the image with `qcmctl` and it prints `QNX 8.0.0 x86pc` and `uid=1000` from inside a NONE
    pod; the SBOM lists the SDP packages.
  * `docs/evidence/03-pulse-jitter.txt`: the native QNX calls the example imports (`ChannelCreate`, `MsgReceivePulse`,
    `MsgSend`, `ClockPeriod`, `timer_create`, ...), and its run in a container and on the host.
  * `docs/evidence/04-network-modes.txt`: the NONE/POD root cause reproduced and fixed, all three network modes.
  * `docs/evidence/05-exit-code.txt`: a container that exits with status 3 on the target; `pallet run` reports
    `exited with code 3` and exits with 3 itself.
* **QNX-specific code.** `src/pallet/elf.py` (`parse_elf`: `PT_INTERP` `/usr/lib/ldqnx-64.so.2`, QNX CPU names);
  `src/pallet/sdp.py` (`Sdp.locate`, `find_library`, `package_of`: the QNX SDP 8.0 layout and Software Center
  metadata); `src/pallet/build.py` (`assemble`, `image_env`: `/proc/boot`, `LD_LIBRARY_PATH` and `_CS_LIBPATH`); `src/pallet/check.py`
  (`RULES`: QNX Containers caveats); `src/pallet/target.py` (`run_image`, `pod_config`: `qcmctl` and
  `qnx.network_namespace`); `src/pallet/snippets/*.custom` (`mkqnximage` snippets: `qcmgr`, `qrunc`, `jail`,
  `if_up`, `pfctl`, `slogger2`); `src/pallet/vm.py` (`mkqnximage_command`, `qemu_command`).
* **QNX programs.** `examples/hello/hello.c` and `examples/pulse-jitter/pulse_jitter.c`, built with `qcc` from
  SDP 8.0 by their Makefiles.

## Tests

```bash
python -m pytest        # 121 tests, about 2 s, no SDP needed
```

The tests never use QNX-owned files: `tests/elfgen.py` writes minimal valid ELF64 files with chosen interpreter,
`DT_NEEDED`, `DT_SONAME`, `DT_RUNPATH`, imported symbols and debug sections, and `tests/fakesdp.py` builds a
miniature SDP tree with `.packages/metadata` from them. `tests/test_target.py` plays the QNX target with a fake
that answers like `qcmctl`. CI (`.github/workflows/ci.yml`) runs them on Ubuntu with Python 3.11 and 3.13.

## Known limits

* Only the x86_64 QEMU target was run. aarch64le images are built and checked, but were not run, because no aarch64
  QNX target was available.
* Images have one layer; there is no `FROM` base image. `pallet check` and `pallet inspect` do read multi-layer
  images made by Docker.
* `pallet run` is for programs that finish: it waits up to `--timeout` seconds (default 60), then stops the
  container. Use `--keep` to leave a service running.
* POD mode was verified up to the pod's own IP address and `epair` interface; traffic from a POD container to an
  outside network through the packet filter NAT was not tested.
* Images are imported from a tarball; pushing to and pulling from a registry is not covered. Security policies
  (`secpol_type`) are not generated.
* The image user must be numeric (`1000:1000`) for the permission check; names cannot be resolved on the host.
* Reproducible output assumes the same zlib; another zlib version can compress the layer differently. (The gzip
  header byte that differs between Python 3.12 and 3.13 is fixed by Pallet.)
* SDP package licences are written as `NOASSERTION` in the SBOM.

## Licence

MIT, see [LICENSE](LICENSE). QNX SDP files are never committed: the images are built from your own SDP installation.

[guide]: https://www.qnx.com/developers/docs/8.0/com.qnx.doc.containers.user_guide/topic/about.html
