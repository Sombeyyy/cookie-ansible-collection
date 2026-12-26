"""Create a release from the commits since the last one: uv run noxfile.py -e release

Writes the changelog, commits and tags. Nothing is pushed.
"""

import argparse
import ast
import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import warnings
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

ROOT = Path(__file__).resolve().parent.parent
# Run before the release; the tests replace it.
CHECKS_COMMAND = ("uv", "run", "noxfile.py")

VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)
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
# Signals that end the script; the release is undone first.
TERMINATION_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
# Lists everything that differs from HEAD, whatever the configuration hides.
STATUS = ("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none")
# Everything a release changes.
RELEASE_PATHS = ("galaxy.yml", "CHANGELOG.md", "changelogs")
PLUGIN_CACHE = PurePosixPath("changelogs/.plugin-cache.yaml")
VERSION_LINE = re.compile(
    r"""^(version:[ \t]*)(["']?)([^\s"'#]+)\2(?=[ \t\r]*(?:#|$))""", re.MULTILINE
)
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
    # With -z every commit is exactly two NUL-terminated fields.
    log = _git(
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
    if not _has_commits(root):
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


def _is_fragment(path: str) -> bool:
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
        has_fragment = any(map(_is_fragment, commit.added))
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
    if VERSION_TAG.fullmatch(current) and _version_key(current) > bumped:
        return current
    return ".".join(map(str, bumped))


class ReleaseError(Exception):
    """A release is not possible; the message tells the user why."""


class Terminated(BaseException):
    """A termination signal arrived during the release."""

    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


@dataclass(frozen=True)
class Pending:
    """What has happened since the last release."""

    head: str
    current: str
    last: str | None
    commits: list[Commit]
    objects: list[NewObject]
    fragments: dict[str, list[str]]

    def is_empty(self) -> bool:
        return not (collect_changes(self.commits, [], "") or self.objects or self.fragments)

    def suggested_version(self) -> str:
        sections = set(collect_changes(self.commits, [], ""))
        # "add plugin.filter" and the like announce something new.
        sections |= {"minor_changes" if s.startswith("add ") else s for s in self.fragments}
        return suggest_version(self.current, self.last, sections, bool(self.objects))


def printable(text: str) -> str:
    return UNPRINTABLE.sub("\ufffd", text)


def say(text: str = "", *, error: bool = False) -> None:
    # The terminal can be gone, which must not stop the release from being undone.
    with contextlib.suppress(OSError):
        print(printable(text), file=sys.stderr if error else sys.stdout, flush=True)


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


def check_repository(root: Path) -> str:
    """Make sure a release can start here, and return the commit of HEAD."""
    try:
        top_level = _git(root, "rev-parse", "--show-toplevel").removesuffix("\n")
    except subprocess.CalledProcessError as error:
        raise ReleaseError(f"Cannot read the git repository:\n{error.stderr}") from error
    if Path(top_level).resolve() != root.resolve():
        raise ReleaseError(f"{root} is not the top level of its git repository, {top_level} is.")
    branch = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "HEAD"],
        cwd=root,
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    ).stdout.strip()
    if branch != "refs/heads/main":
        raise ReleaseError("Releases are made on the branch main, which is not checked out.")
    if not _has_commits(root):
        raise ReleaseError("The repository has no commit yet.")
    if status := _git(root, *STATUS):
        raise ReleaseError(f"The working tree is not clean:\n{status}Commit or remove these first.")
    return _git(root, "rev-parse", "HEAD").strip()


def current_version(root: Path) -> str:
    try:
        version = yaml.safe_load((root / "galaxy.yml").read_bytes())["version"]
    except UNREADABLE as error:
        raise ReleaseError(f"Cannot read the version in galaxy.yml: {error!r}") from error
    return str(version)


def check_version(root: Path, version: str, last: str | None) -> None:
    if not VERSION.fullmatch(version):
        raise ReleaseError(f"{version!r} is not a version of the form X.Y.Z.")
    if last is not None and _version_key(version) <= _version_key(last):
        raise ReleaseError(f"{version} is not higher than the last release {last}.")
    if _git(root, "tag", "--list", version):
        raise ReleaseError(f"The tag {version} already exists.")


