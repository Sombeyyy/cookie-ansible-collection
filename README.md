# cookie-ansible-collection

A [Cookiecutter](https://cookiecutter.readthedocs.io/) template for the Git repository of an
Ansible collection. A generated collection has:

- linting, sanity and unit tests with [antsibull-nox](https://docs.ansible.com/projects/antsibull-nox/),
  run with `uv run noxfile.py`
- a local release command that writes the changelog from Conventional Commits, commits and tags
- optional Molecule tests of roles in Docker containers
- optional GitHub Actions workflows with publication to Ansible Galaxy

It supports ansible-core 2.20, 2.21 and 2.22. It ships no example roles or modules.

## Requirements

To generate a collection:

- Cookiecutter 2.7.1 or newer, running on Python 3.10 or newer
- Git 2.28 or newer, with your name and email address configured:

  ```bash
  git config --global user.name "Jane Doe"
  git config --global user.email "jane@example.com"
  ```

To work on the generated collection you also need [uv](https://docs.astral.sh/uv/) and Docker.

Install Cookiecutter with one of these, or with the package of your operating system if it is new
enough (`cookiecutter --version`):

```bash
uv tool install cookiecutter
pipx install cookiecutter
```

## Usage

Run Cookiecutter with a local copy of this repository or with its Git URL, and answer the
questions:

```bash
cookiecutter /path/to/cookie-ansible-collection
cookiecutter https://git.example.com/<owner>/cookie-ansible-collection.git
```

To take the defaults and your settings without questions, and override single values:

```bash
cookiecutter --no-input /path/to/cookie-ansible-collection namespace=acme name=web license=MIT
```

The collection is created in `<namespace>.<name>/` in the current directory. Its `README.md`
explains how to work with it. Cookiecutter removes the files of the options you did not choose,
runs `git init` with the branch `main` and makes the first commit,
`chore: initial collection scaffold`. If Git cannot do that, the files stay and the commands to run
by hand are printed.

## Inputs

| Input | Default | Meaning |
| --- | --- | --- |
| `namespace` | `my_namespace` | Galaxy namespace |
| `name` | `my_collection` | Collection name |
| `description` | `An Ansible collection` | Short description |
| `author_name` | `Your Name` | Author name |
| `author_email` | `you@example.com` | Author email address |
| `repository_url` | `https://github.com/<namespace>/<namespace>.<name>` | URL of the Git repository |
| `license` | `GPL-3.0-or-later` | `GPL-3.0-or-later`, `MIT`, `BSD-3-Clause`, `Apache-2.0`, `MPL-2.0`, `LGPL-3.0-or-later`, `AGPL-3.0-or-later` or `None` |
| `min_ansible_version` | `2.20` | Oldest supported ansible-core: `2.20`, `2.21` or `2.22` |
| `use_molecule` | `yes` | Set up Molecule tests with Docker: `yes` or `no` |
| `ci` | `GitHub Actions` | CI system: `GitHub Actions` or `none` |
| `publish_to_galaxy` | `no` | Publish releases to Ansible Galaxy: `no` or `yes` |

Rules:

- `namespace` and `name` consist of lowercase letters, digits and single underscores, start with a
  letter and are not a Python keyword.
- The text inputs must not contain control characters such as line breaks or tabs.
- `publish_to_galaxy` needs a CI system and a license.
- Cookiecutter renders input values with Jinja: `{{ ... }}` is evaluated, and `{# ... #}`
  disappears.

### Your own defaults

Put values you use every time into `~/.cookiecutterrc`:

```yaml
default_context:
  namespace: acme
  author_name: Jane Doe
  author_email: jane@example.com
  license: MIT
```

## Regenerating a collection

`cookiecutter -f` generates into an existing directory, for example to change an option. Run it in
the parent directory of the collection and give the same values again.

**Commit your work first**, then review the result with `git diff`:

- All files of the template are written again. This replaces your changes to them, including
  `README.md`, `CHANGELOG.md`, `changelogs/changelog.yaml` and the version in `galaxy.yml`, which
  is `0.1.0` again. Restore what you want to keep with `git restore <file>`.
- Files of options that are now off are deleted.
- Your other files stay, and an existing `.git` is left alone: nothing is committed.
- A `LICENSE` file stays when you change the license to `None`. Delete it by hand.
- When you change the license from another one, for example MIT, to GPL-3.0-or-later, the files
  `tests/sanity/ignore-*.txt` stay. Delete them by hand, or only the `missing-gplv3-license` lines
  if they have entries of your own.

## Development

The template itself needs Python 3.14, which uv installs if it is missing.

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

```bash
uv run pytest -n auto    # fast tests
uv run pytest -m docker  # tests that need Docker
uv run ruff check .
uv run ruff format --check .
```

Both test groups generate collections and install packages, so they need network access. The
Docker tests run the checks and the Molecule tests of generated collections; run them one at a
time, without `-n`.

## License

The template is licensed under the MIT license, see [LICENSE](LICENSE). It makes no demands on the
license of the collections you generate with it: choose any of the licenses above, or `None`.
