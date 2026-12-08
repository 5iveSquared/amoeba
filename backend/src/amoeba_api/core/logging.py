"""Application logging with mandatory redaction of configured secrets.

SQLAlchemy and asyncpg embed the full connection string — password included —
in their exception text, so anything that reaches a log record has to be run
through :class:`SecretRedactingFilter` first. The filter covers
``settings.database_url`` and every other ``SecretStr`` field on ``Settings``.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import SecretStr

if TYPE_CHECKING:  # pragma: no cover - typing only
    from amoeba_api.core.config import Settings


REDACTION = "***"
#: Values shorter than this are too generic to redact without mangling logs.
MIN_REDACTED_LENGTH = 4


def _url_password(value: str) -> str | None:
    """Return the password component of a connection string, if any."""
    try:
        return urlsplit(value).password
    except ValueError:
        return None


def secret_values(settings: Settings) -> tuple[str, ...]:
    """Every value on ``settings`` that must never reach a log record.

    Covers each ``SecretStr`` field plus the password component of any secret
    that happens to be a URL (``database_url`` in practice).
    """
    values: set[str] = set()
    for name in type(settings).model_fields:
        value = getattr(settings, name, None)
        if not isinstance(value, SecretStr):
            continue
        revealed = value.get_secret_value()
        if not revealed:
            continue
        values.add(revealed)
        password = _url_password(revealed)
        if password:
            values.add(password)
    return tuple(sorted(values, key=len, reverse=True))


class SecretRedactingFilter(logging.Filter):
    """Replace known secret material anywhere in a record with ``***``."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__()
        self.secrets = tuple(
            sorted(
                {
                    secret
                    for secret in secrets
                    if len(secret) >= MIN_REDACTED_LENGTH
                },
                key=len,
                reverse=True,
            )
        )

    def redact(self, value: str) -> str:
        for secret in self.secrets:
            value = value.replace(secret, REDACTION)
        return value

    def _redact_argument(self, value: Any) -> Any:
        return self.redact(value) if isinstance(value, str) else value

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.secrets:
            return True
        if isinstance(record.msg, str):
            record.msg = self.redact(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    key: self._redact_argument(value)
                    for key, value in record.args.items()
                }
            else:
                record.args = tuple(
                    self._redact_argument(value) for value in record.args
                )
        if record.exc_info and not record.exc_text:
            # Pre-format the traceback so the handler's formatter emits the
            # redacted text instead of re-deriving it from ``exc_info``.
            record.exc_text = self.redact(
                "".join(traceback.format_exception(*record.exc_info))
            )
        elif record.exc_text:
            record.exc_text = self.redact(record.exc_text)
        return True


def install_secret_redaction(
    logger: logging.Logger,
    settings: Settings | None,
) -> SecretRedactingFilter | None:
    """Attach (or replace) the redaction filter on ``logger``."""
    for existing in [
        item for item in logger.filters if isinstance(item, SecretRedactingFilter)
    ]:
        logger.removeFilter(existing)
    if settings is None:
        return None
    redactor = SecretRedactingFilter(secret_values(settings))
    logger.addFilter(redactor)
    return redactor


def configure_logging(
    level: str,
    settings: Settings | None = None,
) -> logging.Logger:
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s "
        "request_id=%(request_id)s %(message)s",
        defaults={"request_id": "-"},
    )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
    )
    for handler in logging.getLogger().handlers:
        handler.setFormatter(formatter)

    logger = logging.getLogger("amoeba_api")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    install_secret_redaction(logger, settings)
    return logger
