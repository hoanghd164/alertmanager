#!/usr/bin/env python3
"""
Build tgalert_<version>_<arch>.deb for Ubuntu 22.04 (and other Debian-family systems with
Python >= 3.9). Works on macOS or Linux: no dpkg-deb needed (a .deb is an `ar` archive of
debian-binary + control.tar.gz + data.tar.gz, written here directly).

    python3 packaging/build_deb.py                    # amd64, wheels bundled (offline install)
    python3 packaging/build_deb.py --arch arm64
    python3 packaging/build_deb.py --version 1.2.0
    python3 packaging/build_deb.py --no-wheels        # smaller; the server then needs Internet for pip

Output: dist/tgalert_<version>_<arch>.deb
"""
import argparse
import glob
import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PKG = "tgalert"
PY_TARGET = "3.10"        # Ubuntu 22.04

PLATFORMS = {
    "amd64": ["manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux_2_28_x86_64",
              "manylinux_2_5_x86_64", "manylinux1_x86_64", "linux_x86_64"],
    "arm64": ["manylinux2014_aarch64", "manylinux_2_17_aarch64", "manylinux_2_28_aarch64", "linux_aarch64"],
}

CODE_FILES = ["run.py", "web.py", "projects.py", "rulefmt.py", "store.py", "requirements.txt"]
CODE_DIRS = {"web": "web", "demo": "demo", "docs": "docs"}
DOC_FILES = ["README.md", "README.vi.md"]
SKIP = ("__pycache__", ".DS_Store", ".pyc", ".tmp", ".bak")


def skipped(path):
    return any(part in path for part in SKIP)


def download_wheels(arch, dest):
    os.makedirs(dest, exist_ok=True)
    if glob.glob(os.path.join(dest, "*.whl")):
        return True
    cmd = [sys.executable, "-m", "pip", "download", "-q", "-d", dest, "--only-binary=:all:",
           "--python-version", PY_TARGET, "--implementation", "cp", "--abi", "cp310", "--abi", "abi3",
           "--abi", "none", "-r", os.path.join(ROOT, "requirements.txt")]
    for plat in PLATFORMS[arch] + ["any"]:
        cmd += ["--platform", plat]
    try:
        subprocess.run(cmd, check=True, timeout=600)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
        print(f"warning: could not download wheels ({e}); building without them", file=sys.stderr)
        return False


class Tree:
    """Files of the data.tar: path -> (kind, mode, payload)."""
    def __init__(self):
        self.entries = {}

    def _parents(self, path):
        parts = path.strip("/").split("/")[:-1]
        for i in range(1, len(parts) + 1):
            d = "/".join(parts[:i])
            self.entries.setdefault(d, ("dir", 0o755, None))

    def add_file(self, path, data, mode=0o644):
        path = path.strip("/")
        self._parents(path)
        self.entries[path] = ("file", mode, data)

    def add_dir(self, path):
        self.entries.setdefault(path.strip("/"), ("dir", 0o755, None))
        self._parents(path)

    def add_tree(self, src, dest, executable=()):
        if not os.path.isdir(src):
            sys.exit(f"error: source directory not found: {src}  (case matters on Linux)")
        for base, dirs, files in os.walk(src):
            dirs[:] = sorted(d for d in dirs if not skipped(d))
            rel = os.path.relpath(base, src)
            target = dest if rel == "." else f"{dest}/{rel}"
            self.add_dir(target)
            for f in sorted(files):
                if skipped(f):
                    continue
                mode = 0o755 if f in executable else 0o644
                with open(os.path.join(base, f), "rb") as fh:
                    self.add_file(f"{target}/{f}", fh.read(), mode)


