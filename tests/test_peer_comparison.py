"""Direct financial calculator inputs and their provenance."""


def test_direct_calculator_keeps_reviewed_tech_inputs():
    from tests.test_sec_metric_input_basis import entry, extractor, results
    _, _, calc = results(extractor({
        "Assets": [entry(200), entry(180,end="2024-12-31",fy=2024)],
        "Revenues": [entry(120,start="2025-01-01"), entry(100,start="2024-01-01",end="2024-12-31",fy=2024)],
        "ResearchAndDevelopmentExpense": [entry(12,start="2025-01-01")],
        "NetCashProvidedByUsedInOperatingActivities": [entry(30,start="2025-01-01")],
        "PaymentsToAcquirePropertyPlantAndEquipment": [entry(0,start="2025-01-01")],
    }))
    metrics, tech = calc.get_static_metrics_dict(), calc.get_tech_metrics()
    assert tech["rd_to_revenue"] == 0.1 and tech["rule_of_40"] == 45
    assert metrics["metric_basis"]["rd_to_revenue"]
    assert metrics["metric_basis"]["rule_of_40"]
