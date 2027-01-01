"""List the model routes configured in this environment.

    python -m cosmicforge_ai.models.router                       # a table
    python -m cosmicforge_ai.models.router --configured --hosted # "groq,anthropic,..."
    python -m cosmicforge_ai.models.router --probe               # free health check of each

Keys are never printed.
"""

import argparse
import asyncio

import httpx

from cosmicforge_ai.models.failover.health import RouteHealth, probe_once
from cosmicforge_ai.models.router import BY_NAME, CATALOG, build_routes, configured
from cosmicforge_ai.shared.config.settings import get_settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.models.router")
    parser.add_argument("--configured", action="store_true", help="names only, comma-separated")
    parser.add_argument("--hosted", action="store_true", help="leave out our own cpu route")
    parser.add_argument("--probe", action="store_true", help="check each configured route")
    args = parser.parse_args(argv)
    settings = get_settings()
    specs = [s for s in configured(settings) if not (args.hosted and s.kind == "self_hosted")]
    if args.configured:
        print(",".join(s.name for s in specs))
        return 0
    if args.probe:
        return asyncio.run(_probe(specs))
    names = {s.name for s in specs}
    print(f"{'route':<12}{'company':<13}{'kind':<20}configured")
    for spec in CATALOG:
        print(f"{spec.name:<12}{spec.company:<13}{spec.kind:<20}{spec.name in names}")
    return 0


async def _probe(specs: list) -> int:  # type: ignore[type-arg]
    settings = get_settings()
    health = RouteHealth(failure_threshold=1)
    async with httpx.AsyncClient() as http:
        routes = [r for r in build_routes(settings, http) if r.name in {s.name for s in specs}]
        await probe_once(routes, health)
    failed = 0
    for status in health.statuses([r.name for r in routes]):
        ok = status.state.value == "closed"
        failed += not ok
        kind = BY_NAME[status.route].kind
        print(
            f"{status.route:<12}{kind:<20}{'ok' if ok else 'FAILED ' + (status.last_error or '')}"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
