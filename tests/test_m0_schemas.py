"""M0 tests: verify all 78 OpenAPI v2.3.0 schemas in forktraders.schemas."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import forktraders.schemas as st_schemas
from forktraders.schemas import Extraction, ExtractionYield, TradeSymbol

OPENAPI_PATH = Path("/tmp/spacetraders_openapi.json")


@pytest.mark.skipif(not OPENAPI_PATH.exists(), reason="Local OpenAPI spec not present")
def test_all_78_openapi_schemas_exported_and_aligned() -> None:
    spec = json.loads(OPENAPI_PATH.read_text(encoding="utf-8"))
    openapi_schemas: dict[str, dict] = spec["components"]["schemas"]
    assert len(openapi_schemas) == 78

    for name, schema_def in openapi_schemas.items():
        assert hasattr(st_schemas, name), f"Missing schema {name} in forktraders.schemas"
        cls = getattr(st_schemas, name)

        if "enum" in schema_def:
            actual_vals = [m.value for m in cls]
            assert actual_vals == schema_def["enum"], f"Enum mismatch for {name}"
        elif "properties" in schema_def:
            model_fields = cls.model_fields
            for prop in schema_def["properties"]:
                # Extraction.yield and Siphon.yield use alias="yield" on yield_
                has_field = prop in model_fields or any(
                    f.alias == prop for f in model_fields.values()
                )
                assert has_field, f"Missing property {name}.{prop}"


def test_extraction_yield_alias_roundtrip() -> None:
    ext = Extraction(
        shipSymbol="BADGER-1",
        yield_=ExtractionYield(symbol=TradeSymbol.IRON_ORE, units=5),
    )
    dumped = ext.model_dump(by_alias=True)
    assert dumped["yield"] == {"symbol": TradeSymbol.IRON_ORE, "units": 5}
    restored = Extraction.model_validate(dumped)
    assert restored == ext
    assert isinstance(datetime.now(UTC), datetime)