def _antsibull_changelog(root: Path, *args: str) -> None:
    # Plugin discovery runs Ansible, which must not write to the home directory.
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "ANSIBLE_HOME": home, "ANSIBLE_LOCAL_TEMP": f"{home}/tmp"}
        result = subprocess.run(
            [sys.executable, "-m", "antsibull_changelog", *args],
            cwd=root,
            env=env,
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
    if result.returncode != 0:
        output = f"{result.stdout}{result.stderr}"
        raise ReleaseError(f"antsibull-changelog {args[0]} failed:\n{output}")


def read_fragments(root: Path) -> dict[str, list[str]]:
    """Return the entries of the hand-written fragments that call for a release, by section."""
    ignored = _git(
        root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", str(FRAGMENTS)
    )
    # antsibull-changelog would delete them, and they could not be restored.
    if names := [name for name in ignored.split("\0") if _is_fragment(name)]:
        raise ReleaseError(f"Ignored by git, so add or remove them first: {', '.join(names)}")
    paths = sorted(
        path
        for path in (root / FRAGMENTS).glob("*")
        if _is_fragment(path.relative_to(root).as_posix())
    )
    if not paths:
        return {}
    _antsibull_changelog(root, "lint")
    sections: dict[str, list[str]] = {}
    for path in paths:
        for section, entries in yaml.safe_load(path.read_bytes()).items():
            # Trivial changes alone are no reason for a release.
            if section != "trivial" and entries:
                entries = entries if isinstance(entries, list) else [entries]
                sections.setdefault(section, []).extend(map(str, entries))
    return sections


def inspect_repository(root: Path) -> Pending:
    head = check_repository(root)
    last = last_release(root)
    return Pending(
        head=head,
        current=current_version(root),
        last=last,
        commits=read_commits(root, last),
        objects=new_objects(root, last),
        fragments=read_fragments(root),
    )


def check_environment() -> dict[str, str]:
    """Return the environment for the checks, without the nox session of the release."""
    env = dict(os.environ)
    for name in ("NOXSESSION", "VIRTUAL_ENV"):
        env.pop(name, None)
    if sys.prefix != sys.base_prefix:
        own = Path(sys.prefix, "bin")
        paths = env.get("PATH", os.defpath).split(os.pathsep)
        env["PATH"] = os.pathsep.join(path for path in paths if Path(path) != own)
    return env


def run_checks(root: Path, head: str) -> None:
    say("Running the checks of the collection.")
    if (root / "extensions" / "molecule").is_dir():
        say("Molecule tests are not part of them, run those with: uv run noxfile.py -e molecule")
    failed = subprocess.run(
        CHECKS_COMMAND, cwd=root, env=check_environment(), check=False
    ).returncode
    # Changes of the checks are kept: they belong into a commit of their own.
    try:
        unchanged = check_repository(root) == head
    except ReleaseError as error:
        raise ReleaseError(f"{error}\nThe checks changed files. Commit them, then retry.") from None
    if failed:
        raise ReleaseError("The checks failed.")
    if not unchanged:
        raise ReleaseError("HEAD moved while the checks ran. Start the release again.")


def ask(question: str) -> str:
    try:
        return input(question).strip()
    except EOFError:
        raise ReleaseError("Aborted.") from None


def show_preview(version: str, pending: Pending, changes: dict[str, list[str]]) -> None:
    say(f"\nRelease {version} (last release: {pending.last or 'none'})")
    entries: dict[str, list[str]] = {}
    for section, texts in (*pending.fragments.items(), *changes.items()):
        entries.setdefault(section, []).extend(texts)
    for section, texts in entries.items():
        say(f"\n{section}:")
        for text in texts:
            say(f"  - {text}")
    if listed := [obj for obj in pending.objects if is_listed(obj, version)]:
        say("\nNew modules, plugins and roles:")
        for obj in listed:
            say(f"  - {obj.name} ({obj.path})")


def show_warnings(version: str, pending: Pending) -> None:
    if unconventional := [c for c in pending.commits if not is_conventional(c)]:
        say("\nWarning: not a Conventional Commit, so not in the changelog:")
        for commit in unconventional:
            say(f"  {commit.sha[:7]} {commit.subject}")
    for obj in pending.objects:
        if is_listed(obj, version):
            continue
        if obj.listable:
            reason = f"its version_added is {obj.version_added or 'missing'}, not {version}"
        elif obj.path.endswith("argument_specs.yaml"):
            reason = "antsibull-changelog cannot list it: rename the file to argument_specs.yml"
        elif obj.path.startswith("plugins/modules/"):
            reason = "antsibull-changelog cannot list it: another module has the same name"
        else:
            reason = "antsibull-changelog cannot list it: it has no Python file"
        say(f"\nWarning: {obj.path} is not listed as new in {version}, {reason}.")


def set_version(root: Path, version: str) -> None:
    """Replace the version in galaxy.yml and leave the rest of the file as it is."""
    path = root / "galaxy.yml"
    text = path.read_bytes().decode("utf-8")
    text = VERSION_LINE.sub(rf"\g<1>\g<2>{version}\g<2>", text, count=1)
    path.write_bytes(text.encode("utf-8"))
    if current_version(root) != version:
        raise ReleaseError("Cannot find the line with the version in galaxy.yml.")


def write_fragment(root: Path, version: str, changes: dict[str, list[str]]) -> None:
    path = root / FRAGMENTS / f"{version}-commits.yml"
    if path.exists():
        raise ReleaseError(f"{path} already exists. Rename it, then retry.")
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = {section: list(map(rst_text, texts)) for section, texts in changes.items()}
    path.write_text(yaml.safe_dump(entries, allow_unicode=True, sort_keys=False), encoding="utf-8")


def write_changelog(root: Path, version: str, changes: dict[str, list[str]]) -> None:
    if changes:
        write_fragment(root, version, changes)
    set_version(root, version)
    cache = root / PLUGIN_CACHE
    had_cache = cache.exists()
    # A cache left by an earlier run could lack new plugins.
    _antsibull_changelog(root, "release", "--version", version, "--reload-plugins")
    if not had_cache:
        cache.unlink(missing_ok=True)


def run_step(root: Path, *command: str) -> None:
    """Run a command of the release; if interrupted, let it remove its locks first."""
    # Without captured output, hooks and signing can talk to the user.
    with subprocess.Popen(command, cwd=root) as process:
        try:
            process.wait()
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
            raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)


