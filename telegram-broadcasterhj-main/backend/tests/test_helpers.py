"""Unit tests for pure helpers added during the refactor pass.

Covers: _split_person_line, _build_message, _group_title,
        _normalize_username_base, _random_suffix, _username_base_for,
        _describe_me (import-only), and that the new step helpers exist
        and are wired in server.py.
"""
import re
import sys
import string
import inspect

sys.path.insert(0, "/app/backend")

import server  # noqa: E402
from server import (  # noqa: E402
    _split_person_line,
    _build_message,
    _group_title,
    _normalize_username_base,
    _random_suffix,
    _username_base_for,
    _describe_me,
    _load_credentials,
    _get_existing_client,
    _load_filtered_contacts,
    _create_supergroup,
    _invite_filtered_users,
    _assign_public_username,
    _apply_avatar,
    _send_group_message,
    _process_group,
    _parse_people,
    ExecuteIn,
)


# ---------- new helpers exist and are wired ----------
class TestNewHelpersExist:
    def test_all_expected_helpers_importable(self):
        for name in [
            "_split_person_line", "_build_message", "_group_title",
            "_username_base_for", "_normalize_username_base",
            "_describe_me", "_load_credentials", "_get_existing_client",
            "_load_filtered_contacts", "_create_supergroup",
            "_invite_filtered_users", "_assign_public_username",
            "_apply_avatar", "_send_group_message", "_process_group",
        ]:
            assert hasattr(server, name), f"server.{name} missing"
            assert callable(getattr(server, name)), f"server.{name} not callable"


# ---------- _split_person_line ----------
class TestSplitPersonLine:
    def test_pipe(self):
        assert _split_person_line("A | B | C") == ["A", "B", "C"]

    def test_tab(self):
        assert _split_person_line("A\tB\tC") == ["A", "B", "C"]

    def test_comma(self):
        assert _split_person_line("A, B, C") == ["A", "B", "C"]

    def test_double_space(self):
        assert _split_person_line("A  B  C") == ["A", "B", "C"]

    def test_pipe_wins_over_others(self):
        # If both pipe and comma exist, pipe takes precedence.
        assert _split_person_line("A | B, X | C") == ["A", "B, X", "C"]


# ---------- _build_message ----------
class TestBuildMessage:
    def test_no_person_returns_base_text_unchanged(self):
        base = "Hello team!"
        assert _build_message(base, None) == base

    def test_with_person_appends_name_dob_single_line(self):
        """Updated spec (per operator screenshot): append '<name> <dob>' on a single line
        WITHOUT any 'ФИО:' prefix so it visually matches the rows in the base list."""
        base = "Hello team!"
        person = {"name": "Ivan Petrov", "dob": "01.01.2000"}
        out = _build_message(base, person)
        assert out == f"{base}\n\nIvan Petrov 01.01.2000"
        # Old formats must be gone
        assert "Full Name:" not in out
        assert "Date of Birth:" not in out
        assert "ФИО" not in out, f"Output must NOT contain 'ФИО' prefix: {out!r}"

    def test_never_contains_phone_digits(self):
        base = "Hello"
        person = {"name": "Ivan", "dob": "01.01.2000"}
        out = _build_message(base, person)
        # Very defensive: no long digit-run that looks like a phone
        assert not re.search(r"\+?\d{7,}", out), f"Phone-like digits leaked: {out}"


# ---------- _group_title ----------
class TestGroupTitle:
    def test_template_with_placeholder(self):
        assert _group_title("Учебная группа {n}", 3, 5) == "Учебная группа 3"

    def test_plain_template_single_group(self):
        # Template without {n} is used AS-IS for every group (no auto-numbering per new spec).
        assert _group_title("Test", 1, 1) == "Test"

    def test_plain_template_multi_group_no_auto_number(self):
        # NEW SPEC: template WITHOUT '{n}' returned AS-IS for every idx (no auto-numbering).
        assert _group_title("Test", 2, 5) == "Test"
        assert _group_title("Учебная группа", 1, 5) == "Учебная группа"
        assert _group_title("Учебная группа", 3, 5) == "Учебная группа"

    def test_placeholder_still_interpolated(self):
        assert _group_title("Group {n}", 2, 5) == "Group 2"


