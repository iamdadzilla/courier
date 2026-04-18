"""v0.4 unit tests — pure helpers on JMAPClient."""
from __future__ import annotations

from courier.jmap import JMAPClient

# ── _strip_quoted_reply ──────────────────────────────────────────────


class TestStripQuotedReply:
    """The three quote patterns the plan calls out."""

    def test_outlook_original_message_header(self):
        body = (
            "Thanks — sounds good.\n"
            "\n"
            "-----Original Message-----\n"
            "From: Alice\n"
            "To: Bob\n"
            "\n"
            "Here's the original\n"
        )
        result = JMAPClient._strip_quoted_reply(body)
        assert "Thanks — sounds good." in result
        assert "Original Message" not in result
        assert "Here's the original" not in result

    def test_on_date_wrote_with_quote_lines(self):
        body = (
            "Short reply.\n"
            "\n"
            "On 2026-04-17, Alice <a@example.com> wrote:\n"
            "> Original body line 1\n"
            "> Original body line 2\n"
        )
        result = JMAPClient._strip_quoted_reply(body)
        assert "Short reply." in result
        assert "Alice <a@example.com> wrote" not in result
        assert "Original body line 1" not in result

    def test_trailing_quoted_block(self):
        body = (
            "My reply here.\n"
            "\n"
            "> Some prior line\n"
            "> Another prior line\n"
        )
        result = JMAPClient._strip_quoted_reply(body)
        assert "My reply here." in result
        assert "Some prior line" not in result

    def test_no_quote_returns_unchanged(self):
        body = "Plain message with no quote.\n\nSecond paragraph."
        assert JMAPClient._strip_quoted_reply(body) == body

    def test_only_quote_returns_empty_or_whitespace(self):
        body = (
            "On 2026-04-17, Alice wrote:\n"
            "> All of this is quote\n"
        )
        result = JMAPClient._strip_quoted_reply(body)
        assert "Alice wrote" not in result
        assert "All of this is quote" not in result

    def test_strips_trailing_whitespace(self):
        body = "hello\n\n\n"
        assert JMAPClient._strip_quoted_reply(body) == "hello"

    def test_handles_empty_string(self):
        assert JMAPClient._strip_quoted_reply("") == ""

    def test_preserves_internal_blank_lines(self):
        body = "Paragraph one.\n\nParagraph two.\n\n-----Original Message-----\nquoted"
        result = JMAPClient._strip_quoted_reply(body)
        assert "Paragraph one." in result
        assert "Paragraph two." in result
        assert "quoted" not in result
