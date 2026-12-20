from careerops.application_materials import build_application_materials


def test_materials_use_only_verified_facts_and_keep_source_provenance():
    job = {"title": "Data Engineer", "company": "Example", "external_id": "E-1",
           "posting_url": "https://careers.example/jobs/E-1", "description": "Python and AWS data platform experience.",
           "source_kind": "live", "fetched_at": "2026-12-20T00:00:00+00:00"}
    facts = [
        {"fact_key": "skills", "fact_value": '["Python", "AWS", "Unrelated"]', "source": "reviewed_resume", "verification_status": "verified", "updated_at": "2026-12-01"},
        {"fact_key": "professional_summary", "fact_value": '"Data engineer profile"', "source": "candidate_self_report", "verification_status": "verified", "updated_at": "2026-12-02"},
        {"fact_key": "years_experience", "fact_value": "2", "source": "candidate_self_report", "verification_status": "unverified", "updated_at": "2026-12-03"},
    ]
    result = build_application_materials(job, facts, ["Which skills do you use?", "What degree do you hold?"])
    assert result["job"]["official_vacancy_url"] == job["posting_url"]
    skills = next(section for section in result["resume_draft"]["sections"] if section["section"] == "skills")
    assert skills["content"] == ["Python", "AWS"]
    assert "years_experience" not in result["verified_claims_used"]
    assert result["application_answers"][0]["status"] == "draft_from_verified_facts"
    assert result["application_answers"][1]["status"] == "missing_candidate_information"
    assert result["application_answers"][1]["answer_draft"] is None
    assert result["submission_automation"] == "disabled"
