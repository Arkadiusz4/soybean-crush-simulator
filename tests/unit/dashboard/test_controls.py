from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import data


def test_outdated_session_result_requests_new_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discard a legacy session result without executing or inventing its settings."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    app.session_state["dashboard_result"] = SimpleNamespace(
        config=SimpleNamespace(
            source="Synthetic", mode="Baseline", reduction_percent=30
        )
    )
    # Act
    app.run()
    # Assert
    assert not app.exception
    assert app.session_state["dashboard_result"] is None
    assert any("older configuration" in item.value for item in app.warning)
    execute.assert_not_called()


def test_synthetic_modes_and_reduction() -> None:
    """Run the real synthetic backend with baseline and selected drought levels."""
    # Arrange & Act
    baseline = data.run_dashboard_simulation(data.RunConfig("Synthetic", "Baseline"))
    zero = data.run_dashboard_simulation(
        data.RunConfig("Synthetic", "Baseline vs Drought", 0)
    )
    severe = data.run_dashboard_simulation(
        data.RunConfig("Synthetic", "Baseline vs Drought", 60)
    )
    # Assert
    assert baseline.comparison is None
    assert zero.comparison is not None and severe.comparison is not None
    assert zero.baseline == zero.comparison.drought == baseline.baseline
    assert severe.comparison.drought_config.percentage_change == -60
    assert severe.baseline is severe.comparison.baseline
    assert severe.comparison.drought != severe.baseline


def test_controls_are_explicit_and_preserve_last_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the run button executes; changes and failed runs keep old results."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    # Act
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Assert
    execute.assert_not_called()
    # Act
    app.button[0].click().run(timeout=30)
    # Assert
    assert not app.exception
    assert execute.call_count == 1
    # Act
    app.sidebar.selectbox[1].select("Production Shock").run()
    app.sidebar.selectbox[3].select("Compare with Baseline").run()
    app.slider[0].set_value(-60).run()
    # Assert
    assert execute.call_count == 1
    assert any("not been run" in item.value for item in app.caption)
    # Act
    execute.side_effect = ValueError("failed")
    app.button[0].click().run()
    # Assert
    assert any("failed" in item.value for item in app.error)
    assert any("Last completed run" in item.value for item in app.caption)


def test_advanced_settings_change_simulation() -> None:
    """Pass custom pricing and an inclusive partial drought to real execution."""
    # Arrange
    from datetime import date

    standard = data.run_dashboard_simulation(
        data.RunConfig("Synthetic", "Baseline vs Drought")
    )
    custom_config = data.RunConfig(
        "Synthetic",
        "Baseline vs Drought",
        60,
        0.0,
        0.05,
        date(2025, 3, 1),
        date(2025, 3, 1),
    )
    # Act
    custom = data.run_dashboard_simulation(custom_config)
    # Assert
    assert custom.comparison is not None and standard.comparison is not None
    assert custom.comparison.drought_config.start_month == date(2025, 3, 1)
    assert custom.comparison.drought_config.end_month == date(2025, 3, 1)
    assert custom.baseline != standard.baseline
    assert custom == data.run_dashboard_simulation(custom_config)
    for month in custom.comparison.drought.monthly_results:
        base = next(
            item
            for item in custom.baseline.monthly_results
            if item.month == month.month
        )
        assert (month.market_flows != base.market_flows) == (
            month.month == date(2025, 3, 1)
        )


def test_invalid_drought_and_baseline_normalization() -> None:
    """Reject reversed bounds while ignoring drought controls for a baseline."""
    # Arrange
    from datetime import date

    config = data.RunConfig(
        "Synthetic",
        "Baseline vs Drought",
        30,
        0.2,
        0.2,
        date(2025, 5, 1),
        date(2025, 3, 1),
    )
    # Act & Assert
    with pytest.raises(ValueError):
        data.run_dashboard_simulation(config)
    # Act & Assert
    assert data.RunConfig(
        "Synthetic", "Baseline", 99, 0.2, 0.2, date(2025, 3, 1)
    ) == data.RunConfig("Synthetic", "Baseline")


