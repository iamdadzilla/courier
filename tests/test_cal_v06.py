"""v0.6 regression suite — calendar_update line-folding fix (closes #45).

Bug #45: `calendar_update(summary=...)` left a stale tail of the previous
SUMMARY when the new value was shorter, and the corruption compounded on
retry. Root cause: iCalendar line folding (RFC 5545 §3.1) wraps long
property values across multiple physical lines with a leading-space
continuation marker. The old property-replacement walk matched only the
first physical line; orphaned continuations got unfolded against the new
value by the CalDAV server, producing ``new + leftover-tail``.

These tests pin the unfold-first behavior so the bug doesn't return.
"""

from __future__ import annotations

from courier.cal import CalDAVClient

# ---------------------------------------------------------------------------
# _unfold_ical_lines — the new helper
# ---------------------------------------------------------------------------


class TestUnfoldIcalLines:
    """RFC 5545 §3.1 unfolding: continuation lines start with space or tab."""

    def test_no_folding_returns_lines_verbatim(self):
        text = "BEGIN:VEVENT\r\nSUMMARY:Short\r\nEND:VEVENT\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert result == [
            "BEGIN:VEVENT\r",
            "SUMMARY:Short\r",
            "END:VEVENT\r",
            "",  # trailing newline produces empty
        ]

    def test_space_continuation_merges_into_previous_line(self):
        text = "SUMMARY:Long first part of\r\n second part\r\nEND:VEVENT\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        # Continuation merged; leading space stripped
        assert result[0] == "SUMMARY:Long first part ofsecond part\r"
        assert result[1] == "END:VEVENT\r"

    def test_tab_continuation_merges_into_previous_line(self):
        text = "SUMMARY:first\r\n\tsecond\r\nEND:VEVENT\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert result[0] == "SUMMARY:firstsecond\r"

    def test_multiple_continuation_lines_all_merge(self):
        text = "SUMMARY:one\r\n two\r\n three\r\n four\r\nEND:VEVENT\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert result[0] == "SUMMARY:onetwothreefour\r"

    def test_cr_preserved_from_final_continuation_segment(self):
        # Last segment without \r → resulting logical line has no \r
        text = "SUMMARY:one\r\n two"
        result = CalDAVClient._unfold_ical_lines(text)
        assert result == ["SUMMARY:onetwo"]

    def test_continuation_before_property_treated_as_continuation(self):
        """Continuations only fold backward — a continuation line never
        starts a new logical line."""
        text = "SUMMARY:a\r\n cont\r\nLOCATION:x\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert result[0] == "SUMMARY:acont\r"
        assert result[1] == "LOCATION:x\r"

    def test_orphan_continuation_at_start_preserved_verbatim(self):
        """Malformed input shouldn't lose data — keep the orphan line."""
        text = " orphan\r\nBEGIN:VEVENT\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert " orphan\r" in result

    def test_empty_input_returns_empty_marker(self):
        assert CalDAVClient._unfold_ical_lines("") == [""]

    def test_blank_line_is_not_a_continuation(self):
        """A literal blank line (no leading space) starts its own logical
        line — not merged into the previous one."""
        text = "SUMMARY:a\r\n\r\nLOCATION:x\r\n"
        result = CalDAVClient._unfold_ical_lines(text)
        assert "SUMMARY:a\r" in result
        # The blank line should appear as its own entry, not merged
        assert "\r" in result


# ---------------------------------------------------------------------------
# Bug #45 — the actual reported symptom
# ---------------------------------------------------------------------------


