{%- set fqcn = cookiecutter.namespace ~ "." ~ cookiecutter.name -%}
# {{ fqcn }}

{{ cookiecutter.description }}

## Installation
{%- if cookiecutter.publish_to_galaxy == "yes" %}

From Ansible Galaxy, after the first release:

```bash
ansible-galaxy collection install {{ fqcn }}
```
{%- endif %}

From the Git repository, where `X.Y.Z` is the tag of a release:

```bash
ansible-galaxy collection install 'git+{{ cookiecutter.repository_url }},X.Y.Z'
```

## Requirements

For working on the collection:

- [uv](https://docs.astral.sh/uv/)
- Git
- Docker, for the `ansible-test` sanity and unit tests
{%- if cookiecutter.use_molecule == "yes" %} and for Molecule{% endif %}

## Development setup

```bash
uv sync
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

`uv sync` creates `uv.lock` the first time. Commit that file:

```bash
git add uv.lock
git commit -m "chore: add uv.lock"
```

## First push

Create an empty repository at {{ cookiecutter.repository_url }}, then connect this one to it and
push:

```bash
git remote add origin {{ cookiecutter.repository_url }}
git push -u origin main
```

## Checks

Run all default checks:

```bash
uv run noxfile.py
```

This runs these sessions:
{% if cookiecutter.license != "GPL-3.0-or-later" %}
- `sanity-ignore`
{%- endif %}
- `lint`, `ansible-lint`, `docs-check`, `extra-checks` and `build-import-check`
- the `ansible-test` sanity and unit tests for the newest supported ansible-core version

Outside of CI, `lint` also reformats the code and applies safe fixes.

List the sessions, run one of them, or test with another supported ansible-core version
({{ cookiecutter.min_ansible_version }} or newer):

```bash
uv run noxfile.py --list
uv run noxfile.py -e ansible-lint
uv run noxfile.py -e ansible-test-sanity-{{ cookiecutter.min_ansible_version }} ansible-test-units-{{ cookiecutter.min_ansible_version }}
```

Unit tests go into `tests/unit/`, in the same layout as `plugins/`. The test of
`plugins/modules/example.py` is `tests/unit/plugins/modules/test_example.py`, and it imports the
module like this:

```python
from ansible_collections.{{ fqcn }}.plugins.modules import example
```

## Adding modules, plugins and roles

Modules and plugins go into `plugins/`, see [plugins/README.md](plugins/README.md). Roles go into
`roles/<role>/`.
{%- if cookiecutter.license != "None" %}

Every role needs a `README.md`, or `build-import-check` fails.
{%- endif %}
{%- if cookiecutter.license == "GPL-3.0-or-later" %}

`ansible-test` expects the GPLv3 header in the first 20 lines of every module.
{%- endif %}

The changelog lists a new module, plugin or role if its documentation has `version_added` equal to
the version of the next release. Write it in quotes: unquoted, `2.10` is read as `2.1`. For a
role, the documentation is in `roles/<role>/meta/argument_specs.yml`:

```yaml
---
argument_specs:
  main:
    short_description: Set up the example service
    description: Set up the example service.
    version_added: "1.2.0"
```

`uv run noxfile.py -e release -- --dry-run` shows the version of the next release and warns about
a `version_added` that does not match.
{%- if cookiecutter.use_molecule == "yes" %}

## Molecule tests

To test a role, add a scenario in `extensions/molecule/<scenario>/`:

1. Create `molecule.yml`. It may be empty: `extensions/molecule/config.yml` holds the settings.
2. Create `converge.yml`, which applies the role:

   ```yaml
   ---
   - name: Converge
     hosts: all
     roles:
       - role: {{ fqcn }}.<role>
   ```

3. Optionally create `verify.yml`, which checks the result. Without it, Molecule only warns about
   a missing playbook.

Run all scenarios on all distributions, or name the distributions:

```bash
uv run noxfile.py -e molecule
uv run noxfile.py -e molecule -- debian13 rockylinux10
```

The distributions are `debian12`, `debian13`, `ubuntu2404`, `ubuntu2604`, `rockylinux9` and
`rockylinux10`. The role is converged twice and must not change anything the second time.

**Only test roles that you trust.** The containers run privileged and have write access to the
cgroup tree of the host.

The session refuses a remote `DOCKER_HOST`. For rootless Docker or a Docker context, set
`DOCKER_HOST` to the `unix://` socket of the daemon.
{%- endif %}
{%- if cookiecutter.license != "GPL-3.0-or-later" %}

## GPL header exceptions

`ansible-test` expects a GPLv3 header in every module. The modules of this collection have another
license, so each module without that header needs an entry in
`tests/sanity/ignore-<version>.txt`, one file per ansible-core version. The session
`sanity-ignore` maintains these entries for Python modules. It runs before the sanity tests;
commit what it changes. In CI it only checks that the files are up to date.

PowerShell modules need the entry by hand, in each of these files:

```text
plugins/modules/<module>.ps1 validate-modules:missing-gplv3-license
```
{%- endif %}

## Commits and changelog

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/). The release
writes [CHANGELOG.md](CHANGELOG.md) from them:

