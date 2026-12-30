"""Tests for tabular CSV/Excel I/O, CLI execution, and offscreen Qt smoke checks."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import main as cli_main
from file_io.tabular import (
    load_from_csv_dir,
    load_from_excel,
    load_params,
    save_solution_csv,
    save_solution_excel,
    save_to_csv_dir,
    save_to_excel,
)
from optimizer.genetic import GeneticOptimizer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_csv_and_excel_round_trip_parity(tmp_path):
    """Exporting JSON config to CSV dir and Excel and reloading preserves key factory fields."""
    original = load_params(REPO_ROOT / "examples" / "small_factory.json")

    csv_dir = tmp_path / "factory_csv"
    xlsx_path = tmp_path / "factory.xlsx"
    save_to_csv_dir(original, csv_dir)
    save_to_excel(original, xlsx_path)

    from_csv = load_from_csv_dir(csv_dir)
    from_xlsx = load_from_excel(xlsx_path)

    for loaded in (from_csv, from_xlsx):
        assert loaded.planning_horizon_days == original.planning_horizon_days
        assert loaded.start_date == original.start_date
        assert len(loaded.lines) == len(original.lines)
        assert len(loaded.skus) == len(original.skus)
        assert len(loaded.shifts) == len(original.shifts)

        for orig_line, new_line in zip(original.lines, loaded.lines, strict=True):
            assert new_line.line_id == orig_line.line_id
            assert set(new_line.compatible_skus) == set(orig_line.compatible_skus)
            for sku_id in orig_line.compatible_skus:
                orig_speed = orig_line.get_speed_for_sku(sku_id)
                new_speed = new_line.get_speed_for_sku(sku_id)
                assert new_speed == pytest.approx(orig_speed)

        for orig_sku, new_sku in zip(original.skus, loaded.skus, strict=True):
            assert new_sku.sku_id == orig_sku.sku_id
            assert new_sku.demand_units == orig_sku.demand_units
            assert new_sku.priority == orig_sku.priority
            assert new_sku.min_batch_size == orig_sku.min_batch_size


def test_load_params_auto_detection_and_errors(tmp_path):
    """Auto-detection resolves .json, .xlsx, directory, or .csv inside directory; rejects bad input."""
    assert len(load_params(REPO_ROOT / "templates").lines) == 2
    assert len(load_params(REPO_ROOT / "templates" / "lines.csv").lines) == 2
    assert len(load_params(REPO_ROOT / "templates" / "factory_template.xlsx").lines) == 2

    bad_file = tmp_path / "factory.txt"
    bad_file.write_text("invalid")
    with pytest.raises(ValueError, match="Cannot infer input format"):
        load_params(bad_file)

    empty_dir = tmp_path / "empty_csv"
    empty_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        load_from_csv_dir(empty_dir)


def test_solution_export_csv_and_excel(tmp_path):
    """Solving small_factory exports valid CSV rows and multi-sheet Excel summary."""
    random.seed(42)
    params = load_params(REPO_ROOT / "templates" / "factory_template.xlsx")
    optimizer = GeneticOptimizer(params, population_size=15, generations=10, verbose=False)
    solution = optimizer.solve()
    blocks = solution.get_all_blocks_sorted()
    assert len(blocks) > 0

    csv_out = tmp_path / "schedule.csv"
    xlsx_out = tmp_path / "schedule.xlsx"
    save_solution_csv(solution, csv_out)
    save_solution_excel(solution, xlsx_out)

    csv_lines = csv_out.read_text(encoding="utf-8").strip().splitlines()
    assert len(csv_lines) == len(blocks) + 1
    assert "block_id,line_id,sku_id" in csv_lines[0]

    wb = load_workbook(xlsx_out, read_only=True)
    try:
        assert set(wb.sheetnames) == {"Summary", "Schedule", "Fulfillment"}
    finally:
        wb.close()


def test_cli_end_to_end_formats(tmp_path):
    """CLI solves JSON, CSV directory, and Excel inputs reproducibly and exports outputs."""
    json_out = tmp_path / "water_schedule.json"
    rc_water = cli_main([
        "-i",
        str(REPO_ROOT / "examples" / "water_factory_config.json"),
        "-o",
        str(json_out),
        "--population",
        "20",
        "--generations",
        "15",
        "--seed",
        "42",
        "--quiet",
    ])
    assert rc_water == 0
    assert json_out.exists()

    xlsx_out = tmp_path / "template_schedule.xlsx"
    rc_xlsx = cli_main([
        "-i",
        str(REPO_ROOT / "templates" / "factory_template.xlsx"),
        "-o",
        str(xlsx_out),
        "--population",
        "15",
        "--generations",
        "10",
        "--seed",
        "42",
        "--quiet",
    ])
    assert rc_xlsx == 0
    assert xlsx_out.exists()

    csv_out = tmp_path / "csv_schedule.csv"
    rc_csv = cli_main([
        "-i",
        str(REPO_ROOT / "templates"),
        "-o",
        str(csv_out),
        "--population",
        "15",
        "--generations",
        "10",
        "--runs",
        "2",
        "--scenario",
        "balanced",
        "--seed",
        "42",
        "--quiet",
    ])
    assert rc_csv == 0
    assert csv_out.exists()


@pytest.mark.parametrize(("args", "runs"), [([], 7), (["--runs", "1"], 1), (["--runs", "3"], 3)])
def test_scenario_runs(args, runs, capsys):
    """An explicit run count wins even when it is one."""
    from unittest.mock import patch

    with (
        patch("app.cli.GeneticOptimizer") as single,
        patch("app.cli.EnsembleOptimizer") as ensemble,
        patch("app.cli.evaluate_solution", return_value={"feasible": True}),
        patch("app.cli.print_solution_summary"),
        patch("app.cli.get_demand_fulfillment_pct", return_value=100),
    ):
        ensemble.return_value.solve.return_value = (None, None)
        assert (
            cli_main(["-i", str(REPO_ROOT / "templates"), "--scenario", "heavy_week", *args]) == 0
        )
        if runs == 1:
            single.assert_called_once()
            ensemble.assert_not_called()
        else:
            single.assert_not_called()
            assert ensemble.call_args.kwargs["num_runs"] == runs
        params = (single if runs == 1 else ensemble).call_args.args[0]
        assert f"w_priority={params.w_priority}" in capsys.readouterr().out


@pytest.mark.parametrize("runs", ["0", "-1"])
def test_reject_nonpositive_runs(runs):
    """Reject invalid counts before attempting to load the input."""
    with pytest.raises(SystemExit) as exc:
        cli_main(["-i", "missing.json", "--runs", runs])
    assert exc.value.code == 2


def test_offscreen_qt_main_window_smoke():
    """PySide6 MainWindow initializes offscreen, loads demo parameters, and renders panels."""
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from app.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    window = MainWindow()
    assert window.params is not None
    assert window.config_panel.horizon_spin.value() == window.params.planning_horizon_days
    window.close()


@pytest.fixture
def planner_window(monkeypatch):
    """Open the demo without requiring a display or modal dialogs."""
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "information", lambda *_: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: None)
    window = MainWindow()
    yield window
    window.close()
    app.processEvents()


def test_schedule_invalidated_on_load_and_edit(planner_window, monkeypatch, tmp_path):
    """Only the run for the displayed inputs can be exported."""
    from types import SimpleNamespace

    from PySide6.QtWidgets import QFileDialog

    from core.solution import ScheduleSolution

    window = planner_window
    window._set_running(True)
    assert not window.config_panel.isEnabled()
    assert not window.load_btn.isEnabled()
    best = SimpleNamespace(fitness=0, demand_pct=100, total_changeovers=0)
    history = SimpleNamespace(runs=[], best_ever=best)
    window._on_optimization_finished(ScheduleSolution([], window.params), history)
    assert window.export_btn.isEnabled()
    assert window.load_btn.isEnabled()
    path = REPO_ROOT / "examples/water_factory_config.json"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    window._load_config()
    assert window.solution is None
    assert not window.export_btn.isEnabled()

    window._on_optimization_finished(ScheduleSolution([], window.params), history)
    output = tmp_path / "schedule.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    window._export_schedule()
    assert output.exists()
    window.config_panel.sku_table.item(0, 1).setText("42000")
    assert window.solution is None
    assert not window.run_btn.isEnabled()
    window.config_panel.apply_btn.click()
    assert window.run_btn.isEnabled()
    assert not window.export_btn.isEnabled()
    assert window.params.skus[0].demand_units == 42000


def test_speed_matrix_round_trip(planner_window):
    """The editor uses nominal units per hour and preserves fractional multipliers."""
    panel = planner_window.config_panel
    line = panel.params.lines[0]
    sku = panel.params.skus[0].sku_id
    cell = panel.speed_table.item(0, 0)
    assert float(cell.text().replace(",", "")) == 2000
    others = line.compatible_skus[1:]
    other_rates = [line.get_speed_for_sku(s) for s in others]
    cleaning = [item.cleaning_time_minutes for item in panel.params.lines]
    changeovers = [m.default_minutes for m in panel.params.changeover_matrices]
    cell.setText("1500.5")
    panel.apply_btn.click()
    assert line.get_speed_for_sku(sku) == pytest.approx(1500.5 * line.efficiency_percent / 100)
    assert [line.get_speed_for_sku(s) for s in others] == other_rates
    assert [item.cleaning_time_minutes for item in panel.params.lines] == cleaning
    assert [m.default_minutes for m in panel.params.changeover_matrices] == changeovers
    cell.setText("0")
    panel.cleaning_spin.setValue(40)
    panel.changeover_spin.setValue(90)
    panel.apply_btn.click()
    assert sku not in line.compatible_skus
    assert all(item.cleaning_time_minutes == 40 for item in panel.params.lines)
    assert all(m.default_minutes == 90 for m in panel.params.changeover_matrices)


def test_invalid_rate_blocks_run_without_partial_edits(planner_window):
    """Invalid numbers leave the previous configuration intact."""
    panel = planner_window.config_panel
    previous = panel.params.skus[0].demand_units
    panel.sku_table.item(0, 1).setText("765")
    for invalid in ("bad", "-1", "nan", "inf"):
        panel.speed_table.item(0, 0).setText(invalid)
        panel.apply_btn.click()
        assert panel.params.skus[0].demand_units == previous
        assert panel.apply_btn.isEnabled()
        assert not planner_window.run_btn.isEnabled()
