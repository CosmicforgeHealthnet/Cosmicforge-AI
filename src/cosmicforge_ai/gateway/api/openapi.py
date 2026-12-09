"""Generates the OpenAPI contract committed at ``contracts/openapi/openapi.json``.

Built from fixed settings (no secrets, no local ``.env``) so the same code always
produces the same file. CI fails when the committed file is out of date.
"""

import json
from pathlib import Path

from cosmicforge_ai.main import create_app
from cosmicforge_ai.shared.config.settings import Settings

CONTRACT_PATH = Path("contracts/openapi/openapi.json")


def generate() -> str:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="ci",
        google_maps_api_key=None,
    )
    spec = create_app(settings).openapi()
    return json.dumps(spec, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def main() -> None:
    CONTRACT_PATH.write_text(generate(), encoding="utf-8", newline="\n")
    print(f"Wrote {CONTRACT_PATH}")


if __name__ == "__main__":
    main()
