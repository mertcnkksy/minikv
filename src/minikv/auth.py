"""Password authentication: the secret type, credential checks and password sources.

MiniKV follows Redis' ``requirepass`` model: one password for the ``default``
user, checked per connection by ``AUTH`` or ``HELLO ... AUTH``. There are no
other users, ACLs or roles.

A password is kept in a :class:`Secret`, whose ``repr``/``str`` never show it,
so it cannot leak into logs, tracebacks or object dumps by accident. It is
compared with :func:`hmac.compare_digest`.

Passwords can come from a command-line option, a file or an environment
variable. Exactly one source may be used: giving several is an error rather
than a silent priority rule, so a stale variable can never override the
password an operator meant to set.
"""

from __future__ import annotations

import getpass
import hmac
import os
from collections.abc import Callable, Mapping
from pathlib import Path

from minikv.protocol.resp import ENCODING, ERRORS

DEFAULT_USER = "default"
"""The only user name MiniKV knows, as in Redis without ACLs."""

PASSWORD_ENV = "MINIKV_PASSWORD"
"""Environment variable holding the password (server: ``requirepass``; clients: ``AUTH``)."""

PASSWORD_FILE_ENV = "MINIKV_PASSWORD_FILE"
"""Environment variable naming a file that holds the password."""

MAX_PASSWORD_FILE_SIZE = 64 * 1024
"""Password files larger than this are refused (they are not password files)."""


class PasswordSourceError(ValueError):
    """Raised when a password cannot be read or several sources are given."""


class Secret:
    """A password that does not reveal itself in ``repr``, ``str`` or logs.

    Args:
        value: The password; must be a non-empty string.

    Raises:
        TypeError: If ``value`` is not a string.
        ValueError: If ``value`` is empty.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError(f"password must be str, got {type(value).__name__}")
        if not value:
            raise ValueError("password must not be empty")
        self._value = value

    def reveal(self) -> str:
        """Return the password itself; only for sending it to a server."""
        return self._value

    def matches(self, candidate: str) -> bool:
        """Compare ``candidate`` with the password in constant time (for equal lengths)."""
        return hmac.compare_digest(
            self._value.encode(ENCODING, ERRORS), candidate.encode(ENCODING, ERRORS)
        )

    def __repr__(self) -> str:
        return "Secret('********')"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("a Secret cannot be pickled")


def check_credentials(password: Secret | None, username: str, candidate: str) -> bool:
    """Return whether ``username``/``candidate`` may authenticate.

    Without a configured password the ``default`` user accepts any password,
    exactly as Redis' default user with ``nopass`` does; other user names never
    authenticate.
    """
    if username != DEFAULT_USER:
        if password is not None:
            password.matches(candidate)  # same work as a wrong password for "default"
        return False
    return password is None or password.matches(candidate)


def read_password_file(path: Path) -> Secret:
    """Read a password from a file: its only line, without the line break.

    Raises:
        PasswordSourceError: If the file cannot be read, is too large, is not
            UTF-8, is empty or holds more than one line.
    """
    try:
        size = path.stat().st_size
        if size > MAX_PASSWORD_FILE_SIZE:
            raise PasswordSourceError(f"password file {path} is too large ({size} bytes)")
        data = path.read_bytes()
    except OSError as exc:
        raise PasswordSourceError(
            f"cannot read password file {path}: {exc.strerror or exc}"
        ) from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise PasswordSourceError(f"password file {path} is not valid UTF-8") from None
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    if "\n" in text or "\r" in text:
        raise PasswordSourceError(f"password file {path} must contain a single line")
    if not text:
        raise PasswordSourceError(f"password file {path} is empty")
    return Secret(text)


def resolve_password(
    *,
    option: str | None = None,
    option_name: str = "--requirepass",
    file: Path | None = None,
    file_option_name: str = "--requirepass-file",
    prompt: bool = False,
    environ: Mapping[str, str] | None = None,
    ask: Callable[[str], str] | None = None,
) -> Secret | None:
    """Return the password from the one source that was given, or ``None``.

    Sources: a command-line value, a command-line file, an interactive prompt,
    and the environment variables :data:`PASSWORD_ENV` and
    :data:`PASSWORD_FILE_ENV`. An environment variable that is set counts as a
    source even when it is empty, so a broken deployment fails loudly instead
    of starting without a password.

    Raises:
        PasswordSourceError: If more than one source is given or the password
            is empty or unreadable.
    """
    environ = os.environ if environ is None else environ
    given = []
    if option is not None:
        given.append(option_name)
    if file is not None:
        given.append(file_option_name)
    if prompt:
        given.append("--askpass")
    if PASSWORD_ENV in environ:
        given.append(PASSWORD_ENV)
    if PASSWORD_FILE_ENV in environ:
        given.append(PASSWORD_FILE_ENV)
    if len(given) > 1:
        raise PasswordSourceError(
            f"the password was given more than once ({', '.join(given)}); use exactly one source"
        )
    if not given:
        return None
    source = given[0]
    if source == option_name:
        value = option
    elif source == file_option_name:
        assert file is not None
        return read_password_file(file)
    elif source == "--askpass":
        value = (ask or getpass.getpass)("Password: ")
    elif source == PASSWORD_ENV:
        value = environ[PASSWORD_ENV]
    else:
        return read_password_file(Path(environ[PASSWORD_FILE_ENV]))
    if not value:
        raise PasswordSourceError(f"the password from {source} is empty")
    return Secret(value)
