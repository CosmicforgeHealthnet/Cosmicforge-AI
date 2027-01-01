"""Validate the whole configuration before a deploy (Phase 0: "validate the complete
infrastructure configuration").

    python -m cosmicforge_ai.observability.config_check               # as APP_ENV says
    python -m cosmicforge_ai.observability.config_check --env staging # as if staging

Reads the real settings (Infisical included), the model registry, budgets and product
configs, and checks them against the rules for the environment. Prints one line per
finding and exits 1 on any error, so CI and the staging deploy stop before anything is
replaced. Never prints a secret, only whether it is set.
"""

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

from cosmicforge_ai.models.registry import TASKS, RegistryError, load
from cosmicforge_ai.models.registry import policy as model_policy
from cosmicforge_ai.models.router import BY_NAME, REQUIRED_OPEN_WEIGHT_HOSTS, REQUIRED_ROUTES
from cosmicforge_ai.models.router import configured as configured_routes
from cosmicforge_ai.products.registry.config import load_configs
from cosmicforge_ai.shared.config import secrets
from cosmicforge_ai.shared.config.settings import Settings, get_settings

STRICT = ("staging", "production")


@dataclass
class Findings:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ok: list[str] = field(default_factory=list)

    def check(self, passed: bool, what: str, *, strict: bool, fix: str = "") -> None:
        if passed:
            self.ok.append(what)
        elif strict:
            self.errors.append(what + (f" ({fix})" if fix else ""))
        else:
            self.warnings.append(what + (f" ({fix})" if fix else ""))


def check(settings: Settings) -> Findings:
    found = Findings()
    env = settings.app_env
    strict = env in STRICT
    production = env == "production"

    # ── reviewed configuration files (every environment) ──
    try:
        registry = load()
        found.ok.append(f"model registry: {len(registry.models)} models, licences recorded")
    except (RegistryError, OSError) as exc:
        found.errors.append(f"model registry unreadable: {exc}")
        return found
    try:
        budgets = model_policy.load_budgets()
        found.ok.append("budgets file valid")
    except (ValueError, OSError) as exc:
        found.errors.append(f"budgets unreadable: {exc}")
        return found
    try:
        products = load_configs(Path(settings.products_config_dir))
        live = [p for p, c in products.items() if strict is False or not c.development_only]
        found.ok.append(f"product configs valid: {', '.join(sorted(live)) or 'none'}")
    except (ValueError, OSError) as exc:
        found.errors.append(f"product configs unreadable: {exc}")

    # ── model routes (AGENTS.md rules 5 and 7) ──
    routes = configured_routes(settings)
    names = {r.name for r in routes}
    for order_name, order in (
        ("CHAT_ROUTE_ORDER", settings.chat_route_order),
        ("BRAIN_ROUTE_ORDER", settings.brain_route_order),
    ):
        listed = [n.strip() for n in order.split(",") if n.strip()]
        unknown = [n for n in listed if n not in BY_NAME]
        found.check(not unknown, f"{order_name} names known routes", strict=True, fix=f"{unknown}")
        used = [n for n in listed if n in names]
        companies = {BY_NAME[n].company for n in used}
        found.check(
            len(companies) >= REQUIRED_ROUTES,
            f"{order_name}: {len(companies)} independent providers configured "
            f"(primary + 2 fallbacks needs {REQUIRED_ROUTES})",
            strict=strict,
            fix="set keys and models for more providers",
        )
    hosts = {r.company for r in routes if r.kind == "open_weight_hosted"}
    found.check(
        len(hosts) >= REQUIRED_OPEN_WEIGHT_HOSTS,
        f"hosted open-weight providers: {len(hosts)} ({', '.join(sorted(hosts)) or 'none'})",
        strict=strict,
        fix=f"need {REQUIRED_OPEN_WEIGHT_HOSTS}: e.g. GROQ_*, TOGETHER_*, FIREWORKS_*",
    )
    certified: dict[str, list[str]] = {task: [] for task in TASKS}
    for spec in routes:
        model = (
            settings.cpu_model_name
            if spec.name == "cpu"
            else getattr(settings, f"{spec.name}_model", None)
        )
        entry = registry.get(model)
        found.check(
            entry is not None,
            f"route {spec.name}: model {model} is in the registry",
            strict=strict,
            fix="add it to configs/models/registry.yaml with its licence and prices",
        )
        if entry is not None:
            for task in entry.certified:
                certified[task].append(spec.name)
        if spec.kind != "self_hosted":
            found.check(
                spec.name in budgets.providers,
                f"route {spec.name}: has a daily budget",
                strict=strict,
                fix="add it under providers: in configs/models/budgets.yaml",
            )
    for task, with_cert in certified.items():
        found.check(
            bool(with_cert),
            f"task {task}: certified route(s): {', '.join(with_cert) or 'none'}",
            # Production refuses to deploy without one; staging deploys and its router
            # refuses the uncertified models at run time (ADR 0004).
            strict=production,
            fix="staging/production refuse uncertified models; run the benchmark and record "
            "certification in the registry",
        )

    # ── security and durability ──
    found.check(
        settings.assistant_token_signing_key is not None,
        "ASSISTANT_TOKEN_SIGNING_KEY is set",
        strict=strict,
    )
    found.check(
        settings.orchestrator == "dbos", "ORCHESTRATOR=dbos (crash-safe writes)", strict=strict
    )
    found.check(
        not (strict and settings.legacy_header_auth_enabled),
        "legacy product-header sign-in is off",
        strict=strict,
    )
    found.check(
        bool(settings.admin_allowed_networks.strip()),
        "ADMIN_ALLOWED_NETWORKS restricts /v1/admin",
        strict=production,
    )
    found.check(
        secrets.configured(_environ()),
        "secrets come from Infisical (INFISICAL_* set)",
        strict=production,
        fix="set the machine identity; see docs/security/secrets-and-observability.md",
    )
    found.check(
        bool(
            settings.langfuse_host and settings.langfuse_public_key and settings.langfuse_secret_key
        ),
        "Langfuse tracing configured",
        strict=False,
    )
    found.check(settings.alert_webhook_url is not None, "ALERT_WEBHOOK_URL set", strict=False)
    found.check(
        settings.provider_health_interval_seconds > 0,
        "background provider health checks on",
        strict=strict,
    )
    return found


def _environ() -> dict[str, str]:
    import os

    return dict(os.environ)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.observability.config_check")
    parser.add_argument("--env", choices=["development", "ci", "staging", "production"])
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.env:
        settings = settings.model_copy(update={"app_env": args.env})
    found = check(settings)
    print(f"Configuration check for APP_ENV={settings.app_env}")
    for line in found.ok:
        print(f"  ok     {line}")
    for line in found.warnings:
        print(f"  WARN   {line}")
    for line in found.errors:
        print(f"  ERROR  {line}")
    print(f"{len(found.errors)} error(s), {len(found.warnings)} warning(s)")
    return 1 if found.errors else 0


if __name__ == "__main__":
    sys.exit(main())