def release_subject(version: str) -> str:
    return f"chore(release): {version}"


def commit_release(root: Path, version: str) -> str:
    """Commit the files of the release, and nothing else that may be staged."""
    paths = [path for path in RELEASE_PATHS if (root / path).exists()]
    run_step(root, "git", "add", "--all", "--", *paths)
    run_step(root, "git", "commit", "-m", release_subject(version), "--", *paths)
    return _git(root, "rev-parse", "HEAD").strip()


def tag_release(root: Path, version: str) -> None:
    run_step(root, "git", "tag", "-a", version, "-m", f"Release {version}")


def restore(root: Path, head: str, version: str, release_commit: str | None) -> None:
    """Undo a release that failed, without discarding anything it did not make itself."""

    def git(*args: str) -> str:
        # A session of its own, so that another Ctrl+C does not stop git.
        return subprocess.run(
            ["git", *args],
            cwd=root,
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        ).stdout

    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        undo_release(git, head, version, release_commit)
    except subprocess.CalledProcessError as error:
        say(f"Restoring failed:\n{error.stderr}", error=True)
        say(f"The commit before the release was {head}.", error=True)
    finally:
        signal.signal(signal.SIGINT, previous)


def undo_release(
    git: Callable[..., str], head: str, version: str, release_commit: str | None
) -> None:
    """Take back the commit, the tag and the changes to the release files.

    Nothing happens if the branch is not where the release left it.
    """
    branch = git("rev-parse", "--symbolic-full-name", "HEAD").strip()
    current = git("rev-parse", "HEAD").strip()
    parents = git("rev-list", "--parents", "-n", "1", current).split()[1:]
    subject = git("log", "-1", "--no-show-signature", "--format=%s", current).strip()
    # Without its hash, an interrupted commit is recognized by its subject.
    own = parents == [head] and (
        current == release_commit if release_commit else subject == release_subject(version)
    )
    if branch != "refs/heads/main" or not (own or current == head):
        found = (
            f"the current branch is {branch.removeprefix('refs/heads/')}, not main"
            if branch != "refs/heads/main"
            else f"HEAD is now {current[:7]} {subject}"
        )
        affected = git("diff", "--name-only", head, "--", *RELEASE_PATHS)
        affected += git("ls-files", "--others", "--exclude-standard", "--", "changelogs")
        say(f"Nothing was undone: {found}.", error=True)
        say(f"The commit before the release was {head}.", error=True)
        say(f"Release files that differ from it:\n{affected}", error=True)
        return

    if own:
        if version in git("tag", "--points-at", current).split():
            git("tag", "--delete", version)
        git("update-ref", "-m", "release: undo", "refs/heads/main", head, current)
    committed = git("ls-tree", "--name-only", head, "--", *RELEASE_PATHS).splitlines()
    paths = [path for path in RELEASE_PATHS if path in committed or git("ls-files", "--", path)]
    git("restore", f"--source={head}", "--staged", "--worktree", "--", *paths)
    # The tree was clean, so whatever is new there was made by the release.
    new = ["changelogs", *(path for path in RELEASE_PATHS if path not in committed)]
    git("clean", "-fd", "--quiet", "--", *new)

    if status := git(*STATUS):
        say(
            f"The release files are restored. These changes remain, untouched:\n{status}",
            error=True,
        )
    else:
        say("The repository is as it was before the release.", error=True)


