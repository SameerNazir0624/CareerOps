import pytest

from careerops.referral_drafts import build_referral_draft


def test_referral_draft_uses_vacancy_and_supplied_contact_evidence_only():
    result = build_referral_draft(
        {"title": "Data Engineer", "company": "Example Co", "external_id": "REQ-17", "posting_url": "https://careers.example/jobs/17"},
        [{"fact_key": "skills", "fact_value": '["Python"]', "source": "reviewed_resume", "verification_status": "verified", "updated_at": "2026-12-20"},
         {"fact_key": "years_experience", "fact_value": "1.5", "source": "candidate_self_report", "verification_status": "unverified", "updated_at": "2026-12-20"}],
        {"name": "Example Employee", "role": "Data Engineer", "team": "Platform", "location": "Pune", "source_url": "https://company.example/team", "source_evidence": "Public team biography listing a data engineering role in Pune.", "confidence": 0.8},
    )
    assert "REQ-17" in result["message_draft"]
    assert "Python" in result["message_draft"]
    assert "years_experience" not in result["message_draft"]
    assert result["contact"]["verification_status"] == "candidate_supplied_not_independently_verified"
    assert result["delivery_automation"] == "disabled"


def test_referral_draft_rejects_linkedin_source():
    with pytest.raises(ValueError, match="outside LinkedIn"):
        build_referral_draft({"title": "Data Engineer", "company": "Example", "posting_url": "https://careers.example/job"},
                             [{"fact_key": "skills", "fact_value": '["Python"]', "source": "doc", "verification_status": "verified"}],
                             {"name": "Person", "role": "Engineer", "source_url": "https://linkedin.com/in/person", "source_evidence": "Profile evidence for an engineering role.", "confidence": 0.5})
