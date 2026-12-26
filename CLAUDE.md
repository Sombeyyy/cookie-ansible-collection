# Guide for working on this template

## Purpose

A Cookiecutter template that generates the Git repository of an Ansible collection: linting and
tests with antsibull-nox, a local release with a changelog from Conventional Commits, optional
Molecule tests and GitHub Actions. `README.md` is the user documentation.

## Layout

`TPL/` stands for the directory `{{ cookiecutter.namespace }}.{{ cookiecutter.name }}/`.

| Path | Content |
| --- | --- |
| `cookiecutter.json` | Inputs; `_ansible_versions` lists the supported ansible-core versions |
| `hooks/pre_gen_project.py` | Rejects invalid input |
| `hooks/post_gen_project.py` | Removes unselected files, installs the license, makes the first commit |
| `TPL/` | The generated collection |
| `TPL/noxfile.py` | Entry point of all checks, Molecule and the release |
| `TPL/scripts/` | Release (`release.py`, `release_logic.py`) and `update_sanity_ignore.py` |
| `TPL/licenses/` | License texts; the hook keeps the selected one as `LICENSE` |
| `tests/` | Tests of the template; `tests/data/` is content added to generated collections |

## Rules

- `TPL/noxfile.py` and `TPL/scripts/` contain no Jinja. They recognize the selected options by the
  files that exist, so they can be linted and tested as they are.
- `TPL/antsibull-nox.toml` lists the supported versions of a collection; `noxfile.py` and the
  scripts read them from there.
- Generated collections get no `CLAUDE.md` and no example roles or modules. Test content belongs in
  `tests/`.
- Nothing is ever pushed automatically. Molecule only runs against a local Docker daemon.
- Code, comments and documentation are in English. Commits follow Conventional Commits.

## Commands

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
uv run pytest -n auto
uv run pytest -m docker
uv run ruff check .
uv run ruff format --check .
uv run actionlint
uv run cookiecutter . --no-input -o <directory>
```

## Test groups

- Fast tests (the default): generate collections and check files, hooks, scripts, release flow and
  workflows. Some install packages through nox and need network access.
- Docker tests (marker `docker`): run the checks, Molecule and a release of generated collections.
  Run them serially: tests watch the home directory, which parallel runs disturb.

The shell steps of the generated workflows run in the tests, but GitHub itself does not.

## Pitfalls

- GitHub expressions `${{ }}` in workflows are Jinja syntax: keep them in `raw` blocks.
- Linting or testing inside `TPL/` leaves caches that Cookiecutter copies into generated
  collections. The post-generation hook strips them (`CACHE_DIRECTORIES`).
- Hooks use only the standard library and run on the Python of the user's Cookiecutter, 3.10 or
  newer. Pass values into them with `tojson`.
- In YAML and TOML templates, escape user text by replacing backslash and quote. `tojson` turns
  emoji into surrogate pairs, which break `galaxy.yml` and `pyproject.toml`.
- `TPL/pyproject.toml` must be valid TOML before rendering, because ruff reads it.
- Scripts shipped in collections must pass `ansible-test sanity`, so run the Docker tests after
  changing them.
- License texts stay byte-identical to the published originals and contain no typographic quotes.
- On regeneration (`cookiecutter -f`), directories can hold files of the user. The hook only
  removes files of the template and empty directories.
- Actions are pinned in `.github/workflows/` and in `TPL/.github/workflows/`; a test keeps the
  versions equal. Dependabot only updates the former, so change `TPL/` in the same commit.
- `antsibull-nox` has one version in `TPL/noxfile.py` and in the workflow that
  `TPL/.github/workflows/ci.yml` calls.

## New ansible-core version

Files to change (a test checks that every file naming a supported version is listed here):

Template and generated collection:

- `cookiecutter.json`: `min_ansible_version` and `_ansible_versions`.
  `TPL/antsibull-nox.toml`, `TPL/.ansible-lint` and `TPL/meta/runtime.yml` follow from them.
- `hooks/post_gen_project.py`: `require_newer_python`, the Python that a minimum version needs.
- `TPL/pyproject.toml`: the upper bound of ansible-core, `requires-python`, and the Python version
  that module code has to support (ruff `per-file-target-version`).
- `TPL/plugins/README.md`: that Python version for module code.
- `TPL/.github/workflows/release.yml`: the upper bound of ansible-core and `python-version`.
- `TPL/.github/workflows/ci.yml`: `python-version` and its comment.
- `TPL/noxfile.py`: the `antsibull-nox` version, if the current one does not know the new release;
  then also the workflow version in `TPL/.github/workflows/ci.yml`. Check the versions of Molecule,
  `ansible-lint` and `antsibull-changelog` as well.
- `TPL/README.md`: the note on the Python version for 2.22.
- `pyproject.toml`: the ansible-core of the development environment.

Documentation and tests:

- `README.md`: supported versions.
- `tests/test_inputs.py`, `tests/test_scaffold.py`, `tests/test_quality.py`,
  `tests/test_docker.py`, `tests/test_sanity_ignore.py`, `tests/test_workflows.py`,
  `tests/test_docs.py`.

Python of the template itself, only if it has to change: `.python-version` and
`.github/workflows/ci.yml`.

Then run both test groups.
