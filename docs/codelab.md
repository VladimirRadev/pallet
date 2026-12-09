id: qnx-containers-qemu-pallet
title: Run your first QNX 8.0 container on QEMU — no Docker, no root, no hardware
summary: Build a QNX 8.0 virtual target that starts QNX Containers at boot, cross-compile a C program with qcc, package it as an OCI image straight from the SDP and run it in an isolated pod.
categories: Getting Started, Containers
tags: beginner
platforms: QEMU, Ubuntu
published: 2026-12-01
featured: false
status: published
authors: Vladimir Radev
feedback_link: https://github.com/VladimirRadev/pallet/issues

<!--
This file is docs/codelab.md in the Pallet repository. The rendered codelab is
https://vladimirradev.github.io/pallet/qnx-containers-qemu-pallet/, made with claat from
github.com/qnx/googlecodelabs-tools (the tool and template of qnx.github.io/codelabs):
  cd docs && claat export -f html -o . codelab.md
To contribute it to github.com/qnx/codelabs, copy it to
markdown/qnx-containers-qemu-pallet/qnx-containers-qemu-pallet.md (the id must match the file name) together
with img/, and point feedback_link at that repository's issues. Every bash block was run in order on Ubuntu
22.04 (WSL2) with QNX SDP 8.0 on 30 Nov 2026, and the output blocks are copied from that run; the --json block
was added on 9 Dec 2026 and run against the same SDP libraries and program.
-->

# Run your first QNX 8.0 container on QEMU — no Docker, no root, no hardware

## Overview
Duration: 2:00

QNX SDP 8.0 includes **QNX Containers**: a container runtime (`qrunc`) and a container manager (`qcmgr`) that run
OCI images on a QNX target, and a client (`qcmctl`) that imports images and starts pods and containers. The QNX
user guide builds images with Docker. In this codelab you do it without Docker and without root, on a virtual QNX
target, in under an hour.

### What you'll build

* A QNX 8.0 x86_64 image for QEMU, made with `mkqnximage`, that starts `qrunc` and `qcmgr` at boot.
* A C program cross-compiled with `qcc`, packaged as an OCI image with the tool **Pallet**, and run in a QNX pod as
  an unprivileged user, first with one command and then by hand with `qcmctl`.

### What you'll learn

* What a QNX container image must contain, and why libraries go to `/proc/boot`.
* The `qcmctl` workflow: image import, pod, container, start, status, logs.
* The three pod network modes (NONE, HOST, POD), and why NONE and POD need the `jail` utility on the target.
* Which documented QNX Containers caveats can be caught before the image reaches a target.

### How the pieces fit

![Your Linux host builds the image with qcc and Pallet from the SDP; pallet run copies it over ssh to a QNX 8.0 target in QEMU, where qcmctl asks qcmgr and qrunc to start it in a pod](img/overview.png)

On your host, `qcc` compiles the program and Pallet turns it into an OCI image, taking every library it needs from
the SDP. On the QNX target, three programs from the **QNX Containers** package do the rest: `qcmctl` is the command
line client, `qcmgr` is the container manager that creates pods and containers, and `qrunc` is the runtime that
starts the processes. A **pod** is a sandbox with its own network setting; each container runs inside a pod.

### What you'll need

* A Linux x86_64 host (tested on Ubuntu 22.04 under WSL2) with about 4 GB of free disk space for the SDP and
  400 MB for this codelab.
