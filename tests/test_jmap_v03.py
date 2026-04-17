from __future__ import annotations

# ── _normalize_utcdate regression tests ────────────────────────────

def test_normalize_utcdate_bare_date():
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate("2026-04-11") == "2026-04-11T00:00:00Z"


def test_normalize_utcdate_naive_datetime():
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate("2026-04-17T18:16:23") == "2026-04-17T18:16:23Z"


def test_normalize_utcdate_already_utcdate():
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate("2026-04-17T18:16:23Z") == "2026-04-17T18:16:23Z"


def test_normalize_utcdate_strips_microseconds():
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate(
        "2026-04-17T18:16:23.454444Z"
    ) == "2026-04-17T18:16:23Z"


def test_normalize_utcdate_converts_plus_zero_offset():
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate(
        "2026-04-17T18:16:23+00:00"
    ) == "2026-04-17T18:16:23Z"


def test_normalize_utcdate_converts_plus_zero_with_microseconds():
    """The exact format datetime.now(timezone.utc).isoformat() produces."""
    from courier.jmap import JMAPClient
    assert JMAPClient._normalize_utcdate(
        "2026-04-17T18:16:23.454444+00:00"
    ) == "2026-04-17T18:16:23Z"


def test_normalize_utcdate_rejects_non_utc_offset():
    from courier.jmap import JMAPClient
    import pytest
    with pytest.raises(ValueError, match="must be UTC"):
        JMAPClient._normalize_utcdate("2026-04-17T18:16:23-05:00")
