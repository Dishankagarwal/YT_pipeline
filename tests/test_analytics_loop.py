from datetime import date
from unittest.mock import Mock

from yt_tier1_engine import analytics_loop as analytics
from yt_tier1_engine import db
from yt_tier1_engine.cli import main
from yt_tier1_engine.script_gen import _read_feedback


def test_reports_uploaded_videos_only(tmp_path, monkeypatch):
    database = tmp_path / "test.db"
    db.initialize_database(database)
    for index in range(3):
        _, video = db.create_topic_video(database, "Story", f"https://example.org/{index}")
        if index < 2:
            for status in ("RESEARCHED", "PACKAGED", "SCRIPT_APPROVED", "RENDERED"):
                db.transition_video(database, video, status)
            db.approve_rendered_video(database, video)
            db.record_uploaded_video(database, video, f"yt{index}")
    service = Mock()
    monkeypatch.setattr(analytics, "_service", lambda: service)
    query = service.reports.return_value.query
    query.return_value.execute.side_effect = [
        {"rows": [[100, 500, 300, 50, 8]]},
        {"rows": [["US", 20], ["GB", 10], ["CA", 5], ["AU", 4], ["FR", 21]]},
        {"rows": [[0.2, 0.65], [0.1, 0.9]]},
        {"rows": [[50, 60, 72, 20, 1]]}, {}, {},
    ]
    report = analytics.write_feedback(database, tmp_path / "report.md", days=7).read_text(encoding="utf-8")
    assert "Top by average viewed — #1" in report
    assert "Bottom by average viewed — #2" in report
    assert "100 | 500.0 | 300.0 | 50.0% | 8 | 39.0% | 25.0 pp at 10–20%" in report
    assert "20.0% | 1 | — | —" in report
    assert [call.kwargs["filters"] for call in query.call_args_list] == ["video==yt0"] * 3 + ["video==yt1"] * 3
    first = query.call_args_list[0].kwargs
    assert (date.fromisoformat(first["endDate"]) - date.fromisoformat(first["startDate"])).days == 6
    assert first["metrics"] == analytics.METRICS
    assert [row.status for row in db.list_videos(database)] == ["UPLOADED", "UPLOADED", "DISCOVERED"]


def test_offline_cli_and_sample_exclusion(tmp_path, monkeypatch):
    service = Mock(side_effect=AssertionError("Unexpected OAuth"))
    monkeypatch.setattr(analytics, "_service", service)
    output = tmp_path / "sub" / "weekly_feedback.md"
    args = ["--database", str(tmp_path / "db"), "analytics", "--dry-run", "--output", str(output)]
    assert main(args) == 0
    report = output.read_text(encoding="utf-8")
    assert report.startswith(analytics.SAMPLE_HEADER)
    assert "Sample A" in report and "Sample B" in report and "3. " in report
    assert _read_feedback(output) == ""
    assert main(args + ["--days", "0"]) == 2
    service.assert_not_called()
