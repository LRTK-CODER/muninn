from muninn.core.results import AuditOutput


def result(**extra: object) -> AuditOutput:
    return AuditOutput.model_validate(
        {
            "run_status": "incomplete",
            "incomplete_reason": "model_call_failed",
            "records": {},
            "subagents": 0,
            "ledger": None,
            "findings": None,
            "files": [],
            **extra,
        }
    )


def test_an_audit_result_that_ended_on_its_own_has_no_stopped_by_in_its_json() -> None:
    assert result().stopped_by is None
    assert "stopped_by" not in result().to_json()


def test_an_audit_result_keeps_what_stopped_the_audit_in_its_json() -> None:
    saved = result(stopped_by="API call failed: 400").to_json()

    assert saved["stopped_by"] == "API call failed: 400"
    assert AuditOutput.from_json(saved).stopped_by == "API call failed: 400"
