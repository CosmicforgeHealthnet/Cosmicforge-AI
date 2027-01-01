"""Secrets from Infisical at runtime (AGENTS.md code rule 8: no secrets in code, images or
logs).

When a machine identity is configured, the process signs in to Infisical (Universal Auth)
before its settings are read, fetches the project's secrets for its environment, and puts
them in its environment. The API, the worker and every command line get secrets the same
way; nothing is written to disk.

    INFISICAL_CLIENT_ID, INFISICAL_CLIENT_SECRET   the machine identity (Universal Auth)
    INFISICAL_PROJECT_ID                           the project (workspace) id
    INFISICAL_ENVIRONMENT                          e.g. staging, prod
    INFISICAL_SECRET_PATH                          default "/"
    INFISICAL_SITE_URL                             default https://app.infisical.com

A variable already set in the process environment wins over Infisical. Compose uses that
for the few values that depend on the stack itself (``DATABASE_URL`` pointing at the
``postgres`` service); everything secret comes from Infisical.

Fails closed: in staging and production a configured but unreachable Infisical stops the
process at start-up instead of running without its secrets. Only secret *names* and
counts are ever logged.
"""

import logging
import os
from collections.abc import MutableMapping

import httpx

logger = logging.getLogger(__name__)

DEFAULT_SITE = "https://app.infisical.com"
TIMEOUT_SECONDS = 10.0
STRICT_ENVS = ("staging", "production")


class SecretsUnavailable(RuntimeError):
    pass


def configured(env: MutableMapping[str, str]) -> bool:
    return all(
        env.get(k)
        for k in (
            "INFISICAL_CLIENT_ID",
            "INFISICAL_CLIENT_SECRET",
            "INFISICAL_PROJECT_ID",
            "INFISICAL_ENVIRONMENT",
        )
    )


def fetch(env: MutableMapping[str, str], http: httpx.Client) -> dict[str, str]:
    """Every secret for the configured project, environment and path (imports included)."""
    site = (env.get("INFISICAL_SITE_URL") or DEFAULT_SITE).rstrip("/")
    login = http.post(
        f"{site}/api/v1/auth/universal-auth/login",
        json={
            "clientId": env["INFISICAL_CLIENT_ID"],
            "clientSecret": env["INFISICAL_CLIENT_SECRET"],
        },
        timeout=TIMEOUT_SECONDS,
    )
    if login.status_code != 200:
        raise SecretsUnavailable(f"Infisical sign-in refused: HTTP {login.status_code}")
    token = login.json()["accessToken"]
    response = http.get(
        f"{site}/api/v3/secrets/raw",
        params={
            "workspaceId": env["INFISICAL_PROJECT_ID"],
            "environment": env["INFISICAL_ENVIRONMENT"],
            "secretPath": env.get("INFISICAL_SECRET_PATH") or "/",
            "expandSecretReferences": "true",
            "include_imports": "true",
        },
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT_SECONDS,
    )
    if response.status_code != 200:
        raise SecretsUnavailable(f"Infisical secrets refused: HTTP {response.status_code}")
    data = response.json()
    secrets: dict[str, str] = {}
    # Imported secrets first, so the project's own values win over imported ones.
    for imported in data.get("imports") or []:
        for item in imported.get("secrets") or []:
            secrets[str(item["secretKey"])] = str(item["secretValue"])
    for item in data.get("secrets") or []:
        secrets[str(item["secretKey"])] = str(item["secretValue"])
    return secrets


def load_into_environ(
    env: MutableMapping[str, str] | None = None, http: httpx.Client | None = None
) -> int:
    """Fetch the secrets into ``env`` (default ``os.environ``); returns how many were
    added. Does nothing when Infisical isn't configured."""
    env = os.environ if env is None else env
    if not configured(env):
        if env.get("APP_ENV") in STRICT_ENVS:
            logger.warning("Infisical is not configured; using the process environment only")
        return 0
    client = http or httpx.Client()
    try:
        secrets = fetch(env, client)
    except (httpx.HTTPError, SecretsUnavailable, KeyError, ValueError) as exc:
        if env.get("APP_ENV") in STRICT_ENVS:
            raise SecretsUnavailable(
                f"Could not load secrets from Infisical ({type(exc).__name__}); not starting."
            ) from exc
        logger.warning("Infisical unavailable (%s); using the process environment", exc)
        return 0
    finally:
        if http is None:
            client.close()
    added = 0
    for key, value in secrets.items():
        if key not in env:
            env[key] = value
            added += 1
    logger.info(
        "secrets loaded from Infisical: %d added, %d already set", added, len(secrets) - added
    )
    return added
