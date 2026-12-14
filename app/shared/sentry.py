import sentry_sdk

from app.shared.config import Settings


def init_sentry(settings: Settings) -> bool:
    """Start Sentry error tracking when SENTRY_DSN is set; a no-op (False) otherwise."""
    if settings.sentry_dsn is None:
        return False
    sentry_sdk.init(
        dsn=settings.sentry_dsn.get_secret_value(),
        environment=settings.env,
    )
    return True
