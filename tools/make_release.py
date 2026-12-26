"""Makes the two files for a release on GitHub: the exe, and the zip that the exe downloads.

    python tools/make_release.py
    python tools/make_release.py --tag v1.2-test1

The second is for a test release with that tag: its exe downloads the zip of that
release, where the normal exe downloads the latest one.

The exe has the version in its name, such as MinerAutoTune-1.2.exe. The zip always has
the same name, because every exe looks for that one.

They are made from the last commit, not from the files in the folder, so your own
settings and logs can't get in. Windows only. It uploads nothing.
"""
import argparse
import glob
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(PROJECT, "release")
EXE = "Miner AutoTune.exe"          # as it is installed; shortcuts open it by this name
ZIP = "MinerAutoTune.zip"           # launcher.cs downloads it by this name
LIST = "launcher/files.txt"         # maintenance.py deletes only the files in it
LATEST = "/releases/latest/download/"


def git(*args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=PROJECT,
                          check=True, capture_output=True).stdout


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", help="make a test release with this tag")
    tag = parser.parse_args().tag
    if tag and not re.fullmatch(r"v\d+(\.\d+)+-test\d+", tag):
        sys.exit("The tag of a test release looks like v1.2-test1.")
    if sys.platform != "win32":
        sys.exit("The exe can only be built on Windows.")
    if git("status", "--porcelain").strip():
        sys.exit("Commit your changes first: a release is made from the last commit.")
    os.makedirs(OUT, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(io.BytesIO(git("archive", "--format=zip", "HEAD"))) as committed:
            committed.extractall(folder)
            names = [name for name in committed.namelist() if not name.endswith("/")]
        source = os.path.join(folder, "launcher", "launcher.cs")
        with open(source, encoding="utf-8", newline="") as file:
            code = file.read()
        if tag:
            if code.count(LATEST) != 1:
                sys.exit("The download address was not found in launcher.cs.")
            with open(source, "w", encoding="utf-8", newline="") as file:
                file.write(code.replace(LATEST, f"/releases/download/{tag}/"))
        subprocess.run(["cmd", "/c", os.path.join(folder, "launcher", "build.cmd")], check=True)
        exe = os.path.join(folder, EXE)
        if not os.path.exists(exe):
            sys.exit("The exe was not built.")
        with open(source, "w", encoding="utf-8", newline="") as file:
            file.write(code)
        with zipfile.ZipFile(os.path.join(OUT, ZIP), "w", zipfile.ZIP_DEFLATED) as release:
            for name in [*names, EXE]:
                release.write(os.path.join(folder, name), name)
            release.writestr(LIST, "\n".join([*names, EXE, LIST]) + "\n")
        version = re.search(r'AssemblyVersion\("(\d+\.\d+(\.[1-9]\d*)?)', code).group(1)
        for old in glob.glob(os.path.join(glob.escape(OUT), "MinerAutoTune-*.exe")):
            os.remove(old)
        name = f"MinerAutoTune-{tag[1:] if tag else version}.exe"
        shutil.copy(exe, os.path.join(OUT, name))
    print(f"Version {version}, commit {git('rev-parse', '--short', 'HEAD').decode().strip()}, "
          f"{len(names)} files and {name}, in {OUT}")
    if tag:
        print(f"This exe downloads the test release {tag}.")


if __name__ == "__main__":
    main()
