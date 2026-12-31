"""Shared fixtures for NewPipe provider tests."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from music_assistant.providers.newpipe import SUPPORTED_FEATURES, NewPipeProvider


@pytest.fixture
def provider() -> NewPipeProvider:
    """Create a real NewPipeProvider with mocked dependencies."""
    mass = Mock()
    manifest = Mock()
    manifest.domain = "newpipe"
    config = Mock()
    config.instance_id = "newpipe--test123"
    config.name = "NewPipe Test"
    config.enabled = True
    config.get_value.side_effect = lambda key, default=None: default
    prov = NewPipeProvider(mass, manifest, config, SUPPORTED_FEATURES)
    prov.ytdlp_sem = asyncio.Semaphore(4)
    prov._search_tasks = set()
    # bypass the server's cache
    prov._search_part = NewPipeProvider._search_part.__wrapped__.__get__(prov)
    return prov