| Commit | Changelog section |
| --- | --- |
| `feat: ...` | Minor Changes |
| `fix: ...` | Bugfixes |
| any type with `!` (`feat!:`, `refactor!:` ...) or a `BREAKING CHANGE:` footer | Breaking Changes |

Without that, other types such as `docs:` or `chore:` do not appear.

To write an entry yourself, add a fragment in `changelogs/fragments/` in the commit that makes the
change. Its text replaces the text of that commit. For example, `changelogs/fragments/example.yml`:

```yaml
---
minor_changes:
  - example - add the option C(name).
```

## Release

```bash
uv run noxfile.py -e release
```

Options go after `--`:

| Option | Effect |
| --- | --- |
| `--dry-run` | Only show what would happen. Runs no checks. |
| `--version X.Y.Z` | Release this version. |
| `--yes` | Do not ask; take the suggested version unless `--version` is given. |
| `--skip-checks` | Do not run the checks first. |

A release needs the branch `main` with a clean working tree, and at least one change since the
last release: a `feat`, `fix` or breaking commit, a fragment, or a new module, plugin or role. It

1. runs the default checks (`uv run noxfile.py`, this needs Docker),
2. asks for the version and suggests one; the first release takes the version in `galaxy.yml`,
3. shows the changelog entries and asks for confirmation,
4. updates `galaxy.yml`, `CHANGELOG.md` and `changelogs/`,
5. commits this as `chore(release): X.Y.Z` and creates the tag `X.Y.Z`.

Nothing is pushed. The release prints the command for that:

```bash
git push --atomic origin main X.Y.Z
```

Before you push, read the new entries in [CHANGELOG.md](CHANGELOG.md). The release does not look at
reverts: a `feat:` that you undid with `git revert` is still listed. Remove or correct such an entry
in `CHANGELOG.md` and `changelogs/changelog.yaml`, then add this to the release commit and move the
tag:

```bash
git add CHANGELOG.md changelogs/changelog.yaml
git commit --amend --no-edit
git tag --force --annotate X.Y.Z --message "Release X.Y.Z"
```

If the checks change files, commit the changes and start again.

If writing the changelog, the commit or the tag fails, the release commit and tag are removed, and
`galaxy.yml`, `CHANGELOG.md` and `changelogs/` are restored. Other files are not touched. If the
branch has moved in the meantime, nothing is changed. Do not edit these three while a release runs.
{%- if cookiecutter.ci == "none" %}

The release also builds the collection archive into `dist/`. Install it with:

```bash
ansible-galaxy collection install dist/{{ cookiecutter.namespace }}-{{ cookiecutter.name }}-X.Y.Z.tar.gz
```
{%- else %}

## Continuous integration

The workflows in `.github/workflows/` use GitHub Actions:

- `ci.yml` runs for pushes to `main` and for pull requests: linting and build checks, the sanity
  and unit tests for every supported ansible-core version
{%- if cookiecutter.use_molecule == "yes" %}, and Molecule on every distribution{% endif %}.
- `release.yml` runs when a release tag is pushed. It runs `ci.yml`, builds the archive and creates
  a GitHub release with the archive and the changelog of this version.
{%- if cookiecutter.publish_to_galaxy == "yes" %}
  Then it publishes the archive to Ansible Galaxy.
{%- endif %}
  The archive and the changelog are built by a job that can only read the repository. The job that
  may write to it only downloads both and runs `gh`.

Dependabot updates the versions of the actions. It does not update `antsibull-nox` in
`noxfile.py`: when the version of the `antsibull-nox` workflow in `ci.yml` changes, set the same
version there.
{%- if cookiecutter.publish_to_galaxy == "yes" %}

## Ansible Galaxy

Before the first release, add a repository secret named `GALAXY_API_KEY` with the API token of a
Galaxy account that may publish to the namespace `{{ cookiecutter.namespace }}`.

If a job of the release workflow fails after the collection was published, use "Re-run failed
jobs", not "Re-run all jobs": Galaxy does not accept the same version twice.
{%- endif %}
{%- endif %}

## License

{% if cookiecutter.license == "None" -%}
No license is granted. All rights remain with the author: without their permission, nobody else
may use, copy, change or distribute this collection. Ansible Galaxy only accepts collections with
a license.
{%- else -%}
{{ cookiecutter.license }}, see [LICENSE](LICENSE).
{%- endif %}