def test_advanced_widgets_do_not_run_and_revert_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mark changes as pending until the selected effective settings match again."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    app.button[0].click().run(timeout=30)
    # Act
    app.number_input[0].set_value(0.4).run()
    app.number_input[1].set_value(10.0).run()
    # Assert
    assert execute.call_count == 1
    assert any("not been run" in item.value for item in app.caption)
    # Act
    app.number_input[0].set_value(0.2).run()
    app.number_input[1].set_value(20.0).run()
    # Assert
    assert not any("not been run" in item.value for item in app.caption)
    # Act
    app.sidebar.radio[0].set_value("Market Analytics").run()
    # Assert
    assert execute.call_count == 1


@pytest.mark.parametrize("year", [2024, 2025])
def test_historical_year_mapping(monkeypatch: pytest.MonkeyPatch, year: int) -> None:
    """Use the preceding USDA marketing year and the selected January price."""
    # Arrange
    from datetime import date

    load = Mock(return_value=object())
    monkeypatch.setattr(data, "load_historical_market", load)
    # Act
    data._load_year(year)
    # Assert
    assert load.call_args.kwargs["marketing_year"] == str(year - 1)
    assert load.call_args.kwargs["price_month"] == date(year, 1, 1)
    assert load.call_args.kwargs["start_month"] == date(year, 1, 1)


def test_year_discovery_excludes_incomplete_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Offer only years whose selected inputs and crusher calibration are complete."""
    # Arrange
    usda, bank = tmp_path / "usda.csv", tmp_path / "prices.xlsx"
    usda.touch()
    bank.touch()
    monkeypatch.setattr(data, "_historical_paths", lambda: (usda, bank))
    from datetime import date

    monkeypatch.setattr(
        data,
        "load_usda_psd_csv",
        Mock(
            return_value=[
                SimpleNamespace(marketing_year="2022"),
                SimpleNamespace(marketing_year="2023"),
                SimpleNamespace(marketing_year="2024"),
            ]
        ),
    )
    monkeypatch.setattr(
        data,
        "load_world_bank_prices",
        Mock(
            return_value=[
                SimpleNamespace(month=date(2023, 1, 1)),
                SimpleNamespace(month=date(2024, 1, 1)),
                SimpleNamespace(month=date(2025, 1, 1)),
            ]
        ),
    )

    def load(*args, **kwargs):
        if kwargs["marketing_year"] == "2023":
            raise ValueError("incomplete prices")
        return object()

    monkeypatch.setattr(data, "prepare_historical_market", load)
    monkeypatch.setattr(data, "calibrate_historical_crushers", Mock())
    data._validated_years.cache_clear()
    # Act & Assert
    assert data.supported_historical_years() == (2023, 2025)
    # Arrange
    usda.unlink()
    # Act & Assert
    assert data.supported_historical_years() == ()
    data._validated_years.cache_clear()


def test_synthetic_single_drought_and_year_validation() -> None:
    """Execute one shocked result and reject invented years."""
    # Arrange
    from datetime import date

    config = data.RunConfig(
        "Synthetic",
        "Argentina Drought",
        60,
        drought_start=date(2025, 3, 1),
        drought_end=date(2025, 3, 1),
    )
    # Act
    single = data.run_dashboard_simulation(config)
    paired = data.run_dashboard_simulation(
        data.RunConfig(
            "Synthetic",
            "Baseline vs Drought",
            60,
            drought_start=date(2025, 3, 1),
            drought_end=date(2025, 3, 1),
        )
    )
    # Assert
    assert paired.comparison is not None
    assert single.comparison is None and single.baseline == paired.comparison.drought
    # Act & Assert
    with pytest.raises(ValueError, match="only for 2025"):
        data.run_dashboard_simulation(
            data.RunConfig("Synthetic", "Baseline", year=2024)
        )
    with pytest.raises(ValueError, match="unsupported"):
        data.run_dashboard_simulation(
            data.RunConfig("Historical USDA/World Bank", "Baseline", year=1900)
        )


def test_stale_historical_runner_reports_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explain stale Streamlit imports before preparing a drought run."""

    # Arrange
    def old_runner(prepared, *, crusher_configs, trader_configs, price_dynamics_config):
        return None

    monkeypatch.setattr(data, "run_historical_market", old_runner)
    # Act & Assert
    with pytest.raises(RuntimeError, match="restart the Streamlit server"):
        data.run_dashboard_simulation(
            data.RunConfig("Historical USDA/World Bank", "Argentina Drought")
        )


