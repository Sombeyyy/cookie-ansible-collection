"""Derive the changelog entries and the next version of a release from git."""

import ast
import re
import subprocess
import warnings
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import ClassVar

import yaml

VERSION_TAG = re.compile(r"(\d+)\.(\d+)\.(\d+)", re.ASCII)
HEADER = re.compile(
    r"(?P<type>[A-Za-z][\w-]*)(?:\((?P<scope>[^()]*)\))?(?P<breaking>!)?: +(?P<text>\S.*)"
)
BREAKING_FOOTER = re.compile(r"BREAKING[ -]CHANGE:(?:\s|$)")
FOOTER = re.compile(r"(?:BREAKING CHANGE|[\w-]+)(?:: | #)")
SECTIONS = {"feat": "minor_changes", "fix": "bugfixes"}

MAJOR_SECTIONS = {"breaking_changes", "removed_features"}
MINOR_SECTIONS = {"major_changes", "minor_changes", "deprecated_features"}

FRAGMENTS = "changelogs/fragments/"
# The plugin types for which antsibull-changelog lists new plugins by itself.
PLUGIN_DIRECTORIES = (
    *(
        f"plugins/{name}"
        for name in (
            "become",
            "cache",
            "callback",
            "cliconf",
            "connection",
            "filter",
            "httpapi",
            "inventory",
            "lookup",
            "modules",
            "netconf",
            "shell",
            "strategy",
            "test",
            "vars",
        )
    ),
    "extensions/eda/plugins/event_filter",
    "extensions/eda/plugins/event_source",
)
# In the order in which they are searched for documentation.
PLUGIN_SUFFIXES = (".py", ".yml", ".yaml", ".ps1")
ARGUMENT_SPECS = ("argument_specs.yml", "argument_specs.yaml")
SYMLINK_MODE = "120000"
# What reading a broken file raises; PyYAML lets several built-in errors through.
UNREADABLE = (
    ArithmeticError,
    AttributeError,
    LookupError,
    OSError,
    RecursionError,
    SyntaxError,
    TypeError,
    ValueError,
    yaml.YAMLError,
)


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    body: str
    added: tuple[str, ...]


@dataclass(frozen=True)
class Change:
    section: str
    text: str


@dataclass(frozen=True)
class NewObject:
    """A module, plugin or role; path is the file that defines it."""

    path: str
    name: str
    version_added: str | None


class _Loader(yaml.SafeLoader):
    """Read floats as text, so that a version such as 2.10 stays as written."""

    yaml_implicit_resolvers: ClassVar = {
        first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:float"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
        encoding="utf-8",
        # File names need not be valid UTF-8.
        errors="surrogateescape",
    )
    return result.stdout


def _has_commits(root: Path) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    return result.returncode == 0


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in VERSION_TAG.match(version).groups())


def last_release(root: Path) -> str | None:
    """Return the highest version tag that is part of the history of HEAD."""
    if not _has_commits(root):
        return None
    tags = _git(root, "tag", "--merged", "HEAD").splitlines()
    return max(filter(VERSION_TAG.fullmatch, tags), key=_version_key, default=None)


def read_commits(root: Path, since: str | None) -> list[Commit]:
    """Return the commits after the tag since, or all of them, oldest first and without merges."""
    if not _has_commits(root):
        return []
    revisions = "HEAD" if since is None else f"refs/tags/{since}..HEAD"
    # With -z every commit is exactly three NUL-terminated fields.
    log = _git(
        root,
        "log",
        "-z",
        "--no-merges",
        "--reverse",
        "--topo-order",
        "--no-show-signature",
        "--format=%H%x00%s%x00%b",
        revisions,
        "--",
    ).split("\0")
    return [
        Commit(sha, subject, body, _added_files(root, sha))
        for sha, subject, body in zip(log[0::3], log[1::3], log[2::3], strict=False)
    ]


def _added_files(root: Path, sha: str) -> tuple[str, ...]:
    # -M reports a renamed file as renamed, not as added.
    output = _git(
        root,
        "diff-tree",
        "-r",
        "-z",
        "-M",
        "--root",
        "--no-commit-id",
        "--name-only",
        "--diff-filter=A",
        sha,
    )
    return tuple(name for name in output.split("\0") if name)


def is_conventional(commit: Commit) -> bool:
    """Tell whether the subject follows Conventional Commits."""
    return HEADER.fullmatch(commit.subject) is not None


def _breaking_footer(body: str) -> tuple[bool, str]:
    """Return whether the body has a BREAKING CHANGE footer, and its text on one line."""
    found = collecting = False
    words: list[str] = []
    for line in body.splitlines():
        if match := BREAKING_FOOTER.match(line):
            found = collecting = True
            line = line[match.end() :]
        elif FOOTER.match(line):
            collecting = False
        if collecting:
            words += line.split()
    return found, " ".join(words)


def parse_commit(commit: Commit) -> Change | None:
    """Return the changelog entry of a commit, or None if it does not get one."""
    header = HEADER.fullmatch(commit.subject)
    if header is None:
        return None
    breaking, footer = _breaking_footer(commit.body)
    if breaking or header["breaking"]:
        section = "breaking_changes"
    else:
        section = SECTIONS.get(header["type"].lower())
    if section is None:
        return None
    text = footer or header["text"].strip()
    if header["scope"]:
        text = f"{header['scope']} - {text}"
    return Change(section, text)