def _folded_event_ical(summary: str, fold_at: int = 73) -> str:
    """Build a VEVENT whose SUMMARY is folded at ``fold_at`` octets, the way
    Fastmail (and most other CalDAV servers) wrap long property lines.

    Synthetic — we want a reliable folded-input fixture independent of any
    real server's quirks. The fold-at default of 73 is conservative (RFC
    5545 says ≤75 octets including any trailing CRLF, so most serializers
    pick 73-75 to leave headroom for the CRLF).
    """
    line = f"SUMMARY:{summary}"
    if len(line) <= fold_at:
        wrapped = line + "\r\n"
    else:
        wrapped = line[:fold_at] + "\r\n " + line[fold_at:] + "\r\n"
    return (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:test-uid-001\r\n"
        f"{wrapped}"
        "DTSTART:20260530T100000Z\r\n"
        "DTEND:20260530T110000Z\r\n"
        "TRANSP:OPAQUE\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )


class TestCalendarUpdateFoldedSummary:
    """Bug #45: shrinking SUMMARY on a folded line corrupted the value."""

    REPORTED_OLD = (
        "Acme In-Person — Springfield, the lead facilitating with a colleague observing"
    )
    REPORTED_NEW = "Acme Virtual — Springfield AM+PM (a colleague facilitating, the lead producing)"
    # Since #77 (2026-11-02) TEXT values are escaped per RFC 5545 §3.3.11 on
    # write, so the stored SUMMARY carries an escaped comma. vobject
    # unescapes on read — the round-tripped value is unchanged.
    REPORTED_NEW_STORED = REPORTED_NEW.replace(",", "\\,")

    def test_summary_shrink_replaces_does_not_append_tail(self):
        """The exact reported scenario: long folded SUMMARY → shorter SUMMARY.
        Result must equal the new value EXACTLY — no orphan continuation
        characters appended to the end."""
        ical = _folded_event_ical(self.REPORTED_OLD)
        out = CalDAVClient._apply_update_to_ical(ical, summary=self.REPORTED_NEW)

        # The SUMMARY line in the output must be the new value, with no
        # leftover continuation lines anywhere in the VEVENT.
        summary_lines = [
            line for line in out.split("\n")
            if line.startswith("SUMMARY:")
        ]
        assert len(summary_lines) == 1, f"expected exactly 1 SUMMARY line, got {summary_lines}"
        assert summary_lines[0].rstrip("\r") == f"SUMMARY:{self.REPORTED_NEW_STORED}"

        # No orphan continuation lines (would start with space or tab)
        # remain anywhere in the output — those would unfold against the
        # new SUMMARY on the server side and reproduce the bug.
        orphans = [
            line for line in out.split("\n")
            if line.startswith(" ") or line.startswith("\t")
        ]
        assert orphans == [], f"orphan continuation lines remained: {orphans!r}"

    def test_summary_update_is_idempotent_on_folded_input(self):
        """Calling update twice with the same value must converge, not
        compound the corruption."""
        ical = _folded_event_ical(self.REPORTED_OLD)
        once = CalDAVClient._apply_update_to_ical(ical, summary=self.REPORTED_NEW)
        twice = CalDAVClient._apply_update_to_ical(once, summary=self.REPORTED_NEW)

        # The SUMMARY line is identical after the second call
        def summary_of(text: str) -> str:
            for line in text.split("\n"):
                if line.startswith("SUMMARY:"):
                    return line.rstrip("\r")
            raise AssertionError("no SUMMARY line found")

        assert summary_of(once) == summary_of(twice)
        assert summary_of(twice) == f"SUMMARY:{self.REPORTED_NEW_STORED}"

    def test_location_shrink_on_folded_line(self):
        """Same bug class as SUMMARY — LOCATION goes through the same walk."""
        long_loc = "Springfield Hotel, 990 Springfield Road, Springfield, NJ 07733, USA"
        ical = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:loc-test\r\n"
            f"LOCATION:{long_loc[:50]}\r\n {long_loc[50:]}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._apply_update_to_ical(ical, location="Zoom")
        loc_lines = [line for line in out.split("\n") if line.startswith("LOCATION:")]
        assert len(loc_lines) == 1
        assert loc_lines[0].rstrip("\r") == "LOCATION:Zoom"
        # No orphan continuations
        assert not any(
            line.startswith(" ") or line.startswith("\t")
            for line in out.split("\n")
        )

    def test_description_shrink_on_folded_line(self):
        """Same bug class as SUMMARY — DESCRIPTION goes through the same walk."""
        long_desc = "A" * 200  # forces fold
        ical = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:desc-test\r\n"
            f"DESCRIPTION:{long_desc[:73]}\r\n {long_desc[73:146]}\r\n {long_desc[146:]}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._apply_update_to_ical(ical, description="short")
        desc_lines = [line for line in out.split("\n") if line.startswith("DESCRIPTION:")]
        assert len(desc_lines) == 1
        assert desc_lines[0].rstrip("\r") == "DESCRIPTION:short"

    def test_unrelated_folded_property_left_intact(self):
        """When we don't touch a property, its folded form is unfolded but
        the value must be preserved exactly — no data loss for properties
        the caller didn't ask to change."""
        long_loc = "X" * 100  # forces fold
        ical = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:passthru\r\n"
            "SUMMARY:Old\r\n"
            f"LOCATION:{long_loc[:73]}\r\n {long_loc[73:]}\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        # Update SUMMARY only — LOCATION should round-trip with the same value
        out = CalDAVClient._apply_update_to_ical(ical, summary="New")
        loc_lines = [line for line in out.split("\n") if line.startswith("LOCATION:")]
        assert len(loc_lines) == 1
        assert loc_lines[0].rstrip("\r") == f"LOCATION:{long_loc}"

    def test_folded_attendee_drop_does_not_orphan_continuation(self):
        """Latent partner bug: ATTENDEE-drop also lost its continuation.
        Same fix applies — unfolded ATTENDEE is dropped as one logical line."""
        ical = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:att-test\r\n"
            "SUMMARY:Meeting\r\n"
            "ATTENDEE;RSVP=TRUE;CN=Very Long Display Name Here Forc"
            "\r\n ing-A-Fold:mailto:long@example.com\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._apply_update_to_ical(
            ical, attendees=["new@example.com"]
        )
        # No orphan continuations
        assert not any(
            line.startswith(" ") or line.startswith("\t")
            for line in out.split("\n")
        )
        # The new attendee is present
        assert any("new@example.com" in line for line in out.split("\n"))
        # The old folded one is gone (no fragment of the old display name)
        assert "long@example.com" not in out


