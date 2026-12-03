"""Shared fixtures."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/ in every test."""
    yield


@pytest.fixture(autouse=True)
def mock_bluetooth_stack(mock_bleak_scanner_start):
    """Don't touch a real Bluetooth adapter (CI machines have none)."""
    yield
