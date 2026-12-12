"""Failure-phase labels only. No exception inspection, I/O or execution authority.

Inactive outside permission-preflight. Boundaries are leaves; unexpected nesting
and independent failures (including cleanup) collapse to UNCLASSIFIED. No error
objects, messages, paths, provider data or phase history are retained.
"""

from contextlib import contextmanager
from contextvars import ContextVar

BINDING = "CREDENTIAL_BINDING_OR_MAIN"
TOKEN = "TOKEN"
SECRET = "EXACT_SECRET"
PROXY = "PROXY_STARTUP"
CONNECT = "READER_CONNECT_TARGET"
IDENTITY = "IDENTITY_SETTINGS"
CLEANUP = "CLEANUP"
UNCLASSIFIED = "UNCLASSIFIED"
PHASES = frozenset((BINDING, TOKEN, SECRET, PROXY, CONNECT, IDENTITY, CLEANUP))
_ACTIVE = ContextVar("fl03_permission_preflight_failure_phase", default=None)


class State:
    __slots__ = ("_phase", "_failures", "_depth")

    def __init__(self):
        self._phase, self._failures, self._depth = UNCLASSIFIED, 0, 0

    def failed(self, code):
        self._failures = min(2, self._failures + 1)
        self._phase = (
            code
            if self._failures == 1 and type(code) is str and code in PHASES
            else UNCLASSIFIED
        )


def label(state):
    if (
        type(state) is State
        and type(state._failures) is int
        and state._failures == 1
        and type(state._phase) is str
        and state._phase in PHASES
    ):
        return state._phase
    return UNCLASSIFIED


def unexpected(state):
    if type(state) is State:
        state.failed(UNCLASSIFIED)


@contextmanager
def scope():
    state = _ACTIVE.get()
    if type(state) is State:
        yield state
        return
    state = State()
    token = _ACTIVE.set(state)
    try:
        yield state
    finally:
        _ACTIVE.reset(token)


@contextmanager
def observe(code):
    state = _ACTIVE.get()
    if type(state) is not State:
        yield
        return
    before = state._failures
    state._depth += 1
    try:
        yield
    except Exception:
        # Never guess which of overlapping boundaries originated a fault.
        # Outer propagation is not a new independent failure.
        if state._failures == before:
            state.failed(code if state._depth == 1 else UNCLASSIFIED)
        raise
    finally:
        state._depth -= 1