def test_historical_year_controls_keep_last_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing years and a failed run retain the prior configuration and result."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    monkeypatch.setattr(data, "supported_historical_years", lambda: (2024, 2025))
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    app.button[0].click().run(timeout=30)
    # Act
    app.sidebar.selectbox[0].select("Historical USDA/World Bank").run()
    # Assert
    assert app.sidebar.selectbox[1].value == 2025
    # Act
    app.sidebar.selectbox[1].select(2024).run()
    app.sidebar.selectbox[2].select("Production Shock").run()
    # Assert
    assert app.sidebar.selectbox[5].value.year == 2024
    assert app.sidebar.selectbox[6].value.year == 2024
    assert execute.call_count == 1
    assert any("not been run" in item.value for item in app.caption)
    # Act
    execute.side_effect = ValueError("unavailable year")
    app.button[0].click().run()
    # Assert
    assert any("unavailable year" in item.value for item in app.error)
    assert app.session_state["dashboard_result"].config.year == 2025


def test_regional_shock_controls_run_only_on_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep Brazil shocks single-run and retain the selected change in metadata."""
    # Arrange
    from soybean_sim.models import Region

    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Production Shock").run()
    app.sidebar.selectbox[2].select(Region.BRAZIL).run()
    app.slider[0].set_value(20).run()
    # Assert
    execute.assert_not_called()
    assert app.sidebar.selectbox[3].options == [
        "Single Simulation",
        "Compare with Baseline",
    ]
    # Act
    app.button[0].click().run(timeout=30)
    # Assert
    assert not app.exception
    assert app.session_state["dashboard_result"].config.shock_region == Region.BRAZIL
    assert app.session_state["dashboard_result"].config.shock_percent == 20
    execute.assert_called_once()


@pytest.mark.parametrize(
    ("region", "change"),
    [
        (data.Region.ARGENTINA, -30),
        (data.Region.BRAZIL, -20),
        (data.Region.UNITED_STATES, 45),
        (data.Region.EUROPEAN_UNION, 20),
        (data.Region.BRAZIL, 0),
    ],
)
def test_regional_comparison_uses_real_engine(region: data.Region, change: int) -> None:
    """Run both physical scenarios with shared initial state and selected flows."""
    # Arrange
    from datetime import date

    config = data.RunConfig(
        "Synthetic",
        "Baseline vs Drought",
        shock_region=region,
        shock_percent=change,
        drought_start=date(2025, 3, 1),
        drought_end=date(2025, 3, 1),
    )
    # Act
    result = data.run_dashboard_simulation(config)
    # Assert
    assert result.comparison is not None
    assert (
        type(result.comparison).model_validate(result.comparison.model_dump())
        == result.comparison
    )
    assert result.comparison.drought.initial_state == result.baseline.initial_state
    assert result.comparison.drought_config.region == region
    for base, modified in zip(
        result.baseline.monthly_results,
        result.comparison.drought.monthly_results,
        strict=True,
    ):
        for left, right in zip(base.market_flows, modified.market_flows, strict=True):
            targeted = (
                left.region == region
                and left.month == date(2025, 3, 1)
                and left.commodity == data.Commodity.SOYBEANS
                and left.flow_type.value == "supply"
            )
            assert right.quantity_tonnes == pytest.approx(
                left.quantity_tonnes * (1 + change / 100)
                if targeted
                else left.quantity_tonnes
            )
    assert result == data.run_dashboard_simulation(config)


def test_comparison_rejects_unrelated_flow_change() -> None:
    """Reject modified non-target input flows even when the shock itself is valid."""
    # Arrange
    from pydantic import ValidationError

    result = data.run_dashboard_simulation(
        data.RunConfig(
            "Synthetic",
            "Baseline vs Drought",
            shock_region=data.Region.BRAZIL,
            shock_percent=20,
        )
    )
    comparison = result.comparison
    assert comparison is not None
    first = comparison.drought.monthly_results[0]
    index = next(
        i
        for i, flow in enumerate(first.market_flows)
        if flow.region != data.Region.BRAZIL
    )
    flows = list(first.market_flows)
    flows[index] = flows[index].model_copy(
        update={"quantity_tonnes": flows[index].quantity_tonnes + 1}
    )
    changed = first.model_copy(update={"market_flows": tuple(flows)})
    history = comparison.drought.model_copy(
        update={"monthly_results": (changed, *comparison.drought.monthly_results[1:])}
    )
    # Act & Assert
    with pytest.raises(ValidationError, match="production shock"):
        type(comparison)(
            baseline=comparison.baseline,
            drought=history,
            drought_config=comparison.drought_config,
        )


def test_regional_comparison_dashboard_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Show the selected regional shock and reuse it across dashboard navigation."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Production Shock").run()
    app.sidebar.selectbox[2].select(data.Region.BRAZIL).run()
    app.slider[0].set_value(-20).run()
    app.sidebar.selectbox[3].select("Compare with Baseline").run()
    # Assert
    execute.assert_not_called()
    # Act
    app.button[0].click().run(timeout=30)
    app.sidebar.radio[0].set_value("Scenario Comparison").run()
    # Assert
    assert not app.exception
    assert any("Brazil soybean production" in item.value for item in app.caption)
    assert any("Modified Scenario" in item.value for item in app.caption)
    assert app.metric[0].value == "\N{MINUS SIGN}20.00%"
    execute.assert_called_once()


def test_shock_results_reach_views_and_slider_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Route single and paired results to the appropriate views."""
    # Arrange
    from dashboard.components import market_analytics, overview, scenario_comparison
    from soybean_sim.models import Region

    execute = Mock(wraps=data.run_dashboard_simulation)
    show_overview, show_market, show_comparison = Mock(), Mock(), Mock()
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    monkeypatch.setattr(overview, "render", show_overview)
    monkeypatch.setattr(market_analytics, "render", show_market)
    monkeypatch.setattr(scenario_comparison, "render", show_comparison)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Production Shock").run()
    app.sidebar.selectbox[2].select(Region.BRAZIL).run()
    # Assert
    assert (app.slider[0].min, app.slider[0].max, app.slider[0].step) == (-100, 100, 5)
    # Act
    app.slider[0].set_value(-50).run()
    # Assert
    execute.assert_not_called()
    # Act
    app.button[0].click().run(timeout=30)
    # Assert
    single = app.session_state["dashboard_result"]
    assert (
        single.config.shock_percent == -50
        and single.config.shock_region == Region.BRAZIL
    )
    assert show_overview.call_args.args[0] is single.baseline
    # Act
    app.sidebar.radio[0].set_value("Market Analytics").run()
    # Assert
    assert show_market.call_args.args[0] is single.baseline
    # Act
    app.sidebar.selectbox[3].select("Compare with Baseline").run()
    # Assert
    assert execute.call_count == 1
    # Act
    app.button[0].click().run(timeout=30)
    # Assert
    paired = app.session_state["dashboard_result"]
    assert paired is not single and paired.comparison is not None
    assert paired.baseline is paired.comparison.baseline
    assert show_market.call_args.args[0] is paired.baseline
    # Act
    app.sidebar.radio[0].set_value("Scenario Comparison").run()
    # Assert
    assert show_comparison.call_args.args[0] is paired.comparison
    assert execute.call_count == 2
    # Act
    execute.side_effect = ValueError("expected failure")
    app.button[0].click().run()
    # Assert
    assert app.session_state["dashboard_result"] is paired
    assert any("expected failure" in error.value for error in app.error)


