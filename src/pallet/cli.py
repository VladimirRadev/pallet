"""Command line: pallet build | check | inspect | run | vm."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from . import __version__
from .build import assemble
from .check import GUIDE, RULES, check, has_errors
from .elf import ElfError
from .oci import ImageError, read_image, write_image
from .sbom import make_sbom
from .sdp import Sdp, SdpError
from .spec import NETWORK_MODES, RunSpec, SpecError, load_spec
from .target import Target, TargetError, run_image
from .vm import VmError
from . import vm

ERRORS = (SpecError, SdpError, ImageError, ElfError, TargetError, VmError, OSError, subprocess.CalledProcessError)


def image_path(spec, arch: str, out: Path | None = None) -> Path:
    return (out or spec.base_dir / "out") / f"{spec.name.rsplit('/', 1)[-1]}-{arch}.oci.tar"


def _rel(p) -> str:
    """Path relative to the current directory when it is below it (shorter output)."""
    try:
        return str(Path(p).absolute().relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def _print_findings(prefix: str, findings) -> None:
    counts = {s: sum(f.severity == s for f in findings) for s in ("error", "warning", "info")}
    print(f"{prefix} check: {counts['error']} errors, {counts['warning']} warnings, {counts['info']} notes")
    for f in findings:
        print(f"  {f}")


def cmd_build(args) -> int:
    spec = load_spec(args.file)
    sdp = Sdp.locate(args.sdp)
    print(f"pallet {__version__}: QNX SDP {sdp.nto_version} at {sdp.root} ({sdp.baseline() or 'baseline unknown'})")
    status = 0
    for arch in args.arch or spec.arches:
        layout = assemble(spec, sdp, arch)
        p = f"[{arch}]"
        from_sdp = [e for e in layout.entries if e.origin == "sdp" and e.kind == "file"]
        print(f"{p} {len(layout.entries)} entries; {len(from_sdp)} files resolved from the SDP:")
        for e in from_sdp:
            pkg = f"{e.package.id} {e.package.version}" if e.package else "unknown package"
            print(f"  {e.path:<32} {pkg:<62} {e.reason}")
        findings = check(layout, spec.config.user, spec.config.entrypoint + spec.config.cmd, spec.run)
        _print_findings(p, findings)
        if has_errors(findings):
            print(f"{p} not written: fix the errors above")
            status = 1
            continue
        info = write_image(layout, spec.config, spec.ref, image_path(spec, arch, args.out))
        sbom = info.path.with_name(info.path.name.removesuffix(".oci.tar") + ".spdx.json")
        sbom.write_text(json.dumps(make_sbom(layout, info, sdp), indent=1, sort_keys=True) + "\n")
        print(f"{p} wrote {_rel(info.path)} ({info.size} bytes), image {info.ref}, manifest {info.manifest_digest}")
        print(f"{p} wrote {_rel(sbom)}")
    return status


def cmd_check(args) -> int:
    path = Path(args.file)
    if path.suffix == ".toml":
        spec = load_spec(path)
        sdp = Sdp.locate(args.sdp)
        findings = {a: check(assemble(spec, sdp, a), spec.config.user, spec.config.entrypoint + spec.config.cmd,
                             spec.run) for a in spec.arches}
    else:
        img = read_image(path)
        findings = {img.layout.arch: check(img.layout, img.user, img.argv)}
    status = 1 if any(has_errors(f) for f in findings.values()) else 0
    if args.json:  # one JSON document on stdout, for CI jobs and coding agents
        doc = {"pallet": __version__, "source": str(path), "status": status, "images": [
            {"arch": arch, **{k: sum(x.severity == s for x in f) for k, s in
                              (("errors", "error"), ("warnings", "warning"), ("notes", "info"))},
             "findings": [{"code": x.code, "severity": x.severity, "rule": RULES[x.code][1], "path": x.path,
                           "message": x.message, "doc": x.doc} for x in f]} for arch, f in findings.items()]}
        if args.explain:
            doc["rules"] = [{"code": c, "severity": s, "rule": n, "doc": GUIDE + p if p else ""}
                            for c, (s, n, p) in RULES.items()]
        print(json.dumps(doc, indent=1))
        return status
    for arch, f in findings.items():
        _print_findings(f"[{arch}]", f)
    if args.explain:
        for code, (sev, name, page) in RULES.items():
            print(f"{code} {sev:<7} {name:<24} {GUIDE + page if page else ''}")
    return status


def cmd_inspect(args) -> int:
    img = read_image(args.image)
    c = img.config.get("config", {})
    print(f"image     {img.ref}\nmanifest  {img.manifest_digest}\narch      {img.layout.arch} "
          f"(OCI {img.config.get('architecture')}/{img.config.get('os')})\nuser      {c.get('User', '(not set)')}\n"
          f"command   {' '.join(img.argv) or '(none)'}\nenv       {' '.join(c.get('Env', [])) or '(none)'}")
    for e in img.layout.entries:
        kind = {"dir": "d", "symlink": "l", "file": "-"}[e.kind]
        link = f" -> {e.link}" if e.link else ""
        elf = img.layout.elf.get(e.path)
        note = f"  [{elf.machine}{', needs ' + ' '.join(elf.needed) if elf.needed else ''}]" if elf else ""
        print(f"{kind}{e.mode & 0o7777:04o} {e.uid:>5}:{e.gid:<5} {e.size:>9} {e.path}{link}{note}")
    return 0


def _target(args) -> Target:
    if args.vm:
        st = vm.state(Path(args.vm))
        known = Path(args.vm).absolute() / "known_hosts"
        return Target("127.0.0.1", st["port"], "root", st["key"],
                      [f"UserKnownHostsFile={known}", "StrictHostKeyChecking=accept-new"])
    return Target.parse(args.target, key=args.key)


def cmd_run(args) -> int:
    source = Path(args.source)
    mounts = {}
    for m in args.mount:
        c, sep, h = m.partition("=")
        if not sep or not c.startswith("/") or not h.startswith("/"):
            raise SpecError(f"--mount {m!r} must be CONTAINER_PATH=HOST_PATH with absolute paths")
        mounts[c] = h
    if args.user and not re.fullmatch(r"\d+(:\d+)?", args.user):
        raise SpecError(f"--user {args.user!r} must be a numeric UID or UID:GID, e.g. 1000:1000")
    if source.suffix == ".toml":
        spec = load_spec(source)
        arch = args.arch or spec.arches[0]
        image, ref = image_path(spec, arch), spec.ref
        if not image.is_file():
            raise SpecError(f"{image} does not exist; run 'pallet build -f {source}' first")
        run = RunSpec(args.network or spec.run.network, {**spec.run.mounts, **mounts})
    else:
        img = read_image(source, args.arch)
        image, ref = source, args.name or img.ref
        if not ref:
            raise ImageError(f"{source} carries no image name; pass --name registry/repo:tag")
        run = RunSpec(args.network or "none", mounts)
    return run_image(_target(args), _rel(image), ref, run, user=args.user, timeout=args.timeout, keep=args.keep)


def cmd_vm(args) -> int:
    d = Path(args.dir)
    if args.vm_cmd == "create":
        key = vm.create(d, Path(args.key) if args.key else None)
        print(f"pallet: QNX 8.0 x86_64 image built in {d}; root ssh key {key}\nnext: pallet vm start {d}")
    elif args.vm_cmd == "start":
        pid = vm.start(d, args.port)
        print(f"pallet: QNX target booted (QEMU pid {pid}); ssh on 127.0.0.1:{args.port}, "
              f"key {vm.state(d)['key']}\nnext: pallet run --vm {d}")
    else:
        print("pallet: VM stopped" if vm.stop(d) else "pallet: VM was not running")
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pallet", description="Reproducible QNX 8.0 container images from the QNX SDP, "
                                 "without Docker or root.")
    ap.add_argument("--version", action="version", version=f"pallet {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="build OCI image tarballs and SBOMs from a Palletfile")
    b.add_argument("-f", "--file", default="Palletfile.toml")
    b.add_argument("--arch", action="append", help="build only this arch (repeatable)")
    b.add_argument("--out", type=Path, help="output directory (default: out/ next to the Palletfile)")
    b.add_argument("--sdp", help="QNX SDP root or $QNX_TARGET (default: $QNX_TARGET, then ~/qnx800)")
    b.set_defaults(func=cmd_build)

    c = sub.add_parser("check", help="lint a Palletfile or any QNX OCI image tarball")
    c.add_argument("file", nargs="?", default="Palletfile.toml")
    c.add_argument("--sdp")
    c.add_argument("--explain", action="store_true", help="also list every rule and its QNX documentation page")
    c.add_argument("--json", action="store_true", help="print the findings as one JSON document (for CI and agents)")
    c.set_defaults(func=cmd_check)

    i = sub.add_parser("inspect", help="show the config and files of an image tarball")
    i.add_argument("image")
    i.set_defaults(func=cmd_inspect)

    r = sub.add_parser("run", help="import and run an image on a QNX target with qcmctl, over ssh")
    r.add_argument("source", nargs="?", default="Palletfile.toml", help="Palletfile (after build) or image tarball")
    r.add_argument("--arch", help="which arch to run: of a Palletfile build, or of a multi-platform tarball "
                   "(default: the first)")
    r.add_argument("--vm", help="a VM directory made by 'pallet vm create' (sets target and key)")
    r.add_argument("--target", default="root@127.0.0.1:2222", help="user@host[:port] (default %(default)s)")
    r.add_argument("--key", help="ssh private key")
    r.add_argument("--network", choices=sorted(NETWORK_MODES), help="override the Palletfile [run] network")
    r.add_argument("--mount", action="append", default=[], metavar="CONTAINER=HOST", help="add a path mapping")
    r.add_argument("--user", metavar="UID[:GID]", help="override the image user (run_as_user)")
    r.add_argument("--name", help="image name:tag when running a tarball that has none")
    r.add_argument("--timeout", type=float, default=60, help="seconds to wait for the container to exit")
    r.add_argument("--keep", action="store_true", help="leave the container, pod and image on the target")
    r.set_defaults(func=cmd_run)

    v = sub.add_parser("vm", help="a QEMU x86_64 QNX 8.0 target with the container stack (no root needed)")
    vsub = v.add_subparsers(dest="vm_cmd", required=True)
    vc = vsub.add_parser("create", help="build the image with mkqnximage and the Pallet snippets")
    vc.add_argument("dir")
    vc.add_argument("--key", help="existing ssh private key (default: generate DIR/id_ed25519)")
    vs = vsub.add_parser("start", help="boot it in the background")
    vs.add_argument("dir")
    vs.add_argument("--port", type=int, default=2222, help="host port forwarded to the target's ssh")
    vt = vsub.add_parser("stop", help="stop it")
    vt.add_argument("dir")
    v.set_defaults(func=cmd_vm)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.func(args)
    except ERRORS as e:
        print(f"pallet: error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
