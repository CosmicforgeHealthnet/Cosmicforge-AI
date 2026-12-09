import pytest

from cosmicforge_ai import policy
from cosmicforge_ai.policy import DataClass, Use


@pytest.mark.parametrize("data_class", [DataClass.HEALTH, DataClass.E2EE, DataClass.SECRET])
def test_protected_data_never_goes_to_a_model(data_class: DataClass) -> None:
    assert not policy.allowed(data_class, Use.MODEL_CONTEXT)


@pytest.mark.parametrize(
    "data_class", [DataClass.PUBLIC, DataClass.PERSONAL_OPERATIONAL, DataClass.FINANCIAL]
)
def test_karryam_operational_data_may_be_used_as_model_context(data_class: DataClass) -> None:
    assert policy.allowed(data_class, Use.MODEL_CONTEXT)
