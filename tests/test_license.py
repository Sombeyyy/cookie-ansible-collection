"""Tests for the license selection."""

from datetime import UTC, datetime

import pytest
import yaml
from conftest import TEMPLATE_DIR

LICENSE_DIR = TEMPLATE_DIR / "{{ cookiecutter.namespace }}.{{ cookiecutter.name }}" / "licenses"
VERBATIM = ["GPL-3.0-or-later", "Apache-2.0", "MPL-2.0", "LGPL-3.0-or-later", "AGPL-3.0-or-later"]

HEADINGS = {
    "GPL-3.0-or-later": "GNU GENERAL PUBLIC LICENSE",
    "MIT": "MIT License",
    "BSD-3-Clause": "Redistribution and use",
    "Apache-2.0": "Apache License",
    "MPL-2.0": "Mozilla Public License Version 2.0",
    "LGPL-3.0-or-later": "GNU LESSER GENERAL PUBLIC LICENSE",
    "AGPL-3.0-or-later": "GNU AFFERO GENERAL PUBLIC LICENSE",
}


@pytest.mark.parametrize("spdx, heading", HEADINGS.items())
def test_license_text(bake, spdx, heading):
    p = bake(license=spdx)
    assert heading in (p / "LICENSE").read_text(encoding="utf-8")
    assert yaml.safe_load((p / "galaxy.yml").read_text(encoding="utf-8"))["license"] == [spdx]
    assert not (p / "licenses").exists()


@pytest.mark.parametrize("spdx", ["MIT", "BSD-3-Clause"])
def test_copyright_line(bake, spdx):
    path = bake(license=spdx, author_name="Jörg O'Neil") / "LICENSE"
    text = path.read_text(encoding="utf-8")
    assert f"{datetime.now(UTC).year} Jörg O'Neil" in text
    assert "<year>" not in text


@pytest.mark.parametrize("spdx", VERBATIM)
def test_text_is_not_altered(bake, spdx):
    assert (bake(license=spdx) / "LICENSE").read_bytes() == (
        LICENSE_DIR / f"{spdx}.txt"
    ).read_bytes()


def test_lgpl_includes_gpl(bake):
    path = bake(license="LGPL-3.0-or-later") / "LICENSE"
    assert "GNU GENERAL PUBLIC LICENSE" in path.read_text(encoding="utf-8")


def test_no_license(bake):
    p = bake(license="None")
    assert not (p / "LICENSE").exists() and not (p / "licenses").exists()
    assert "license" not in yaml.safe_load((p / "galaxy.yml").read_text(encoding="utf-8"))


def test_regeneration_keeps_own_files_in_licenses_directory(bake):
    p = bake()
    own = p / "licenses" / "vendored.txt"
    own.parent.mkdir()
    own.write_text("third party\n", encoding="utf-8")
    bake(overwrite=True)
    assert [path.name for path in own.parent.iterdir()] == ["vendored.txt"]


@pytest.mark.parametrize("spdx", HEADINGS)
def test_text_has_no_typographic_quotes(spdx):
    # ansible-test sanity checks every text file of the collection, including LICENSE.
    text = (LICENSE_DIR / f"{spdx}.txt").read_text(encoding="utf-8")
    assert not set(text) & set("‘’“”")
