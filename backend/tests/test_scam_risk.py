from careerops.scam_risk import assess_scam_risk


def test_clean_official_posting_is_low_risk_with_disclaimer():
    result = assess_scam_risk({
        "company": "Cognizant",
        "title": "Data Engineer",
        "posting_url": "https://careers.cognizant.com/india-en/jobs/12345/data-engineer/",
        "description": "Experience: 1-3 years. Required skills: Python, SQL, Snowflake, AWS.",
    })
    assert result["risk_level"] == "low"
    assert result["warnings"] == []
    assert "does not guarantee" in result["disclaimer"]


def test_impersonating_domain_and_payment_fee_are_high_risk():
    result = assess_scam_risk({
        "company": "Infosys",
        "title": "Data Engineer",
        "posting_url": "https://infosys-careers-apply.blogspot.com/job/1",
        "description": "Pay a refundable registration fee of 2000 INR and send Aadhaar card to hr.infosys@gmail.com.",
    })
    assert result["risk_level"] == "high_risk"
    codes = {w["code"] for w in result["warnings"]}
    assert "suspicious_hosting_or_shortener" in codes
    assert "payment_or_fee_request" in codes
    assert "sensitive_id_or_banking_request" in codes
    assert "personal_email_recruiter" in codes


def test_domain_mismatch_and_personal_email_review():
    mismatch = assess_scam_risk({
        "company": "Deloitte",
        "title": "AWS Data Engineer",
        "posting_url": "https://deloitte-hiring-portal.example/jobs/99",
        "description": "Python and AWS data pipeline role.",
    })
    assert mismatch["risk_level"] == "high_risk"
    assert mismatch["warnings"][0]["code"] == "domain_employer_mismatch"

    personal_only = assess_scam_risk({
        "company": "Acme Data",
        "title": "Data Engineer",
        "posting_url": "https://boards.greenhouse.io/acmedata/jobs/1",
        "description": "Send resume to recruiter.acme@gmail.com.",
    })
    assert personal_only["risk_level"] == "needs_review"
    assert personal_only["warnings"][0]["code"] == "personal_email_recruiter"
