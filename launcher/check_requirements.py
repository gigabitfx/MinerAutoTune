"""Finds out which packages the program still needs.

minerautotune.py runs this, and so does the exe of older versions.

    python check_requirements.py             prints what is missing, one per line
    python check_requirements.py --install   installs requirements.txt

The first exits with OK, MISSING or NO_TKINTER, the second with pip's own code.
"""
import importlib.util
import os
import re
import subprocess
import sys
from importlib import metadata

OK, MISSING, NO_TKINTER = 0, 10, 11     # minerautotune.py knows these too
FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "requirements.txt")


def has_pip():
    return importlib.util.find_spec("pip") is not None


def lines():
    with open(FILE, encoding="utf-8") as file:
        for line in file:
            line = line.split("#")[0].strip()
            if line:
                yield line


def problem(line):
    """What is wrong with one requirement, in words, or None."""
    try:
        from pip._vendor.packaging.requirements import Requirement
    except ImportError:                 # no pip: only look whether the package is there
        if ";" in line:
            return None                 # may not be meant for this system
        name, wanted = re.match(r"[\w.-]+", line).group(), None
    else:
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            return None
        name, wanted = requirement.name, requirement.specifier
    try:
        version = metadata.version(name)
    except metadata.PackageNotFoundError:
        return name
    if wanted and not wanted.contains(version, prereleases=True):
        return "{} {} (has {})".format(name, wanted, version)
    return None


def check():
    if importlib.util.find_spec("_tkinter") is None:
        return NO_TKINTER
    missing = [found for found in map(problem, lines()) if found]
    print("\n".join(missing))
    return MISSING if missing else OK


def install():
    def python(*args):
        return subprocess.call([sys.executable, "-X", "utf8", "-m", *args])

    if not has_pip():
        print("Setting up pip...", flush=True)
        # Without rights to Python's own folder, for this user only.
        if python("ensurepip") and python("ensurepip", "--user"):
            return 1
    return python("pip", "install", "--disable-pip-version-check", "--no-input",
                  "--no-warn-script-location", "--progress-bar", "off", "-r", FILE)


if __name__ == "__main__":
    sys.exit(install() if "--install" in sys.argv else check())
