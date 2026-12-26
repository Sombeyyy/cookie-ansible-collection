"""What a release consists of: the changelog entries and the next version, read from git."""

import ast
import re
import subprocess
import warnings
from collections import Counter
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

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

FRAGMENTS = PurePosixPath("changelogs/fragments")
# The other files are ignored: ignore_other_fragment_extensions is set in config.yaml.
FRAGMENT_SUFFIXES = (".yml", ".yaml")
# Changelog entries are reStructuredText, in which these start markup.
RST_MARKUP = re.compile(r"([\\`*_|])")
RST_ENUMERATOR = re.compile(r"^(\(?(?:\d+|[A-Za-z]|[IVXLCDMivxlcdm]+|#))([.)])(?=\s|$)")
# Control characters and the halves of surrogate pairs, which cannot be written as UTF-8.
UNPRINTABLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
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
# antsibull-changelog finds these without a Python file, all other plugins need one.
SIDECAR_ONLY_DIRECTORIES = {"plugins/filter", "plugins/modules", "plugins/test"}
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
    """A module, plugin or role; path is the file that defines it.

    listable is False if antsibull-changelog would not list it for any version.
    """

    path: str
    name: str
    version_added: str | None
    listable: bool = True


def git_output(root: Path, *args: str) -> str:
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


def has_commits(root: Path) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    return result.returncode == 0


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in VERSION_TAG.match(version).groups())


def last_release(root: Path) -> str | None:
    """Return the highest version tag that is part of the history of HEAD."""
    if not has_commits(root):
        return None
    tags = git_output(root, "tag", "--merged", "HEAD").splitlines()
    return max(filter(VERSION_TAG.fullmatch, tags), key=version_key, default=None)


def read_commits(root: Path, since: str | None) -> list[Commit]:
    """Return the commits after the tag since, or all of them, oldest first and without merges."""
    if not has_commits(root):
        return []
    revisions = "HEAD" if since is None else f"refs/tags/{since}..HEAD"
    # With -z every commit is exactly two NUL-terminated fields.
    log = git_output(
        root,
        "log",
        "-z",
        "--no-merges",
        "--reverse",
        "--topo-order",
        "--no-show-signature",
        "--format=%H%x00%B",
        revisions,
        "--",
    ).split("\0")
    return [_commit(root, sha, message) for sha, message in zip(log[0::2], log[1::2], strict=False)]


def _commit(root: Path, sha: str, message: str) -> Commit:
    # Not %s and %b: git takes a footer on the second line for a part of the subject.
    lines = message.split("\n")
    end = 1
    # A wrapped subject goes on until a blank line or the footer of a breaking change.
    while end < len(lines) and lines[end].strip() and not BREAKING_FOOTER.match(lines[end]):
        end += 1
    subject = " ".join(line.strip() for line in lines[:end])
    while end < len(lines) and not lines[end].strip():
        end += 1
    body = "\n".join(lines[end:]).rstrip("\n")
    return Commit(sha, subject, body, _added_files(root, sha))


def _added_files(root: Path, sha: str) -> tuple[str, ...]:
    # -M reports a renamed file as renamed, not as added.
    output = git_output(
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
    entries = git_output(root, "ls-tree", "-r", "-z", revision, "--").split("\0")
    return [
        path
        for information, separator, path in (entry.partition("\t") for entry in entries if entry)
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
            documentation = yaml.safe_load(node.value.value)
    return documentation


def _version_added(documentation: object) -> str | None:
    """Return version_added as antsibull-changelog sees it: unquoted 2.10 is the number 2.1."""
    if not isinstance(documentation, dict):
        return None
    version = documentation.get("version_added")
    if not isinstance(version, str | int | float) or not version:
        return None
    return str(version)


def _plugin_version(root: Path, files: list[str]) -> str | None:
    """Read version_added from the first file that has documentation."""
    for file in files:
        try:
            content = (root / file).read_bytes()
            if file.endswith(".py"):
                documentation = _python_documentation(content)
            elif file.endswith((".yml", ".yaml")):
                documentation = yaml.safe_load(content)["DOCUMENTATION"]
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
        entry_point = yaml.safe_load(path.read_bytes())["argument_specs"]["main"]
    # Without a readable main entry point the role is not listed.
    except UNREADABLE:
        return None
    return entry_point if isinstance(entry_point, dict) else None


def _ambiguous_module_names(root: Path) -> set[str]:
    """Return the base names that several modules of the working tree share.

    antsibull-changelog knows modules by their base name only and lists just one of them.
    """
    files = [path.relative_to(root).as_posix() for path in root.glob("plugins/modules/**/*")]
    names = Counter(PurePosixPath(key[1]).name for key in _objects(files))
    return {name for name, count in names.items() if count > 1}


def new_objects(root: Path, since: str | None) -> list[NewObject]:
    """Return the modules, plugins and roles of HEAD that the tag since does not have."""
    if not has_commits(root):
        return []
    released = {} if since is None else _objects(_tracked_files(root, f"refs/tags/{since}"))
    ambiguous = _ambiguous_module_names(root)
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
                # antsibull-changelog does not find argument_specs.yaml.
                listable = path.endswith(".yml")
                result.append(NewObject(path, name, _version_added(entry_point), listable))
        else:
            base_name = PurePosixPath(name).name
            listable = kind in SIDECAR_ONLY_DIRECTORIES or files[0].endswith(".py")
            if kind == "plugins/modules":
                listable = base_name not in ambiguous
            version = _plugin_version(root, files)
            result.append(NewObject(files[0], base_name, version, listable))
    return sorted(result, key=lambda obj: obj.path)


def is_listed(obj: NewObject, version: str) -> bool:
    """Tell whether antsibull-changelog lists the object in the release of this version."""
    added = obj.version_added
    return (
        obj.listable
        and bool(added)
        and (version == added or version.startswith((f"{added}.", f"{added}-", f"{added}+")))
    )


def is_fragment(path: str) -> bool:
    """Tell whether antsibull-changelog reads the file as a changelog fragment."""
    file = PurePosixPath(path)
    return (
        file.parent == FRAGMENTS
        and file.suffix in FRAGMENT_SUFFIXES
        and not file.name.startswith(".")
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
        has_fragment = any(map(is_fragment, commit.added))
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
    major, minor, patch = version_key(last)
    breaking = bool(sections & MAJOR_SECTIONS)
    # Before 1.0.0 a breaking change raises the minor number only.
    if breaking and major > 0:
        bumped = (major + 1, 0, 0)
    elif breaking or has_new_objects or sections & MINOR_SECTIONS:
        bumped = (major, minor + 1, 0)
    else:
        bumped = (major, minor, patch + 1)
    if VERSION_TAG.fullmatch(current) and version_key(current) > bumped:
        return current
    return ".".join(map(str, bumped))


def printable(text: str) -> str:
    return UNPRINTABLE.sub("\ufffd", text)


def rst_text(text: str) -> str:
    """Escape a line so that the changelog shows it as it is."""
    text = RST_MARKUP.sub(r"\\\1", " ".join(printable(text).split()))
    # A link as in Markdown is rejected by the linter of antsibull-changelog.
    text = text.replace("](", "]\\(")
    text = RST_ENUMERATOR.sub(r"\1\\\2", text)
    # Lists, comments, quotes and the like start with punctuation.
    if text and not (text[0].isalnum() or text[0] == "\\"):
        text = f"\\{text}"
    # A final "::" announces a literal block.
    if text.endswith("::"):
        text = f"{text[:-1]}\\:"
    return text