def test_stress_test_selection_is_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retain an extreme saved run and its independent control when switching modes."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Production Shock").run()
    app.checkbox[0].check().run()
    app.number_input[0].set_value(150.0).run()
    app.button[0].click().run(timeout=30)
    # Assert
    assert app.session_state["dashboard_result"].config.shock_percent == 150
    # Act
    app.checkbox[0].uncheck().run()
    # Assert
    assert app.session_state["dashboard_result"].config.shock_percent == 150
    assert any("stress-test value" in caption.value for caption in app.caption)
    # Act
    app.checkbox[0].check().run()
    # Assert
    assert app.number_input[0].value == 150
    execute.assert_called_once()


def test_consumption_comparison_uses_real_engine() -> None:
    """Apply EU meal demand through the physical engine and dynamic pressure."""
    # Arrange
    from soybean_sim.models import Commodity, Region
    from soybean_sim.scenarios import ConsumptionShockConfig

    config = data.RunConfig(
        "Synthetic",
        "Baseline vs Drought",
        shock_kind="Consumption Shock",
        shock_region=Region.EUROPEAN_UNION,
        shock_commodity=Commodity.SOYBEAN_MEAL,
        shock_percent=30,
    )
    # Act
    result = data.run_dashboard_simulation(config)
    # Assert
    comparison = result.comparison
    assert comparison is not None and isinstance(
        comparison.drought_config, ConsumptionShockConfig
    )
    assert comparison.baseline.initial_state == comparison.drought.initial_state
    first = comparison.monthly_metrics()[0]
    market = next(
        item
        for item in first.markets
        if item.region == Region.EUROPEAN_UNION
        and item.commodity == Commodity.SOYBEAN_MEAL
    )
    assert market.demand_tonnes.drought > market.demand_tonnes.baseline
    # Act
    single = data.run_dashboard_simulation(
        data.RunConfig(
            "Synthetic",
            "Consumption Shock",
            shock_kind="Consumption Shock",
            shock_region=Region.EUROPEAN_UNION,
            shock_commodity=Commodity.SOYBEAN_MEAL,
            shock_percent=30,
        )
    )
    # Assert
    assert single.comparison is None and single.baseline == comparison.drought


