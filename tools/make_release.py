"""Makes the zip file for a release on GitHub.

    python tools/make_release.py

The zip always has the same name, because installed copies look for that one. It is made
from the last commit, not from the files in the folder, so your own settings and logs
can't get in. It uploads nothing.
"""
import io
import os
import re
import subprocess
import sys
import zipfile

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(PROJECT, "release")
ZIP = "MinerAutoTune.zip"
LIST = "launcher/files.txt"         # maintenance.py deletes only the files in it
# No longer in the program, but still in the folders of copies that were updated.
OLD = ("Miner AutoTune.exe", "startup.py", "launcher/build.cmd", "launcher/download.cs",
       "launcher/setup.cs", "launcher/update.cs")


def git(*args):
    return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=PROJECT,
                          check=True, capture_output=True).stdout


def main():
    if git("status", "--porcelain").strip():
        sys.exit("Commit your changes first: a release is made from the last commit.")
    os.makedirs(OUT, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(git("archive", "--format=zip", "HEAD"))) as committed:
        code = committed.read("launcher/launcher.cs").decode("utf-8")
        files = [(entry, committed.read(entry)) for entry in committed.infolist() if not entry.is_dir()]
    names = [entry.filename for entry, _ in files]
    with zipfile.ZipFile(os.path.join(OUT, ZIP), "w", zipfile.ZIP_DEFLATED) as release:
        for entry, content in files:
            release.writestr(entry, content, zipfile.ZIP_DEFLATED)
        release.writestr(LIST, "\n".join([*names, *OLD, LIST]) + "\n")
    version = re.search(r'AssemblyVersion\("(\d+\.\d+(\.[1-9]\d*)?)', code).group(1)
    print(f"Version {version}, commit {git('rev-parse', '--short', 'HEAD').decode().strip()}, "
          f"{len(names)} files, in {OUT}")


if __name__ == "__main__":
    main()
