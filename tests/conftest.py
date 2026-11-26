"""Keep the automation supervisor off unless a test opts in.

The unified server starts it when IK5_AUTOMATION_SUPERVISOR is unset. Tests
stay deterministic by default and turn it on explicitly.
"""

import os


def pytest_configure(config):
    os.environ.setdefault("IK5_AUTOMATION_SUPERVISOR", "0")