def test_consumption_controls_and_comparison_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execute the selected meal demand experiment only when requested."""
    # Arrange
    from soybean_sim.models import Commodity, Region

    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Consumption Shock").run()
    app.sidebar.selectbox[2].select(Region.EUROPEAN_UNION).run()
    app.sidebar.selectbox[3].select(Commodity.SOYBEAN_MEAL).run()
    app.slider[0].set_value(30).run()
    app.sidebar.selectbox[4].select("Compare with Baseline").run()
    # Assert
    execute.assert_not_called()
    # Act
    app.button[0].click().run(timeout=30)
    # Assert
    assert not app.exception and not app.error
    # Act
    app.sidebar.radio[0].set_value("Scenario Comparison").run()
    # Assert
    assert not app.exception and not app.error
    assert any("soybean meal consumption" in item.value for item in app.caption)
    assert any("not recorded" in item.value for item in app.caption)
    assert (
        app.session_state["dashboard_result"].config.shock_commodity
        == Commodity.SOYBEAN_MEAL
    )
    execute.assert_called_once()


def test_crusher_controls_preview_and_explicit_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preview existing regional settings without running the engine."""
    # Arrange
    execute = Mock(wraps=data.run_dashboard_simulation)
    monkeypatch.setattr(data, "run_dashboard_simulation", execute)
    app = AppTest.from_file(
        Path(__file__).resolve().parents[3] / "dashboard/app.py"
    ).run()
    # Act
    app.sidebar.selectbox[1].select("Crusher Configuration").run()
    # Assert
    assert app.sidebar.selectbox[2].options == ["Argentina"]
    # Act
    app.slider[0].set_value(25).run()
    app.slider[1].set_value(20).run()
    # Assert
    execute.assert_not_called()
    assert any("100.00 to 125.00" in item.value for item in app.caption)
    # Act
    app.sidebar.selectbox[3].select("Compare with Baseline").run()
    app.button[0].click().run(timeout=30)
    # Assert
    assert not app.exception and not app.error
    result = app.session_state["dashboard_result"]
    assert result.config.capacity_change_percent == 25
    assert result.comparison is not None
    # Act
    app.sidebar.radio[0].set_value("Scenario Comparison").run()
    # Assert
    assert not app.exception and not app.error
    assert any("Processing cost" in item.value for item in app.caption)
    execute.assert_called_once()