# ---------- _normalize_username_base ----------
class TestNormalizeUsernameBase:
    def test_cyrillic_only_becomes_ascii_alphanumeric(self):
        base = _normalize_username_base("учебная группа 1")
        assert re.fullmatch(r"[a-zA-Z0-9_]+", base), (
            f"Base must be alnum/underscore only, got {base!r}"
        )
        assert base[0].isalpha(), f"Base must start with a letter, got {base!r}"
        assert 5 <= len(base) <= 32, f"Base length out of range: {base!r}"

    def test_short_input_padded(self):
        base = _normalize_username_base("ab")
        assert len(base) >= 5

    def test_leading_digit_prefixed(self):
        base = _normalize_username_base("123abc")
        assert base[0].isalpha()

    def test_length_capped_at_32(self):
        base = _normalize_username_base("a" * 100)
        assert len(base) <= 32


# ---------- _random_suffix ----------
class TestRandomSuffix:
    def test_uses_secrets_module(self):
        # server imports secrets as _secrets — verify presence
        assert hasattr(server, "_secrets"), "server must import `secrets` (as _secrets)"
        # Confirm _random_suffix source references _secrets, not `random`
        src = inspect.getsource(server._random_suffix)
        assert "_secrets" in src, "_random_suffix must use the secrets module"
        assert "random.choice" not in src and "random.randint" not in src, (
            "_random_suffix must not use the stdlib random module"
        )

    def test_length_and_alphabet(self):
        for n in (1, 4, 5, 10):
            s = _random_suffix(n)
            assert len(s) == n, f"expected len {n}, got {len(s)}: {s!r}"
            allowed = set(string.ascii_lowercase + string.digits)
            assert set(s).issubset(allowed), f"unexpected chars in {s!r}"


# ---------- _username_base_for ----------
class TestUsernameBaseFor:
    def _mk(self, username_template=None, group_name_template="Учебная группа {n}"):
        return ExecuteIn(
            phone="+380111111111",
            group_count=3,
            group_name_template=group_name_template,
            username_template=username_template,
            message_text="hi",
            people_list="A | B",
            avatar_b64=None,
        )

    def test_uses_username_template_when_provided(self):
        params = self._mk(username_template="study_group_{n}")
        base = _username_base_for(params, 2)
        # {n} interpolated
        assert "2" in base
        assert re.fullmatch(r"[a-zA-Z0-9_]+", base)
        assert base[0].isalpha()

    def test_falls_back_to_group_name(self):
        params = self._mk(username_template=None)
        base = _username_base_for(params, 1)
        assert re.fullmatch(r"[a-zA-Z0-9_]+", base)
        assert base[0].isalpha()


# ---------- Regression: _parse_people still returns shape ----------
class TestParsePeopleShapeStable:
    """Refactor must not change the return shape of _parse_people."""

    def _check(self, raw, expected):
        got = _parse_people(raw)
        assert got == expected, f"raw={raw!r}\n expected={expected}\n got={got}"
        # phone digits must not appear anywhere
        digits = re.sub(r"\D", "", str(got))
        assert "380" not in digits or all("380" not in v for v in [r["name"] + r["dob"] for r in got]), (
            "Phone digits leaked"
        )

    def test_pipe(self):
        self._check(
            "John | 01.01.2000 | +380123",
            [{"name": "John", "dob": "01.01.2000"}],
        )

    def test_tab(self):
        self._check(
            "John\t01.01.2000\t+380123",
            [{"name": "John", "dob": "01.01.2000"}],
        )

    def test_comma(self):
        self._check(
            "John, 01.01.2000, +380123",
            [{"name": "John", "dob": "01.01.2000"}],
        )

    def test_double_space(self):
        self._check(
            "John  01.01.2000  +380123",
            [{"name": "John", "dob": "01.01.2000"}],
        )


# ---------- Tunables sanity ----------
class TestTunablesExist:
    def test_module_level_constants(self):
        for const in ("GROUP_INTERVAL_SEC", "FLOOD_WAIT_CAP_SEC",
                      "RETRY_ATTEMPTS", "USERNAME_MAX_TRIES",
                      "USERNAME_SUFFIX_LEN"):
            assert hasattr(server, const), f"missing tunable {const}"


# ---------- _describe_me is defined and awaitable ----------
class TestDescribeMe:
    def test_is_coroutine_function(self):
        assert inspect.iscoroutinefunction(_describe_me)