def _tracked_files(root: Path, revision: str) -> list[str]:
    """Return the files of a revision without symlinks, which are only aliases."""
    entries = _git(root, "ls-tree", "-r", "-z", revision, "--").split("\0")
    return [
        path
        for information, _, path in (entry.partition("\t") for entry in entries if entry)
        if not information.startswith(SYMLINK_MODE)
    ]


def _objects(files: list[str]) -> dict[tuple[str, str], list[str]]:
    """Map each module, plugin and role to the files that can document it."""
    objects: dict[tuple[str, str], list[str]] = {}
    for file in files:
        path = PurePosixPath(file)
        if len(path.parts) == 4 and path.parts[0] == "roles" and path.parts[2] == "meta":
            if path.name in ARGUMENT_SPECS:
                objects.setdefault(("role", path.parts[1]), []).append(file)
            continue
        if path.suffix not in PLUGIN_SUFFIXES or path.name == "__init__.py":
            continue
        for directory in PLUGIN_DIRECTORIES:
            if file.startswith(f"{directory}/"):
                key = (directory, str(path.with_suffix("")))
                objects.setdefault(key, []).append(file)
    for candidates in objects.values():
        candidates.sort(key=lambda file: PLUGIN_SUFFIXES.index(PurePosixPath(file).suffix))
    return objects


def _load_yaml(text: str | bytes) -> object:
    return yaml.load(text, Loader=_Loader)


def _python_documentation(source: bytes) -> object:
    with warnings.catch_warnings():
        # Invalid escapes in the file that is read are not a problem of the release.
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    documentation = None
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "DOCUMENTATION" for t in node.targets)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            documentation = _load_yaml(node.value.value)
    return documentation


def _version_added(documentation: object) -> str | None:
    if not isinstance(documentation, dict):
        return None
    version = documentation.get("version_added")
    if not isinstance(version, str | int):
        return None
    return str(version) or None


def _plugin_version(root: Path, files: list[str]) -> str | None:
    """Read version_added from the first file that has documentation."""
    for file in files:
        try:
            content = (root / file).read_bytes()
            if file.endswith(".py"):
                documentation = _python_documentation(content)
            elif file.endswith((".yml", ".yaml")):
                documentation = _load_yaml(content)["DOCUMENTATION"]
            else:
                continue
        # A broken file must not stop a release.
        except UNREADABLE:
            continue
        if documentation is not None:
            return _version_added(documentation)
    return None


def _main_entry_point(path: Path) -> dict | None:
    try:
        entry_point = _load_yaml(path.read_bytes())["argument_specs"]["main"]
    # Without a readable main entry point the role is not listed.
    except UNREADABLE:
        return None
    return entry_point if isinstance(entry_point, dict) else None


def new_objects(root: Path, since: str | None) -> list[NewObject]:
    """Return the modules, plugins and roles of HEAD that the tag since does not have."""
    if not _has_commits(root):
        return []
    released = {} if since is None else _objects(_tracked_files(root, f"refs/tags/{since}"))
    result = []
    for key, files in _objects(_tracked_files(root, "HEAD")).items():
        if key in released:
            continue
        kind, name = key
        if kind == "role":
            # "yml" sorts after "yaml", and Ansible prefers it.
            path = max(files)
            entry_point = _main_entry_point(root / path)
            if entry_point is not None:
                result.append(NewObject(path, name, _version_added(entry_point)))
        else:
            version = _plugin_version(root, files)
            result.append(NewObject(files[0], PurePosixPath(name).name, version))
    return sorted(result, key=lambda obj: obj.path)


def is_listed(obj: NewObject, version: str) -> bool:
    """Tell whether antsibull-changelog lists the object in the release of this version."""
    # It does not find roles whose argument spec is named argument_specs.yaml.
    if obj.path.endswith("/argument_specs.yaml"):
        return False
    added = obj.version_added
    return bool(added) and (
        version == added or version.startswith((f"{added}.", f"{added}-", f"{added}+"))
    )


def collect_changes(
    commits: list[Commit], objects: list[NewObject], version: str
) -> dict[str, list[str]]:
    """Group the changelog entries of the commits by section.

    A commit with its own fragment has no entry. Neither has a feature that
    antsibull-changelog already announces as a new module, plugin or role.
    """
    listed = {obj.path for obj in objects if is_listed(obj, version)}
    sections: dict[str, list[str]] = {}
    for commit in commits:
        change = parse_commit(commit)
        has_fragment = any(
            path.startswith(FRAGMENTS) and not PurePosixPath(path).name.startswith(".")
            for path in commit.added
        )
        # Breaking features are in another section and therefore never dropped.
        announced = (
            change is not None
            and change.section == SECTIONS["feat"]
            and not listed.isdisjoint(commit.added)
        )
        if change is not None and not has_fragment and not announced:
            sections.setdefault(change.section, []).append(change.text)
    return sections


def suggest_version(
    current: str, last: str | None, sections: set[str], has_new_objects: bool
) -> str:
    """Suggest the version of the next release.

    current is the version in galaxy.yml, which wins for the first release and
    whenever it is already higher than what the changes call for.
    """
    if last is None:
        return current
    major, minor, patch = _version_key(last)
    breaking = bool(sections & MAJOR_SECTIONS)
    # Before 1.0.0 a breaking change raises the minor number only.
    if breaking and major > 0:
        bumped = (major + 1, 0, 0)
    elif breaking or has_new_objects or sections & MINOR_SECTIONS:
        bumped = (major, minor + 1, 0)
    else:
        bumped = (major, minor, patch + 1)
    if VERSION_TAG.match(current) and _version_key(current) > bumped:
        return current
    return ".".join(map(str, bumped))