* **QNX SDP 8.0** installed in `~/qnx800`, with the package **QNX Containers**
  (`com.qnx.qnx800.target.containers.group`). A free non-commercial licence works: the codelab
  [Get a Free Non-Commercial QNX 8.0 License](https://qnx.github.io/codelabs/get-non-commercial-qnx-license/)
  shows how to get the licence and then install the SDP with the QNX Software Center. Add QNX Containers in the
  Software Center under your SDP 8.0 installation.
* `qemu-system-x86_64`, `git`, `ssh`, and Python 3.11 or newer.

Nothing in this codelab runs as root on your host. Installing QEMU from your distribution may need `sudo` once.

## Check your host
Duration: 5:00

Load the SDP environment. It sets `QNX_HOST` and `QNX_TARGET` and puts `qcc` and `mkqnximage` on your `PATH`:

```bash
source ~/qnx800/qnxsdp-env.sh
which qcc mkqnximage
ls $QNX_TARGET/x86_64/usr/bin/qcmgr $QNX_TARGET/x86_64/usr/bin/qrunc $QNX_TARGET/x86_64/usr/bin/qcmctl $QNX_TARGET/x86_64/usr/sbin/jail
```

The SDP script prints the variables it set, `which` finds both tools, and `ls` lists the four container programs:

```console
QNX_HOST=/home/vladi/qnx800/host/linux/x86_64
QNX_TARGET=/home/vladi/qnx800/target/qnx
MAKEFLAGS=-I/home/vladi/qnx800/target/qnx/usr/include
/home/vladi/qnx800/host/linux/x86_64/usr/bin/qcc
/home/vladi/qnx800/host/common/bin/mkqnximage
/home/vladi/qnx800/target/qnx/x86_64/usr/bin/qcmctl
/home/vladi/qnx800/target/qnx/x86_64/usr/bin/qcmgr
/home/vladi/qnx800/target/qnx/x86_64/usr/bin/qrunc
/home/vladi/qnx800/target/qnx/x86_64/usr/sbin/jail
```

If `qcmgr` is missing, open the QNX Software Center, choose your SDP 8.0 installation, and add the package
**QNX Containers**. Now check QEMU and Python:

```bash
qemu-system-x86_64 --version | head -1
${PYTHON:-python3} --version
```

Pallet needs Python 3.11 or newer with its `venv` module (it reads TOML with the standard library). Ubuntu 22.04
ships Python 3.10. Install a newer one from the deadsnakes PPA with `sudo add-apt-repository ppa:deadsnakes/ppa`
and `sudo apt install python3.12 python3.12-venv`, then `export PYTHON=python3.12` and run the second command
again. Without root, install [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
and, in the next step, replace the two lines `... -m venv ...` and `... pip install ...` with
`uv venv --python 3.12 pallet/.venv && uv pip install --python pallet/.venv -e ./pallet`. On Ubuntu 24.04,
`sudo apt install python3-venv` is enough.

## Install Pallet
Duration: 3:00

Pallet is a small Python tool with no third-party dependencies. Everything in this codelab goes into one folder,
`~/qnx-codelab`, so you can delete it at the end:

```bash
export CODELAB=~/qnx-codelab
mkdir -p $CODELAB && cd $CODELAB
git clone https://github.com/VladimirRadev/pallet.git
${PYTHON:-python3} -m venv pallet/.venv
pallet/.venv/bin/pip install -q -e ./pallet
export PATH=$CODELAB/pallet/.venv/bin:$PATH
pallet --version
```

```console
Cloning into 'pallet'...
done.
pallet 0.1.0
```

## Build a QNX 8.0 target that runs containers
Duration: 5:00

`mkqnximage` (part of SDP 8.0) builds a bootable QNX image from the SDP. Its default QEMU image does not contain the
container tools. You can add files and start-up commands with two **snippets** in the image folder:

* `local/snippets/system_files.custom` lists extra files for the system partition;
* `local/snippets/post_start.custom` holds commands that run at the end of boot.

`pallet vm create` writes both snippets, generates an ssh key for `root`, and runs `mkqnximage --type=qemu
--arch=x86_64`:

```bash
pallet vm create $CODELAB/vm
cat $CODELAB/vm/local/snippets/system_files.custom
```

```console
Options changed
... (mkqnximage generates the build files and partitions) ...
Target type: qemu
Architecture: x86_64
Security: no
Repositories:
    
    /home/vladi/qnx800/target/qnx

Options with non-default values:


For full list of options, run "mkqnximage --options"
pallet: QNX 8.0 x86_64 image built in /home/vladi/qnx-codelab/vm; root ssh key /home/vladi/qnx-codelab/vm/id_ed25519
next: pallet vm start /home/vladi/qnx-codelab/vm
# local/snippets/system_files.custom, written by Pallet (pallet vm create)
# Adds the QNX Containers 1.0 runtime from QNX SDP 8.0 to the system partition.
# Paths on the right are relative to the SDP target directory of the image arch.
# The other libraries these need (libjail, libjson, libcurl, libsecpol, libqh,
# libslog2, libsocket) are already part of the default mkqnximage image.
[perms=0555] bin/qcmgr=usr/bin/qcmgr
[perms=0555] bin/qrunc=usr/bin/qrunc
[perms=0555] bin/qcmctl=usr/bin/qcmctl
[perms=0555] lib/libqcmgr.so.1=usr/lib/libqcmgr.so.1
[perms=0555] lib/libqrunc.so.1=usr/lib/libqrunc.so.1
[perms=0555] lib/libcontainer.so.1=lib/libcontainer.so.1
# qcmgr starts the network jail of NONE and POD pods with posix_spawnp("jail"),
# so jail must be on PATH. Without it pod creation fails with
# "Process spawn failed [No such file or directory]".
[perms=0555] bin/jail=usr/sbin/jail
```

Look at the last line: `jail`. For pods in the NONE and POD network modes, `qcmgr` creates a QNX **network jail**
by starting the `jail` utility with `posix_spawnp()`, which searches `PATH`. The default image has no `jail`, and
without it `qcmctl pod create` fails with `Jail operation failed` while `qcmgr` logs `Process spawn failed [No such
file or directory]`. Now the start-up snippet:

```bash
grep -v "^#" $CODELAB/vm/local/snippets/post_start.custom
```

```console
mkdir -p /var/lib /var/run
ifconfig bridge create name qcmgrbr0
pfctl -e -q
sysctl net.inet.ip.forwarding=1 >/dev/null
qrunc -l "locations=slog2,slogpages=8,verbosity=info" &
waitfor /dev/containers/qrunc 10
if_up -r 30 vtnet0
qcmgr -b qcmgrbr0 -i vtnet0 -l "locations=slog2,slogpages=8,verbosity=info" &
waitfor /dev/containers/qcmgr 10
echo "QNX Containers ready: qrunc and qcmgr are running (Pallet snippet)"
```

In order: the directories `qcmgr` and `qrunc` need; a network bridge for POD mode (`qcmgr -b`); the packet filter
and IP forwarding for POD pods that talk to the outside (`qcmgr -i`); `qrunc`, which `qcmgr` connects to; a wait
until `vtnet0` has its DHCP address (without the address `qcmgr -i vtnet0` exits); and `qcmgr`. Both log to the
QNX system logger, which you read with `slog2info`.

## Boot the target and look around
Duration: 5:00

`pallet vm start` boots the image in QEMU in the background. It uses QEMU **user-mode networking**: the target's ssh
server is forwarded to port 2222 on 127.0.0.1, so no tap device, bridge or root is needed. Without KVM, QEMU
emulates the CPU in software; the boot still takes only a few seconds.

```bash
pallet vm start $CODELAB/vm
qssh() { ssh -p 2222 -i $CODELAB/vm/id_ed25519 -o UserKnownHostsFile=$CODELAB/vm/known_hosts -o StrictHostKeyChecking=accept-new -o LogLevel=ERROR root@127.0.0.1 "$@"; }
qssh uname -a
qssh 'pidin -f an ar | grep -E "qrunc|qcmgr"; ls /dev/containers; qcmctl pod list'
```

```console
pallet: QNX target booted (QEMU pid 43224); ssh on 127.0.0.1:2222, key /home/vladi/qnx-codelab/vm/id_ed25519
next: pallet run --vm /home/vladi/qnx-codelab/vm
QNX qnxpallet 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
  327699 qrunc -l locations=slog2,slogpages=8,verbosity=info 
  516116 qcmgr -b qcmgrbr0 -i vtnet0 -l locations=slog2,slogpages=8,verbosity=info 
  675863 grep -E qrunc|qcmgr 
qcmgr
qrunc
NAME   POD ID   STATE   CREATED   
```

`qrunc` and `qcmgr` run, each has registered its path under `/dev/containers` (this is how QNX resource managers
appear in the path name space), and there are no pods yet. The function `qssh` is only a shortcut for the ssh
command; define it again if you open a new terminal.

## Write a QNX program and cross-compile it
Duration: 5:00

Create a small program that prints the operating system and the user it runs as:

```bash
mkdir -p $CODELAB/hello && cd $CODELAB/hello
cat > hello.c <<'EOF'
#include <stdio.h>
#include <sys/utsname.h>
#include <unistd.h>

int main(void)
{
    struct utsname u;

    if (uname(&u) == -1) {
        perror("uname");
        return 1;
    }
    printf("Hello from a QNX container!\n");
    printf("  system  %s %s %s\n", u.sysname, u.release, u.machine);
    printf("  user    uid=%d gid=%d\n", (int)getuid(), (int)getgid());
    return 0;
}
EOF
qcc -Vgcc_ntox86_64 -O2 -Wall -o hello hello.c
ntox86_64-readelf -l hello | grep interpreter
ntox86_64-readelf -d hello | grep NEEDED
```

`qcc` is the QNX compiler driver; `-Vgcc_ntox86_64` selects GCC for QNX on x86_64 (use `-Vgcc_ntoaarch64le` for
64-bit ARM targets such as a Raspberry Pi 5).

```console
      [Requesting program interpreter: /usr/lib/ldqnx-64.so.2]
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [libgcc_s.so.1]
```

These two facts decide what the container image needs. The program asks for the **runtime linker**
`/usr/lib/ldqnx-64.so.2` at exactly that path, and it needs `libc.so.6` and `libgcc_s.so.1`, which in turn may need
other libraries. A container is a chroot: every path is resolved inside the image, so all of these files must be in
the image.

## Describe the image
Duration: 3:00

Pallet reads a short TOML file, the Palletfile:

```bash
cat > Palletfile.toml <<'EOF'
name = "local/hello"
tag = "v1"
arch = "x86_64"

[config]
entrypoint = ["/app/hello"]
user = "1000:1000"

[[file]]
src = "hello"
dst = "/app/hello"

[run]
network = "none"
EOF
qssh grep 1000 /etc/passwd
```

```console
qnxuser:x:1000:1000:qnxuser:/data/home/qnxuser:/bin/sh
```

* `name` and `tag` become the image name for `qcmctl image import -n`.
* `[config]` becomes the OCI image configuration. `user = "1000:1000"` is `qnxuser` on the target. The QNX guide
  warns that containers should not run as root: QNX Containers do not stop a root process in a container from
  affecting the host (for example, `shutdown` would stop the whole target).
* `[[file]]` copies your program into the image. You do not list libraries.
* `[run] network = "none"` gives the pod its own isolated network stack without any interface to the outside.

## Build the image
Duration: 5:00

```bash
pallet build
```

```console
pallet 0.1.0: QNX SDP 8.0 at /home/vladi/qnx800 (com.qnx.qnx800 8.0.0.00141T202311271501L)
[x86_64] 10 entries; 3 files resolved from the SDP:
  /proc/boot/ldqnx-64.so.2         com.qnx.qnx800.target.microkernel.core 2.8.0.00047T202610300907L interpreter of /app/hello
  /proc/boot/libc.so.6             com.qnx.qnx800.target.microkernel.core 2.8.0.00047T202610300907L needed by /app/hello
  /proc/boot/libgcc_s.so.1         com.qnx.qnx800.target.tools.cpp 12.2.0.01008T202610011452L     needed by /app/hello
[x86_64] check: 0 errors, 0 warnings, 2 notes
  info    PAL-I201 debug-info: /app/hello: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /proc/boot/libgcc_s.so.1: carries 428693 bytes of debug sections; strip it to shrink the image
[x86_64] wrote out/hello-x86_64.oci.tar (716800 bytes), image local/hello:v1, manifest sha256:314d485dda36431b11c6472e060366ffc2ba1781b644039cbc22ad591041aa86
[x86_64] wrote out/hello-x86_64.spdx.json
```

Pallet read the ELF headers of `hello`, found the runtime linker and both libraries in the SDP for x86_64, and
followed their dependencies. It put the libraries in `/proc/boot`, made `/usr/lib/ldqnx-64.so.2` a symbolic link to
the copy there, and set `LD_LIBRARY_PATH=/proc/boot` in the image, as the QNX guide's Dockerfile does, so the
libraries are found whatever default library path the target has. Each line names the SDP package and version the
file came from. The two notes say that some files carry debug sections you
could strip. List the image:

```bash
pallet inspect out/hello-x86_64.oci.tar
```

```console
image     local/hello:v1
manifest  sha256:314d485dda36431b11c6472e060366ffc2ba1781b644039cbc22ad591041aa86
arch      x86_64 (OCI amd64/linux)
user      1000:1000
command   /app/hello
env       LD_LIBRARY_PATH=/proc/boot
d0755     0:0             0 /app
-0755     0:0          9416 /app/hello  [x86_64, needs libc.so.6 libgcc_s.so.1]
d0755     0:0             0 /proc
d0755     0:0             0 /proc/boot
-0755     0:0        306784 /proc/boot/ldqnx-64.so.2  [x86_64]
-0755     0:0       1044256 /proc/boot/libc.so.6  [x86_64, needs libgcc_s.so.1]
-0755     0:0        564832 /proc/boot/libgcc_s.so.1  [x86_64, needs libc.so.6]
d0755     0:0             0 /usr
d0755     0:0             0 /usr/lib
l0777     0:0             0 /usr/lib/ldqnx-64.so.2 -> ../../proc/boot/ldqnx-64.so.2
```

The tarball is an OCI image layout, the format `docker save` writes and `qcmctl image import` reads. All files are
owned by `0:0` inside the image although you are not root: Pallet writes the owners into the tar headers instead of
calling `chown`. Every timestamp is fixed, so building again gives a byte-identical file. Next to the image,
`out/hello-x86_64.spdx.json` is an SPDX bill of materials:

```bash
python -c 'import json; [print(p["name"], p["versionInfo"]) for p in json.load(open("out/hello-x86_64.spdx.json"))["packages"]]'
```

```console
local/hello:v1 sha256:314d485dda36431b11c6472e060366ffc2ba1781b644039cbc22ad591041aa86
com.qnx.qnx800.target.microkernel.core 2.8.0.00047T202610300907L
com.qnx.qnx800.target.tools.cpp 12.2.0.01008T202610011452L
```

## Run it on QNX
Duration: 5:00

```bash
pallet run --vm $CODELAB/vm
```

```console
pallet: copy out/hello-x86_64.oci.tar -> root@127.0.0.1:/tmp/pallet-hello.oci.tar
target# qcmctl image import /tmp/pallet-hello.oci.tar -n local/hello:v1
sha256:408517672e950beb7738284f298c87d2d4c4955f2362cda156557add33f18dd2
pallet: pod pallet-hello, network none (network_namespace 4)
target# qcmctl pod create -I /tmp/pallet-hello.pod.json
0f3ab326de8173504dfc479a78dc7db12fe73371c0933b0a6ee9b74e8c92bda0
target# qcmctl container create -I /tmp/pallet-hello.ctr.json -p pallet-hello
82ede35546c7530644d0e81cb71c0f825c8fe7e68570108844f61f495bbda88d
target# qcmctl container start pallet-hello
target# qcmctl container logs pallet-hello
Hello from a QNX container!
  system  QNX 8.0.0 x86pc
  user    uid=1000 gid=1000
pallet: container pallet-hello exited with code 0
```

The output comes from inside the container: QNX 8.0.0, as uid 1000. The lines starting with `target#` are the
`qcmctl` commands Pallet ran on the target over ssh. It created the pod and container from two small JSON files,
waited until `qcmctl container status` reported the container as exited, printed the log and removed everything
again.

## Do the same by hand with qcmctl
Duration: 8:00

Pallet only automates the QNX tools. Here are the same steps by hand. Copy the image to the target and import it:

```bash
scp -q -P 2222 -i $CODELAB/vm/id_ed25519 -o UserKnownHostsFile=$CODELAB/vm/known_hosts out/hello-x86_64.oci.tar root@127.0.0.1:/tmp/hello.tar
qssh qcmctl image import /tmp/hello.tar -n local/hello:v1
qssh qcmctl image list
```

```console
sha256:408517672e950beb7738284f298c87d2d4c4955f2362cda156557add33f18dd2
REPOSITORY    TAG   IMAGE ID       CREATED               SIZE     
local/hello   v1    408517672e95   1970-01-01T00:00:00   690.00kB 
```

The image ID is the digest of the image configuration. Now a pod sandbox configuration. `network_namespace` 4 is
NONE, 2 is HOST and 0 is POD:

```bash
qssh 'cat > /tmp/pod.json' <<'EOF'
{"config": {"metadata": {"name": "mypod"}, "qnx": {"network_namespace": 4}}}
EOF
qssh 'cat > /tmp/ctr.json' <<'EOF'
{"config": {"metadata": {"name": "mycontainer"}, "image": {"image": "local/hello:v1"}}}
EOF
qssh 'qcmctl pod create -I /tmp/pod.json && qcmctl container create -I /tmp/ctr.json -p mypod && qcmctl container start mycontainer'
sleep 2
qssh 'qcmctl container status mycontainer; qcmctl container logs mycontainer'
```

```console
2f28289c1c2d6e5a08f701a9e8adc04578909605cf2c95f9fee6fd1b3f7df4a0
f79a0c16c642d2b52370fa30e26d4653f05abee443b257d3fc0b5e5c46e30c81
FIELD         VALUE         
Name          mycontainer
Id            f79a0c16c642d2b52370fa30e26d4653f05abee443b257d3fc0b5e5c46e30c81
State         Exited
Created       2026-11-30 12:17:27
Started       2026-11-30 12:17:27
Finished      2026-11-30 12:17:27
Exit Code     0
Signaled      0
Stop Signal   SIGTERM
Hello from a QNX container!
  system  QNX 8.0.0 x86pc
  user    uid=1000 gid=1000
```

The container configuration names no user: `qcmgr` took `1000:1000` from the image. Clean up, because names must be
unique and `qcmctl` refuses to import the same image twice:

```bash
qssh 'qcmctl container remove mycontainer; qcmctl pod remove mypod; qcmctl image remove local/hello:v1; rm /tmp/hello.tar /tmp/pod.json /tmp/ctr.json'
```

## Try the other network modes
Duration: 4:00

Run the same image in a HOST pod, which shares the target's network stack, and in a POD pod, which gets its own
virtual interface on the bridge. `--keep` leaves the POD pod in place so you can look at it:

```bash
pallet run --vm $CODELAB/vm --network host | tail -2
pallet run --vm $CODELAB/vm --network pod --keep | tail -2
qssh 'qcmctl pod status pallet-hello; ifconfig -l'
```

```console
  user    uid=1000 gid=1000
pallet: container pallet-hello exited with code 0
  user    uid=1000 gid=1000
pallet: container pallet-hello exited with code 0
FIELD        VALUE        
Name         pallet-hello
Pod ID       be6c1e43d438096ae97aa07f04f3be5d76bb0a2caac8a4ed174796ea8b8f2589
State        Ready
IP Address   172.17.0.2
Hostname     
Created      2026-11-30 12:17:48
Containers   1
             ----------------------------------------------------------------
Name         pallet-hello
Container ID e48875e7bcff1264ec3434bd22fbe96ffeabf4c9435ca7bec4c8f690c72c7aa6
State        Exited
enc0 lo0 pflog0 pfsync0 vtnet0 qcmgrbr0 epair4369a
```

The POD pod got its own address from 172.17.0.0/16 and an `epair` interface whose other end is attached to the
bridge `qcmgrbr0`. Remove it:

```bash
qssh 'qcmctl container remove pallet-hello; qcmctl pod remove pallet-hello; qcmctl image remove local/hello:v1; rm /tmp/pallet-hello.*'
```

## Let Pallet catch mistakes before the target does
Duration: 5:00

The QNX Containers guide lists caveats that break containers on the target. Make three of those mistakes in a copy
of the Palletfile: run as root, ship a setuid program, and make the program unreadable for anyone but its owner:

```bash
sed 's/user = "1000:1000"/user = "0:0"/' Palletfile.toml > broken.toml
cat >> broken.toml <<'EOF'

[[file]]
src = "hello"
dst = "/app/hello-suid"
mode = "4755"

[[file]]
src = "hello"
dst = "/app/hello-private"
mode = "0700"
owner = "1000:1000"
EOF
pallet check broken.toml
sed -i 's/user = "0:0"/user = "1001:1001"/' broken.toml
pallet check broken.toml
```

```console
[x86_64] check: 0 errors, 2 warnings, 4 notes
  warning PAL-W101 root-user: /: the container runs as root; QNX Containers do not stop a root process from affecting the host
  warning PAL-W102 setuid-ignored: /app/hello-suid: setuid/setgid bit (mode 4755) is ignored: qrunc runs the process as the container user, not the file owner
  info    PAL-I201 debug-info: /app/hello: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /app/hello-private: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /app/hello-suid: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /proc/boot/libgcc_s.so.1: carries 428693 bytes of debug sections; strip it to shrink the image
[x86_64] check: 1 errors, 1 warnings, 4 notes
  error   PAL-E005 unreadable-by-user: /app/hello-private: uid 1001 cannot read and execute it (mode 0700, owner 1000:1000)
  warning PAL-W102 setuid-ignored: /app/hello-suid: setuid/setgid bit (mode 4755) is ignored: qrunc runs the process as the container user, not the file owner
  info    PAL-I201 debug-info: /app/hello: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /app/hello-private: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /app/hello-suid: carries 1202 bytes of debug sections; strip it to shrink the image
  info    PAL-I201 debug-info: /proc/boot/libgcc_s.so.1: carries 428693 bytes of debug sections; strip it to shrink the image
```

As root nothing is unreadable, but the container would run with full rights on the host (PAL-W101), and the setuid
bit would be ignored because `qrunc` runs every process as the container user (PAL-W102). As uid 1001 the private
program cannot be executed, which makes the container fail to start (PAL-E005, an error: `pallet build` refuses to
write such an image). `pallet check --explain` lists every rule with its page in the QNX documentation.
`pallet check` also reads images built by Docker.

For a CI job or an AI coding agent, `--json` prints the same findings as one JSON document, each with the page of
the QNX documentation it comes from. The exit status stays 1 while an error remains:

```bash
pallet check broken.toml --json | python -c 'import json,sys; [print(f["code"], f["path"], f["doc"].rsplit("/", 1)[-1]) for i in json.load(sys.stdin)["images"] for f in i["findings"] if f["severity"] != "info"]'
```

```console
PAL-E005 /app/hello-private u_qtarget_03_create_qcontainer.html
PAL-W102 /app/hello-suid appendix_caveats.html
```

<aside class="positive">
The Pallet repository also has an agent skill, <code>skills/qnx-containers/SKILL.md</code>, in the format of the
<a href="https://github.com/qnx/qnx-agent-skills">qnx-agent-skills</a> repository: copy it into that repository's
<code>skills/</code> folder and a coding agent follows the same workflow as this codelab.
</aside>

## Troubleshooting
Duration: 3:00

| What you see | Why | What to do |
| --- | --- | --- |
| `pallet: error: QNX SDP not found` | The SDP environment is not loaded in this terminal. | `source ~/qnx800/qnxsdp-env.sh` |
| `pallet: error: mkqnximage not found` | Same as above. | `source ~/qnx800/qnxsdp-env.sh` |
| `ls` cannot find `qcmgr` (Check your host) | The QNX Containers package is not installed. | Add **QNX Containers** (`com.qnx.qnx800.target.containers.group`) in the QNX Software Center. |
| `pip` says the package requires a different Python | Python is older than 3.11. | Install Python 3.12 or use `uv`, as in Check your host. |
| `the VM in ... is already running` | A target from an earlier run is still up. | `pallet vm stop $CODELAB/vm`, then start it again. |
| `cannot reach root@127.0.0.1:2222 over ssh` | The target is not running, or another program uses port 2222. | `pallet vm start $CODELAB/vm`. If the port is taken, add `--port 2223` (`pallet run --vm` follows it) and change `-p 2222` in `qssh`. |
| `qcmgr is not running on 127.0.0.1:2222` | The target was not built with the Pallet snippets. | Build it with `pallet vm create`, or start `qrunc` and `qcmgr` as in `post_start.custom`. |
| `Request failed '[Jail operation failed]'` from `qcmctl pod create` | `jail` is missing on the target, so NONE and POD pods cannot be created. | Add `jail` to the image (`system_files.custom` does) or use `--network host`. |
| `PAL-E001 missing-library` | A library your program needs is in neither the image nor the SDP. | Install the SDP package that ships it, or add the file with `[[file]]`. |
| `qcmctl image import` fails for an image you ran before | Image, pod and container names must be unique. | Remove them as in "Do the same by hand", or let `pallet run` do it (it cleans up unless `--keep`). |

The target's own logs are in the QNX system logger: `qssh slog2info | tail -20` shows the last lines `qcmgr` and
`qrunc` wrote.

## Clean up
Duration: 1:00

Stop the virtual target and delete everything this codelab created:

```bash
pallet vm stop $CODELAB/vm
cd ~ && rm -rf $CODELAB
```

## What's next
Duration: 1:00

* Build for a Raspberry Pi 5 or another 64-bit ARM QNX target: compile with `qcc -Vgcc_ntoaarch64le`, set
  `arch = ["x86_64", "aarch64le"]` and `src = "{arch}/hello"`, and use `pallet run --target root@<pi>:22 --key <key>`
  on a target that runs `qcmgr`.
* Look at `examples/pulse-jitter` in the Pallet repository: a container that measures timer-pulse jitter and
  `MsgSend()` round trips with native QNX channels and pulses at real-time priority.
* Read the [QNX Containers user guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.containers.user_guide/topic/about.html),
  in particular the appendices on container configuration, networking and caveats.