def create_release(root: Path, head: str, version: str, changes: dict[str, list[str]]) -> None:
    """Write the changelog, commit and tag; on any failure, undo that."""

    def ignore_termination() -> None:
        for signum in TERMINATION_SIGNALS:
            signal.signal(signum, signal.SIG_IGN)

    def terminate(signum: int, frame: object) -> None:
        # A second signal must not cut the restore short.
        ignore_termination()
        raise Terminated(signum)

    previous = {signum: signal.signal(signum, terminate) for signum in TERMINATION_SIGNALS}
    release_commit = None
    try:
        write_changelog(root, version, changes)
        release_commit = commit_release(root, version)
        tag_release(root, version)
    except BaseException:
        ignore_termination()
        restore(root, head, version, release_commit)
        raise
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def build_archive(root: Path) -> None:
    with tempfile.TemporaryDirectory() as home:
        subprocess.run(
            ["ansible-galaxy", "collection", "build", "--force", "--output-path", "dist"],
            cwd=root,
            env={**os.environ, "ANSIBLE_HOME": home, "ANSIBLE_LOCAL_TEMP": f"{home}/tmp"},
            check=True,
        )


def parse_arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="release.py", description=__doc__.partition(":")[0])
    parser.add_argument("--version", metavar="X.Y.Z", help="release this version")
    parser.add_argument("--yes", action="store_true", help="do not ask")
    parser.add_argument("--dry-run", action="store_true", help="only show what would happen")
    parser.add_argument("--skip-checks", action="store_true", help="do not run the checks first")
    return parser.parse_args(argv)


def release(root: Path, args: argparse.Namespace) -> int:
    pending = inspect_repository(root)
    if pending.is_empty():
        say("Nothing to release.")
        return 0
    if args.version is not None:
        check_version(root, args.version, pending.last)
    interactive = not (args.yes or args.dry_run)
    if interactive and not sys.stdin.isatty():
        raise ReleaseError("No terminal to ask at. Use --yes, or --dry-run for a preview.")
    version = args.version
    if version is None and not interactive:
        version = pending.suggested_version()
        check_version(root, version, pending.last)
    if not (args.skip_checks or args.dry_run):
        run_checks(root, pending.head)

    if version is None:
        suggestion = pending.suggested_version()
        version = ask(f"Version [{suggestion}]: ") or suggestion
    check_version(root, version, pending.last)
    changes = collect_changes(pending.commits, pending.objects, version)
    show_preview(version, pending, changes)
    show_warnings(version, pending)
    if args.dry_run:
        say("\nDry run: nothing was changed.")
        return 0
    if interactive and ask(f"\nRelease {version}? [y/N] ").lower() not in ("y", "yes"):
        raise ReleaseError("Aborted.")

    # The user may have worked on while the questions were open.
    if check_repository(root) != pending.head:
        raise ReleaseError("HEAD moved. Start the release again.")
    # A tag of this name may have been made or fetched meanwhile.
    check_version(root, version, pending.last)
    create_release(root, pending.head, version, changes)

    # Before the archive, so that an interrupt there does not look like an aborted release.
    say(f"\nReleased {version}")
    say(f"Push it with: git push --atomic origin main {version}")
    # With CI, the workflow that the tag starts builds the archive.
    if not (root / ".github" / "workflows" / "release.yml").exists():
        try:
            build_archive(root)
        except (OSError, subprocess.CalledProcessError) as error:
            say(f"The release is done, but building the archive failed: {error}", error=True)
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    try:
        return release(ROOT, args)
    except ReleaseError as error:
        say(str(error), error=True)
    except subprocess.CalledProcessError as error:
        say(f"{error}\n{error.stderr or ''}", error=True)
    except OSError as error:
        say(str(error), error=True)
    except KeyboardInterrupt:
        say("\nInterrupted.", error=True)
        return 130
    except Terminated as error:
        say("\nTerminated.", error=True)
        return 128 + error.signum
    return 1


if __name__ == "__main__":
    sys.exit(main())
