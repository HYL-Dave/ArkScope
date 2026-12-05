import pytest

from src.lifecycle_public_sources import SourceReadError, SourceReadObservation, validate_source_read_report
from dataclasses import asdict


@pytest.mark.parametrize("mutate", [
    lambda report: report.update(requests=True),
    lambda report: report.update(requests=9),
    lambda report: report.update(observations={}),
    lambda report: report["observations"][0].update(status="200"),
    lambda report: report["observations"][0].update(headers={"Authorization": "secret"}),
    lambda report: report["observations"][0].update(received_body_bytes=-1),
    lambda report: report["observations"].append(dict(report["observations"][0])),
])
def test_read_report_rejects_malformed_or_extraneous_details(mutate):
    report = {"requests": 1, "observations": [asdict(SourceReadObservation(1, 403, None, None, None, 0, 0, "source_unavailable"))]}
    mutate(report)
    with pytest.raises(SourceReadError, match="^source_read_report_invalid$"):
        validate_source_read_report(report, max_requests=4)
