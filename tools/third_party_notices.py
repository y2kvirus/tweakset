"""Write THIRD_PARTY_NOTICES.md from the packages installed for the build.

build.ps1 runs this before PyInstaller, so the notices always match the
pinned versions that go into dist\\Tweakset\\. Each bundled package's own
license files are copied in full, plus Python's LICENSE.txt (which covers
the Tcl/Tk, OpenSSL, libffi, zlib and other libraries the Windows Python
build ships). Usage: python tools/third_party_notices.py [output path]"""
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Everything PyInstaller bundles into _internal\ besides Python itself.
BUNDLED = ("customtkinter", "darkdetect", "packaging", "pystray", "six", "pillow", "psutil", "nvidia-ml-py")
# Not bundled as a library, but its bootloader runs every exe.
BOOTLOADER = "pyinstaller"

NOTES = {
    "pystray": "LGPL-3.0. Shipped as plain .py files in _internal\\pystray\\, so it can be replaced "
               "with a modified version. Source: https://github.com/moses-palmer/pystray",
    "pyinstaller": "GPL-2.0-or-later with the bootloader exception, which allows the bootloader in "
                   "each exe to be used with any license.",
}
LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")


def license_files(dist):
    out = []
    for f in dist.files or ():
        name = Path(str(f)).name.upper()
        in_dist_info = ".dist-info" in str(f)
        if in_dist_info and (name.startswith(LICENSE_NAMES) or "/licenses/" in str(f).replace("\\", "/")):
            path = Path(dist.locate_file(f))
            if path.is_file() and path not in out:
                out.append(path)
    return out


def section(name, note=None):
    dist = metadata.distribution(name)
    meta = dist.metadata
    lic = meta.get("License-Expression") or meta.get("License") or "see below"
    if len(lic) > 80:
        lic = lic.splitlines()[0][:80]
    lines = [f"## {meta['Name']} {dist.version}", "", f"License: {lic}"]
    url = meta.get("Home-page") or next((u.split(",", 1)[1].strip() for u in meta.get_all("Project-URL") or ()
                                         if "," in u), "")
    if url:
        lines.append(f"Project: {url}")
    if note:
        lines += ["", note]
    files = license_files(dist)
    if not files:
        lines += ["", "(The package ships no license file; its metadata names the license above.)"]
    for path in files:
        lines += ["", f"### {path.name}", "", "```", path.read_text(encoding="utf-8", errors="replace").strip(), "```"]
    return lines


def main(argv):
    out = Path(argv[1]) if len(argv) > 1 else ROOT / "THIRD_PARTY_NOTICES.md"
    lines = ["# Third-party notices", "",
             "Tweakset's release bundles the software below. Each keeps its own license, copied here in full.",
             ""]
    for name in BUNDLED:
        lines += section(name, NOTES.get(name)) + [""]
    lines += section(BOOTLOADER, NOTES[BOOTLOADER]) + [""]
    py_license = Path(sys.base_prefix) / "LICENSE.txt"
    lines += [f"## Python {sys.version.split()[0]}", "",
              "License: PSF-2.0. The Python runtime and the libraries its Windows build includes "
              "(Tcl/Tk, OpenSSL, libffi, zlib, bzip2, xz, expat, mpdecimal, zstd and others)."]
    if py_license.is_file():
        lines += ["", "```", py_license.read_text(encoding="utf-8", errors="replace").strip(), "```"]
    else:
        lines += ["", "(LICENSE.txt not found next to this Python; see https://docs.python.org/3/license.html)"]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
