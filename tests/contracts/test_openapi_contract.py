from pathlib import Path

from cosmicforge_ai.gateway.api.openapi import CONTRACT_PATH, generate


def test_committed_openapi_contract_is_up_to_date() -> None:
    committed = Path(CONTRACT_PATH).read_text(encoding="utf-8")

    assert committed == generate(), (
        "contracts/openapi/openapi.json is out of date. Regenerate it with: "
        "uv run python -m cosmicforge_ai.gateway.api.openapi"
    )
