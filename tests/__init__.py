"""Shared unittest guards for offline and explicitly enabled Docker tests."""

import os
import unittest
from unittest.mock import patch


docker_integration = unittest.skipUnless(
    os.environ.get("OPSPILOT_DOCKER_TESTS") == "1", "Docker integration requires OPSPILOT_DOCKER_TESTS=1",
)


class NoGeminiTestCase(unittest.TestCase):
    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        super().setUp()
        self.start_patch(patch("agent.model.urlopen", side_effect=AssertionError("Live Gemini is disabled in tests")))


class OfflineTestCase(NoGeminiTestCase):
    def setUp(self):
        super().setUp()
        for target in ("socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex", "subprocess.Popen"):
            self.start_patch(patch(target, side_effect=AssertionError(f"Offline test attempted {target}")))
