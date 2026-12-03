"""Independent reliability checks recorded as pytest evidence."""

import json

import pytest


@pytest.fixture
def verify(record_property):
    def check(metric, violations):
        failures = list(violations)
        count = sum(failures)
        record_property(metric, json.dumps({"checks": len(failures), "violations": count}))
        assert count == 0, f"{metric}: {count}/{len(failures)} checks failed"

    return check
