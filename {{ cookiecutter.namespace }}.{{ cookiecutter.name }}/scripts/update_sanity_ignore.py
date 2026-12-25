"""Keep the GPL license exceptions for ansible-test sanity up to date.

ansible-test expects a GPLv3 header in every module. This collection has another
license, so each module without such a header needs an entry in one ignore file
per ansible-core version. ansible-test also rejects entries that are not needed.

All other lines of the ignore files are left alone.
"""

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULE = "validate-modules:missing-gplv3-license"
FIX_COMMAND = "uv run noxfile.py -e sanity-ignore"


def has_gpl_header(module: Path) -> bool:
    """Look for the GPLv3 header the way validate-modules does."""
    header = "\n".join(module.read_text(encoding="utf-8").split("\n")[:20])
    return "GNU General Public License" in header and ("version 3" in header or "v3.0" in header)


def is_module_path(path: str) -> bool:
    """Tell whether a path, existing or not, is one this script writes entries for."""
    return (
        path.startswith("plugins/modules/")
        and path.endswith(".py")
        and not path.endswith("/__init__.py")
    )


def modules_needing_entry(root: Path) -> list[str]:
    """Return the paths of the modules without a GPLv3 header."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.glob("plugins/modules/**/*")
        if is_module_path(path.relative_to(root).as_posix())
        # validate-modules skips symlinks that start with an underscore (old module names).
        and not (path.name.startswith("_") and path.is_symlink())
        and not has_gpl_header(path)
    )


def supported_versions(root: Path) -> list[str]:
    """Return the ansible-core versions that ansible-test sanity runs for."""
    config = tomllib.loads((root / "antsibull-nox.toml").read_text(encoding="utf-8"))
    versions = config["sessions"]["ansible_test_sanity"]
    major, first = versions["min_version"].split(".")
    last = versions["max_version"].split(".")[1]
    return [f"{major}.{minor}" for minor in range(int(first), int(last) + 1)]


def updated_lines(lines: list[str], modules: list[str]) -> list[str]:
    """Return the lines of an ignore file with exactly the needed own entries.

    Own entries are lines without a comment for our rule and a Python module. All
    other lines belong to the user and stay. A commented line for our rule also
    replaces our entry for the same module.
    """
    covered = {
        fields[0]
        for line in lines
        if "#" in line and (fields := line.partition("#")[0].split())[1:] == [RULE]
    }
    missing = [module for module in modules if module not in covered]
    result = []
    for line in lines:
        fields = line.split()
        if "#" in line or fields[1:] != [RULE] or not is_module_path(fields[0]):
            result.append(line)
        elif fields[0] in missing:
            result.append(line)
            missing.remove(fields[0])
    return result + [f"{module} {RULE}" for module in missing]


def update(root: Path, *, check: bool) -> list[Path]:
    """Update the ignore files and return those that were out of date.

    With check, nothing is written.
    """
    modules = modules_needing_entry(root)
    outdated = []
    for version in supported_versions(root):
        path = root / "tests" / "sanity" / f"ignore-{version}.txt"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        new_lines = updated_lines(lines, modules)
        if new_lines == lines:
            continue
        outdated.append(path)
        if check:
            continue
        if new_lines:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(f"{line}\n" for line in new_lines), encoding="utf-8")
        else:
            path.unlink()
    return outdated


def main() -> int:
    """Run the update and return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("--check", action="store_true", help="only report outdated files")
    check = parser.parse_args().check

    outdated = update(ROOT, check=check)
    for path in outdated:
        print(f"{'Outdated' if check else 'Updated'}: {path.relative_to(ROOT).as_posix()}")
    if check and outdated:
        print(f"Run `{FIX_COMMAND}` and commit the result.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
