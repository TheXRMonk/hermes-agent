"""Regression tests for #83220: oversized approvals.timeout must never
overflow platform wait primitives (macOS time_t OverflowError).

The clamp lives at the single config-read site (_get_approval_timeout), so
every consumer — CLI prompt thread.join, gateway poll deadline, human-wait
ceiling, and the tool_executor authorization gate — is covered at once.
"""

from __future__ import annotations

import threading

from unittest.mock import patch

from agent.deadline import MAX_SAFE_TIMEOUT_S


def _with_configured_timeout(value):
    return patch(
        "approval.context._get_approval_config",
        return_value={"timeout": value},
    )


class TestApprovalTimeoutOverflowClamp:
    def test_normal_value_passes_through(self):
        from approval.context import _get_approval_timeout

        with _with_configured_timeout(300):
            assert _get_approval_timeout() == 300

    def test_oversized_value_clamped(self):
        from approval.context import _get_approval_timeout

        with _with_configured_timeout(10**18):
            assert _get_approval_timeout() == int(MAX_SAFE_TIMEOUT_S)

    def test_invalid_value_falls_back_to_default(self):
        from approval.context import _get_approval_timeout

        with _with_configured_timeout("soon"):
            assert _get_approval_timeout() == 300

    def test_oversized_float_value_clamped(self):
        # YAML `1e18` arrives as a float, not an int — different int() path
        # than the string/int forms; the clamp must cover it too.
        from approval.context import _get_approval_timeout

        with _with_configured_timeout(1e18):
            assert _get_approval_timeout() == int(MAX_SAFE_TIMEOUT_S)



    def test_clamped_value_safe_for_lock_acquire(self):
        # The exact primitive that crashed in #83220: Lock.acquire on macOS
        # converts the relative timeout to an absolute time_t timestamp.
        from approval.context import _get_approval_timeout

        with _with_configured_timeout(10**18):
            timeout = _get_approval_timeout()
        lock = threading.Lock()
        assert lock.acquire(timeout=timeout)  # would raise OverflowError unclamped
        lock.release()


    def test_human_wait_ceiling_inherits_clamp(self):
        from approval.human_wait import human_wait_ceiling

        with _with_configured_timeout(10**18):
            ceiling = human_wait_ceiling()
        # The approval timeout reserves headroom for this margin; the final
        # wait is bounded by the native primitive, not the pre-margin cap.
        from approval.human_wait import HUMAN_WAIT_MARGIN_S
        assert ceiling == int(MAX_SAFE_TIMEOUT_S) + HUMAN_WAIT_MARGIN_S
        assert ceiling <= threading.TIMEOUT_MAX
        lock = threading.Lock()
        assert lock.acquire(timeout=ceiling)
        lock.release()

    def test_authorization_gate_timeout_safe_and_extends_with_config(self):
        # The gate bound must (a) be platform-safe with an oversized config
        # and (b) still EXTEND beyond the 360s fallback when approvals.timeout
        # is legitimately larger — clamping it down to the fallback would
        # break serialization while a real prompt is still answerable (#79719).
        from agent.tool_executor import (
            _AUTHORIZATION_GATE_LOCK_TIMEOUT_S,
            _authorization_gate_lock_timeout,
        )

        with _with_configured_timeout(10**18):
            bound = _authorization_gate_lock_timeout()
        lock = threading.Lock()
        assert lock.acquire(timeout=bound)
        lock.release()

        with _with_configured_timeout(3600):
            bound = _authorization_gate_lock_timeout()
        assert bound > _AUTHORIZATION_GATE_LOCK_TIMEOUT_S
        assert bound == 3600 + 60.0  # approvals.timeout + HUMAN_WAIT_MARGIN_S

    def test_import_failure_keeps_approval_timeout_fail_closed(self, monkeypatch):
        import builtins
        from approval.context import _get_approval_timeout

        real_import = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name == "agent.deadline" or name.startswith("agent.deadline."):
                raise ImportError("simulated packaging failure")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", blocked)
        with _with_configured_timeout(10**18):
            assert _get_approval_timeout() == 300

    def test_runtime_wait_boundaries_cover_consumers(self):
        from agent.deadline import (
            _LOOP_BLOCKED_DUMP_GRACE_S,
            _PLATFORM_WAIT_HEADROOM_S,
            clamp_timeout,
        )
        from approval.human_wait import HUMAN_WAIT_MARGIN_S, human_wait_ceiling
        from approval.clarify_gateway import resolve_clarify_timeout

        field_value = 315_360_000
        assert MAX_SAFE_TIMEOUT_S <= threading.TIMEOUT_MAX - _PLATFORM_WAIT_HEADROOM_S
        assert MAX_SAFE_TIMEOUT_S + HUMAN_WAIT_MARGIN_S <= threading.TIMEOUT_MAX
        assert MAX_SAFE_TIMEOUT_S + _LOOP_BLOCKED_DUMP_GRACE_S <= threading.TIMEOUT_MAX
        assert clamp_timeout(field_value) == MAX_SAFE_TIMEOUT_S
        assert resolve_clarify_timeout({"agent": {"clarify_timeout": field_value}}) == int(MAX_SAFE_TIMEOUT_S)
        assert resolve_clarify_timeout({"agent": {"clarify_timeout": float("inf")}}) == 90
        assert resolve_clarify_timeout({"agent": {"clarify_timeout": 0}}) == 0

        with _with_configured_timeout(field_value):
            ceiling = human_wait_ceiling()
        assert ceiling == MAX_SAFE_TIMEOUT_S + HUMAN_WAIT_MARGIN_S

        # Exercise the native wait conversion without actually waiting: an uncontended lock
        # and an already-finished thread return immediately while still validating the bound.
        lock = threading.Lock()
        assert lock.acquire(timeout=ceiling)
        lock.release()
        finished = threading.Thread(target=lambda: None)
        finished.start()
        finished.join(timeout=MAX_SAFE_TIMEOUT_S + _LOOP_BLOCKED_DUMP_GRACE_S)
        assert not finished.is_alive()
