from careerops.integrations.discovery import refresh_summary


def test_refresh_summary_distinguishes_jobs_empty_and_failed_sources():
    result = refresh_summary([{"status": "success"}, {"status": "empty"}, {"status": "failed"}])
    assert result == {"status": "partially_completed", "source_counts": {"success": 1, "empty": 1, "failed": 1}, "enabled_sources": 3}


def test_all_empty_sources_are_a_completed_run():
    assert refresh_summary([{"status": "empty"}])["status"] == "completed"


def test_no_enabled_sources_is_not_reported_as_success():
    assert refresh_summary([])["status"] == "failed"
