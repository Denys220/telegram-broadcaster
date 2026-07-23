"""Unit tests for _parse_people (multi-separator) and _fetch_contacts helper.

These tests import directly from server.py — no HTTP round-trip and no Telegram network calls.
"""
import sys
import inspect
import re

# Make backend importable
sys.path.insert(0, "/app/backend")

from server import _parse_people, _fetch_contacts  # noqa: E402


# ---------- _parse_people separator support ----------
class TestParsePeopleSeparators:
    """Ensure _parse_people accepts '|', ',', tab, and 2+ whitespace separators."""

    def _assert_two_records_no_phone(self, records, expected_phones):
        """Common assertions: exactly 2 records, only {name, dob}, no phone digits leak."""
        assert isinstance(records, list)
        assert len(records) >= 2, f"Expected >=2 records, got {len(records)}: {records}"
        for rec in records:
            # only name + dob allowed
            assert set(rec.keys()) == {"name", "dob"}, f"Unexpected keys: {rec.keys()}"
            assert rec["name"], "name must be non-empty"
            assert rec["dob"], "dob must be non-empty"
        # phone must never appear anywhere in serialized output
        blob = str(records)
        for ph in expected_phones:
            digits = re.sub(r"\D", "", ph)
            assert digits not in re.sub(r"\D", "", blob), (
                f"Phone digits '{digits}' leaked into parsed output: {blob}"
            )

    def test_pipe_separator(self):
        raw = (
            "John Smith | 01.01.2000 | +380123\n"
            "Jane Doe | 15.06.1999 | +380456\n"
        )
        recs = _parse_people(raw)
        self._assert_two_records_no_phone(recs, ["+380123", "+380456"])
        assert recs[0] == {"name": "John Smith", "dob": "01.01.2000"}
        assert recs[1] == {"name": "Jane Doe", "dob": "15.06.1999"}

    def test_comma_separator(self):
        raw = (
            "John Smith, 01.01.2000, +380123\n"
            "Jane Doe, 15.06.1999, +380456\n"
        )
        recs = _parse_people(raw)
        self._assert_two_records_no_phone(recs, ["+380123", "+380456"])
        assert recs[0] == {"name": "John Smith", "dob": "01.01.2000"}
        assert recs[1] == {"name": "Jane Doe", "dob": "15.06.1999"}

    def test_tab_separator(self):
        raw = (
            "John Smith\t01.01.2000\t+380123\n"
            "Jane Doe\t15.06.1999\t+380456\n"
        )
        recs = _parse_people(raw)
        self._assert_two_records_no_phone(recs, ["+380123", "+380456"])
        assert recs[0] == {"name": "John Smith", "dob": "01.01.2000"}
        assert recs[1] == {"name": "Jane Doe", "dob": "15.06.1999"}

    def test_double_whitespace_separator(self):
        raw = (
            "John Smith  01.01.2000  +380123\n"
            "Jane Doe   15.06.1999   +380456\n"
        )
        recs = _parse_people(raw)
        self._assert_two_records_no_phone(recs, ["+380123", "+380456"])
        assert recs[0] == {"name": "John Smith", "dob": "01.01.2000"}
        assert recs[1] == {"name": "Jane Doe", "dob": "15.06.1999"}

    def test_mixed_lines_are_parsed_line_by_line(self):
        """Different separators on different lines still parse correctly."""
        raw = (
            "John Smith | 01.01.2000 | +380123\n"
            "Jane Doe, 15.06.1999, +380456\n"
            "Bob Ross\t02.02.2002\t+380789\n"
        )
        recs = _parse_people(raw)
        assert len(recs) == 3
        for rec in recs:
            assert set(rec.keys()) == {"name", "dob"}
        blob = re.sub(r"\D", "", str(recs))
        for ph in ("380123", "380456", "380789"):
            assert ph not in blob, f"phone digits '{ph}' leaked into {recs}"

    def test_empty_lines_skipped(self):
        raw = "\n\nJohn | 01.01.2000\n\n"
        recs = _parse_people(raw)
        assert len(recs) == 1
        assert recs[0] == {"name": "John", "dob": "01.01.2000"}

    def test_line_with_only_name_skipped(self):
        raw = "Solo Name\nJohn | 01.01.2000 | +380"
        recs = _parse_people(raw)
        # first line has no separator+dob -> skipped
        assert len(recs) == 1
        assert recs[0]["name"] == "John"


# ---------- _fetch_contacts helper ----------
class TestFetchContactsHelper:
    def test_helper_is_defined_and_uses_GetContactsRequest(self):
        assert callable(_fetch_contacts), "_fetch_contacts must be defined"
        src = inspect.getsource(_fetch_contacts)
        assert "GetContactsRequest" in src, (
            "_fetch_contacts must call functions.contacts.GetContactsRequest"
        )
        # The removed shortcut may appear only inside the docstring for documentation.
        # Ensure the *actual body* doesn't call the shortcut.
        # Strip the docstring, then look for a call.
        body_src = re.sub(r'""".*?"""', "", src, flags=re.S)
        assert not re.search(r"\.get_contacts\s*\(", body_src), (
            "_fetch_contacts body must not call the removed .get_contacts() shortcut"
        )

    def test_no_get_contacts_shortcut_used_anywhere_in_server(self):
        """Grep server.py source for the removed Telethon shortcut.
        Only the docstring mention inside _fetch_contacts is acceptable."""
        import server as srv
        src = inspect.getsource(srv)
        # find all occurrences of the pattern `.get_contacts(` (function call form)
        calls = re.findall(r"\.get_contacts\s*\(", src)
        assert calls == [], f"Found forbidden get_contacts() call(s): {calls}"
