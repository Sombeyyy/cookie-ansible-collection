"""Create a release from the commits since the last one: uv run noxfile.py -e release

Writes the changelog, commits and tags. Nothing is pushed.
"""

import argparse
import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml
from release_logic import (
    FRAGMENTS,
    UNREADABLE,
    Commit,
    NewObject,
    collect_changes,
    git_output,
    has_commits,
    is_conventional,
    is_fragment,
    is_listed,
    last_release,
    new_objects,
    printable,
    read_commits,
    rst_text,
    suggest_version,
    version_key,
)

ROOT = Path(__file__).resolve().parent.parent
# Run before the release; the tests replace it.
CHECKS_COMMAND = ("uv", "run", "noxfile.py")

VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)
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


def say(text: str = "", *, error: bool = False) -> None:
    # The terminal can be gone, which must not stop the release from being undone.
    with contextlib.suppress(OSError):
        print(printable(text), file=sys.stderr if error else sys.stdout, flush=True)


def check_repository(root: Path) -> str:
    """Make sure a release can start here, and return the commit of HEAD."""
    try:
        top_level = git_output(root, "rev-parse", "--show-toplevel").removesuffix("\n")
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
    if not has_commits(root):
        raise ReleaseError("The repository has no commit yet.")
    if status := git_output(root, *STATUS):
        raise ReleaseError(f"The working tree is not clean:\n{status}Commit or remove these first.")
    return git_output(root, "rev-parse", "HEAD").strip()


def current_version(root: Path) -> str:
    try:
        version = yaml.safe_load((root / "galaxy.yml").read_bytes())["version"]
    except UNREADABLE as error:
        raise ReleaseError(f"Cannot read the version in galaxy.yml: {error!r}") from error
    return str(version)


def check_version(root: Path, version: str, last: str | None) -> None:
    if not VERSION.fullmatch(version):
        raise ReleaseError(f"{version!r} is not a version of the form X.Y.Z.")
    if last is not None and version_key(version) <= version_key(last):
        raise ReleaseError(f"{version} is not higher than the last release {last}.")
    if git_output(root, "tag", "--list", version):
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
    ignored = git_output(
        root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", str(FRAGMENTS)
    )
    # antsibull-changelog would delete them, and they could not be restored.
    if names := [name for name in ignored.split("\0") if is_fragment(name)]:
        raise ReleaseError(f"Ignored by git, so add or remove them first: {', '.join(names)}")
    paths = sorted(
        path
        for path in (root / FRAGMENTS).glob("*")
        if is_fragment(path.relative_to(root).as_posix())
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
        # The prompt has not ended its line.
        raise ReleaseError("\nAborted.") from None


def ask_version(root: Path, pending: Pending) -> str:
    """Ask until the answer is a version that can be released."""
    suggestion = pending.suggested_version()
    while True:
        version = ask(f"Version [{suggestion}]: ") or suggestion
        try:
            check_version(root, version, pending.last)
        except ReleaseError as error:
            say(str(error), error=True)
        else:
            return version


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
    return git_output(root, "rev-parse", "HEAD").strip()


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
        version = ask_version(root, pending)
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
