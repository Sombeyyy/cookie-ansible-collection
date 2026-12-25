# SPDX-FileCopyrightText: 2026 Test User
# SPDX-License-Identifier: MIT
"""Test content for the template tests: the unit test of the greeting module."""

from __future__ import annotations

import json

import pytest
from ansible.module_utils.testing import patch_module_args
from ansible_collections.acme.web.plugins.modules import greeting


def test_returns_greeting(capsys):
    with patch_module_args({"name": "World"}), pytest.raises(SystemExit):
        greeting.main()

    result = json.loads(capsys.readouterr().out)
    assert result["greeting"] == "Hello, World!"
    assert result["changed"] is False