# ---------------------------------------------------------------------------
# _update_partstat on folded ATTENDEE lines — the #46 follow-up
# ---------------------------------------------------------------------------


class TestUpdatePartstatFolded:
    """Same RFC 5545 §3.1 bug class as #45, in the RSVP path. Before the
    fix, a folded ATTENDEE whose mailto: landed on the continuation line
    never matched — the RSVP raised "no ATTENDEE line matches"."""

    def test_mailto_on_continuation_line_matches(self):
        """The failure mode: long CN parameter folds the line so mailto:
        is on the continuation. Must match and update PARTSTAT."""
        ical = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:fold-rsvp\r\n"
            "ATTENDEE;RSVP=TRUE;CN=A Very Long Display Name That Forces The"
            "\r\n  Line To Fold;PARTSTAT=NEEDS-ACTION:mailto:you@example.com\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._update_partstat(ical, "you@example.com", "ACCEPTED")
        assert "PARTSTAT=ACCEPTED" in out
        assert "PARTSTAT=NEEDS-ACTION" not in out
        # No orphan continuation lines remain
        assert not any(
            line.startswith(" ") or line.startswith("\t")
            for line in out.split("\n")
        )

    def test_partstat_param_on_continuation_line_rewritten(self):
        """PARTSTAT itself on the folded segment must be rewritten, not
        orphaned next to a rewritten first line."""
        ical = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:fold-rsvp2\r\n"
            "ATTENDEE;RSVP=TRUE;CN=Someone\r\n ;PARTSTAT=TENTATIVE"
            ":mailto:you@example.com\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._update_partstat(ical, "you@example.com", "DECLINED")
        assert "PARTSTAT=DECLINED" in out
        assert "PARTSTAT=TENTATIVE" not in out

    def test_unfolded_input_unchanged_behavior(self):
        """Regression guard: plain unfolded ATTENDEE keeps working exactly
        as before the unfold step."""
        ical = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:plain\r\n"
            "ATTENDEE;RSVP=TRUE;PARTSTAT=NEEDS-ACTION:mailto:you@example.com\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        out = CalDAVClient._update_partstat(ical, "you@example.com", "ACCEPTED")
        assert "PARTSTAT=ACCEPTED" in out

    def test_no_match_still_raises(self):
        """Fail-loud contract preserved: unknown attendee raises."""
        import pytest

        ical = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:nomatch\r\n"
            "ATTENDEE;RSVP=TRUE:mailto:someone-else@example.com\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        with pytest.raises(ValueError, match="no ATTENDEE line matches"):
            CalDAVClient._update_partstat(ical, "you@example.com", "ACCEPTED")
