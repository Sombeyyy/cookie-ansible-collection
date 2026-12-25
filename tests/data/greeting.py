#!/usr/bin/python
# SPDX-FileCopyrightText: 2026 Test User
# SPDX-License-Identifier: MIT
"""Test content for the template tests: a small module without a GPL header."""

from __future__ import annotations

DOCUMENTATION = r"""
module: greeting
short_description: Return a greeting
version_added: 0.1.0
description:
  - Build a greeting for a name.
  - The module changes nothing on the target.
options:
  name:
    description: Who to greet.
    type: str
    required: true
attributes:
  check_mode:
    description: Can run in check mode and return the same result.
    support: full
  diff_mode:
    description: Returns no diff, because nothing changes.
    support: none
author:
  - Test User (@testuser)
"""

EXAMPLES = r"""
- name: Greet the world
  acme.web.greeting:
    name: World
"""

RETURN = r"""
greeting:
  description: The greeting.
  returned: success
  type: str
  sample: Hello, World!
"""

from ansible.module_utils.basic import AnsibleModule


def main() -> None:
    """Run the module."""
    module = AnsibleModule(
        argument_spec={"name": {"type": "str", "required": True}},
        supports_check_mode=True,
    )
    module.exit_json(changed=False, greeting=f"Hello, {module.params['name']}!")


if __name__ == "__main__":
    main()
