"""Reject invalid input before the project is generated."""

import keyword
import re
import sys

# tojson turns every value into a safe Python string literal.
# fmt: off
NAMESPACE = {{ cookiecutter.namespace | tojson }}  # noqa: F821
NAME = {{ cookiecutter.name | tojson }}  # noqa: F821
LICENSE = {{ cookiecutter.license | tojson }}  # noqa: F821
CI = {{ cookiecutter.ci | tojson }}  # noqa: F821
PUBLISH_TO_GALAXY = {{ cookiecutter.publish_to_galaxy | tojson }}  # noqa: F821
# fmt: on

IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]*$")


def is_valid_identifier(value: str) -> bool:
    """Check a namespace or collection name against the Galaxy rules."""
    return bool(IDENTIFIER.fullmatch(value)) and "__" not in value and not keyword.iskeyword(value)


def find_errors() -> list[str]:
    """Return one message for every problem with the input."""
    errors = [
        f"{field} {value!r} is invalid: use lowercase letters, digits and single "
        "underscores, start with a letter and do not use a Python keyword."
        for field, value in (("namespace", NAMESPACE), ("name", NAME))
        if not is_valid_identifier(value)
    ]
    if PUBLISH_TO_GALAXY == "yes" and CI == "none":
        errors.append("publish_to_galaxy needs a CI system, but ci is 'none'.")
    if PUBLISH_TO_GALAXY == "yes" and LICENSE == "None":
        errors.append("publish_to_galaxy needs a license, but license is 'None'.")
    return errors


def main() -> int:
    """Print all errors and return the exit code."""
    errors = find_errors()
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
