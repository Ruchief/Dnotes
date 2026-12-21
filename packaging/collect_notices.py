"""Collect the licenses supplied with the frozen runtime dependencies."""

import sys
from importlib.metadata import distribution
from pathlib import Path
from shutil import copy2

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def collect(destination: Path) -> None:
    # Setuptools is included by the frozen importlib metadata runtime hook.
    dependencies = ["setuptools", *(distribution("dnotes").requires or ())]
    seen = set()
    inventory = []
    while dependencies:
        req = Requirement(dependencies.pop())
        name = canonicalize_name(req.name)
        if name in seen or (req.marker and not req.marker.evaluate({"extra": ""})):
            continue
        wheel = distribution(req.name)
        seen.add(name)
        dependencies.extend(wheel.requires or ())
        inventory.append(f"{wheel.metadata['Name']} {wheel.version}")
        for entry in wheel.files or ():
            if ".." in entry.parts or len(entry.parts) < 2:
                continue
            label = entry.name.upper()
            if not any(word in label for word in ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT")):
                continue
            if entry.suffix.lower() in (".py", ".pyc", ".pyd", ".dll", ".lib"):
                continue
            source = Path(wheel.locate_file(entry))
            if not source.is_file():
                continue
            target = destination / name / Path(*entry.parts[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            copy2(source, target)
    bootloader = distribution("pyinstaller")
    inventory.append(f"PyInstaller bootloader {bootloader.version}")
    for entry in bootloader.files or ():
        if entry.name in ("COPYING.txt", "LICENSE"):
            copy2(bootloader.locate_file(entry), destination / "PyInstaller-LICENSE.txt")
            break
    copy2(Path(sys.base_prefix) / "LICENSE.txt", destination / "CPython-LICENSE.txt")
    inventory.append(f"CPython {sys.version.split()[0]}")
    (destination / "runtime-components.txt").write_text(
        "\n".join(sorted(inventory, key=str.lower)) + "\n", encoding="utf-8",
    )


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
