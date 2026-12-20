"""The public test suite's conftest: the same isolation as the private suite, from its one home
(`_isolation.py`) — every test under a private HOME, no detached background drain.
"""
from _isolation import _isolate_machine_home  # noqa: F401 — an autouse fixture, registered by being named here