def make_tar(entries, mtime):
    """Deterministic gzip'd GNU tar with root:root ownership; paths start with './'."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tar:
        def meta(name, kind, mode, size=0):
            ti = tarfile.TarInfo("./" + name if name else ".")
            ti.type = tarfile.DIRTYPE if kind == "dir" else tarfile.REGTYPE
            ti.mode, ti.uid, ti.gid, ti.uname, ti.gname, ti.mtime, ti.size = mode, 0, 0, "root", "root", mtime, size
            return ti
        tar.addfile(meta("", "dir", 0o755))
        for name in sorted(entries):
            kind, mode, data = entries[name]
            if kind == "dir":
                tar.addfile(meta(name, "dir", mode))
            else:
                tar.addfile(meta(name, "file", mode, len(data)), io.BytesIO(data))
    gz = io.BytesIO()
    with gzip.GzipFile(fileobj=gz, mode="wb", mtime=mtime, compresslevel=9) as g:
        g.write(buf.getvalue())
    return gz.getvalue()


def ar_member(name, data, mtime):
    hdr = (f"{name + '/':<16}{mtime:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n").encode()
    assert len(hdr) == 60, len(hdr)
    return hdr + data + (b"\n" if len(data) % 2 else b"")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arch", default="amd64", choices=sorted(PLATFORMS))
    ap.add_argument("--version")
    ap.add_argument("--no-wheels", action="store_true")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    a = ap.parse_args()

    version = a.version or open(os.path.join(ROOT, "VERSION")).read().strip()
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH", time.time()))

    wheels_dir = os.path.join(HERE, f"wheels-{a.arch}")
    have_wheels = False if a.no_wheels else download_wheels(a.arch, wheels_dir)
    arch = a.arch if have_wheels else "all"

    t = Tree()
    # --- application, read-only
    for f in CODE_FILES + DOC_FILES:
        if not os.path.isfile(os.path.join(ROOT, f)):
            sys.exit(f"error: source file not found: {f}  (case matters on Linux)")
    for f in CODE_FILES:
        t.add_file(f"opt/{PKG}/{f}", open(os.path.join(ROOT, f), "rb").read(), 0o755 if f.endswith(".py") and f in ("run.py", "web.py") else 0o644)
    for src, dst in CODE_DIRS.items():
        t.add_tree(os.path.join(ROOT, src), f"opt/{PKG}/{dst}")
    for f in DOC_FILES:
        t.add_file(f"opt/{PKG}/{f}", open(os.path.join(ROOT, f), "rb").read())
    t.add_file(f"opt/{PKG}/VERSION", (version + "\n").encode())
    t.add_tree(os.path.join(ROOT, "config", "test"), f"opt/{PKG}/share/config-test")
    if have_wheels:
        for w in sorted(glob.glob(os.path.join(wheels_dir, "*.whl"))):
            t.add_file(f"opt/{PKG}/wheels/{os.path.basename(w)}", open(w, "rb").read())
    # --- command, units, defaults, docs
    t.add_file("usr/bin/tgalert", open(os.path.join(HERE, "tgalert"), "rb").read(), 0o755)
    t.add_file("lib/systemd/system/tgalert.service", open(os.path.join(HERE, "tgalert.service"), "rb").read())
    t.add_file("lib/systemd/system/tgalert-web.service", open(os.path.join(HERE, "tgalert-web.service"), "rb").read())
    t.add_file("etc/default/tgalert", open(os.path.join(HERE, "tgalert.default"), "rb").read())
    t.add_file(f"usr/share/doc/{PKG}/copyright", open(os.path.join(HERE, "copyright"), "rb").read())
    t.add_file(f"usr/share/doc/{PKG}/README.md", open(os.path.join(ROOT, "README.md"), "rb").read())

    files = {k: v for k, v in t.entries.items() if v[0] == "file"}
    installed_kb = max(1, sum(len(v[2]) for v in files.values()) // 1024 + 1)
    md5s = "".join(f"{hashlib.md5(v[2]).hexdigest()}  {k}\n" for k, v in sorted(files.items()))

    control = f"""Package: {PKG}
Version: {version}
Architecture: {arch}
Maintainer: Ha Dang Hoang <hoanghd@gmail.com>
Installed-Size: {installed_kb}
Depends: python3 (>= 3.9), python3-venv, adduser, util-linux, systemd
Recommends: nginx
Section: admin
Priority: optional
Homepage: https://stacklab.vn
Description: Prometheus to Telegram alert engine with a web console
 Polls Prometheus with your rules, keeps alert state (verify, bands, silences,
 flapping, digest), sends Telegram messages, and ships a bilingual (EN/VI) web
 console to edit rules and settings. Runs as the unprivileged user "tgalert".
 Config /etc/tgalert, data /var/lib/tgalert, logs /var/log/tgalert.
 Commands: tgalert help.
""".encode()

    ctrl = {"control": (control, 0o644), "md5sums": (md5s.encode(), 0o644),
            "conffiles": (b"/etc/default/tgalert\n", 0o644)}
    for s in ("postinst", "prerm", "postrm"):
        ctrl[s] = (open(os.path.join(HERE, s), "rb").read(), 0o755)
    ctrl_entries = {k: ("file", m, d) for k, (d, m) in ctrl.items()}

    control_tgz = make_tar(ctrl_entries, mtime)
    data_tgz = make_tar(t.entries, mtime)

    os.makedirs(a.out, exist_ok=True)
    out = os.path.join(a.out, f"{PKG}_{version}_{arch}.deb")
    with open(out, "wb") as f:
        f.write(b"!<arch>\n")
        f.write(ar_member("debian-binary", b"2.0\n", mtime))
        f.write(ar_member("control.tar.gz", control_tgz, mtime))
        f.write(ar_member("data.tar.gz", data_tgz, mtime))
    print(f"built {out}  ({os.path.getsize(out) / 1024 / 1024:.1f} MB, {len(files)} files, arch {arch}, "
          f"wheels {'bundled' if have_wheels else 'NOT bundled'})")


if __name__ == "__main__":
    main()
