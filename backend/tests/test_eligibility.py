from careerops.eligibility import evaluate_job


def fact(value, status="verified", source="reviewed_evidence"):
    return {"value": value, "verification_status": status, "source": source}


def test_experience_range_accepts_one_and_a_half_years_within_one_to_two():
    result = evaluate_job({"description": "Minimum 1-2 years of experience."}, {"years_experience": fact(1.5)})
    assert result["eligibility"] == "eligible"
    assert result["required_years"] == 1
    assert result["required_experience_max"] == 2
    assert result["evidence"][0]["text"] == "1-2 years of experience"


def test_experience_range_marks_one_and_a_half_below_two_to_three_ineligible():
    result = evaluate_job({"description": "2-3 years of experience required."}, {"years_experience": fact(1.5)})
    assert result["eligibility"] == "eligible"
    assert result["experience_gap_years"] == 0.5
    assert "gap warning" in (result["experience_gap_warning"] or "").lower()


def test_missing_verified_candidate_experience_is_potentially_eligible():
    result = evaluate_job({"description": "At least 2 years experience."}, {})
    assert result["eligibility"] == "eligible"
    assert result["required_years"] == 2.0


def test_missing_preferred_skill_does_not_fail_and_is_labelled_preferred():
    result = evaluate_job({"description": "Python required. Snowflake preferred."}, {"skills": fact(["Python"])})
    assert result["eligibility"] == "unknown"
    assert "Snowflake" in result["preferred_skills"]
    assert result["matched_required_skills"] == ["Python"]


def test_title_is_not_misread_as_a_required_skill():
    result = evaluate_job({"title": "Data Engineer", "description": "Required skills: Python"}, {"skills": fact(["Python"])})
    assert result["eligibility"] == "unknown"
    assert result["required_skills"] == ["Python"]


def test_experience_text_before_required_skills_is_not_misread_as_a_skill():
    result = evaluate_job({"description": "Experience: 4 - 7 years. Required Skills: Arista SDWAN and Cisco Firewall."},
                          {"years_experience": fact(7), "skills": fact(["Arista SDWAN", "Cisco Firewall"])})
    assert result["eligibility"] == "ineligible"
    assert result["required_skills"] == ["Arista SDWAN", "Cisco Firewall"]


def test_missing_candidate_skill_facts_are_not_a_failed_hard_requirement():
    result = evaluate_job({"description": "Must have Python and SQL."}, {})
    assert result["eligibility"] == "unknown"
    assert result["missing_requirements"] == ["skills"]


def test_conflicting_experience_thresholds_remain_unknown():
    result = evaluate_job({"description": "Minimum 2 years experience, at least 3 years experience."}, {"years_experience": fact(5)})
    assert result["eligibility"] == "unknown"
    assert "ambiguous" in result["reasons"][0]


def test_self_reported_candidate_fact_is_labelled_in_reason():
    result = evaluate_job({"description": "Minimum 1 year experience."}, {"years_experience": fact(1.5, source="candidate_self_report")})
    assert result["eligibility"] == "eligible"
    assert "Lowest stated experience threshold: 1 years" in result["reasons"][0]


def test_required_and_preferred_boundary_with_period_does_not_leak_aws():
    result = evaluate_job(
        {"description": "Required skills: Python, SQL, AWS. Preferred skills: Kafka."},
        {"skills": fact(["Python", "SQL", "AWS"])},
    )
    assert result["required_skills"] == ["Python", "SQL", "AWS"]
    assert result["preferred_skills"] == ["Kafka"]
    assert result["matched_required_skills"] == ["Python", "SQL", "AWS"]
    assert result["matched_preferred_skills"] == []


def test_empty_description_and_punctuation_headings():
    empty = evaluate_job({"title": "Data Engineer", "description": ""}, {"skills": fact(["Python"])})
    assert empty["required_skills"] == []
    assert empty["preferred_skills"] == []
    assert empty["eligibility"] == "unknown"

    dotted = evaluate_job(
        {"description": "Essential skills - Node.js, Python; Nice-to-have: Spark & Airflow."},
        {"skills": fact(["Python", "Node.js"])},
    )
    assert dotted["required_skills"] == ["Node.js", "Python"]
    assert dotted["preferred_skills"] == ["Spark", "Airflow"]
    assert dotted["matched_required_skills"] == ["Node.js", "Python"]


def test_ambiguous_skill_list_and_case_insensitive_matching():
    result = evaluate_job(
        {"description": "Must have python, sql, snowflake preferred: dbt."},
        {"skills": fact(["Python", "SQL"])},
    )
    assert "python" in [s.casefold() for s in result["required_skills"]]
    assert "sql" in [s.casefold() for s in result["required_skills"]]
    assert "snowflake" in [s.casefold() for s in result["required_skills"]]
    assert "dbt" not in [s.casefold() for s in result["required_skills"]]


def test_domain_qualified_plus_years_experience_is_parsed():
    result = evaluate_job(
        {"title": "Data Engineer I", "description": "Basic qualifications: 1+ years of data engineering experience. Experience with SQL and Python."},
        {"years_experience": fact(1.5), "skills": fact(["Python", "SQL"])},
    )
    assert result["eligibility"] == "eligible"
    assert result["required_years"] == 1.0


def test_lowest_experience_threshold_matrix():
    import pytest

    cases = [
        ("0-2 years of experience.", "eligible", 0.0, 2.0),
        ("1-3 years of experience.", "eligible", 1.0, 3.0),
        ("2-3 years of experience.", "eligible", 2.0, 3.0),
        ("2-4 years of experience.", "eligible", 2.0, 4.0),
        ("2-5 years of experience.", "eligible", 2.0, 5.0),
        ("3-5 years of experience.", "eligible", 3.0, 5.0),
        ("3+ years of experience.", "eligible", 3.0, None),
        ("4-5 years of experience.", "ineligible", 4.0, 5.0),
        ("4+ years of experience.", "ineligible", 4.0, None),
        ("Requires 5 years of experience.", "ineligible", 5.0, None),
        ("Build scalable data pipelines.", "unknown", None, None),
        ("Minimum 2 years experience, at least 4 years experience.", "unknown", None, None),
    ]
    for desc, expected_status, expected_low, expected_high in cases:
        res = evaluate_job({"company": "Acme Corp", "title": "Engineer", "description": desc}, {})
        assert res["eligibility"] == expected_status, f"Failed for {desc!r}: got {res['eligibility']}"
        assert res["required_years"] == expected_low, f"Low mismatch for {desc!r}: got {res['required_years']}"
        assert res["required_experience_max"] == expected_high, f"High mismatch for {desc!r}: got {res['required_experience_max']}"



def test_experience_only_eligibility_ignores_skills_location_title_salary_mismatch():
    cand = {"years_experience": fact(1.5), "skills": fact(["Python"])}
    prefs = {"primary_roles": ["Data Engineer"], "locations": ["Mumbai"], "salary_minimum": 1500000}

    # 2-3 years with completely different skills, location, title, and salary -> MUST proceed (potentially_eligible)
    job = {
        "company": "Acme Corp",
        "title": "Frontend Staff Architect",
        "location": "London, UK",
        "description": "2-3 years of experience. Required skills: Rust, Solidity, Kubernetes.",
    }
    res = evaluate_job(job, cand, prefs)
    assert res["eligibility"] == "eligible"
    assert res["experience_gap_years"] == 0.5
    assert "Rust" in res["required_skills"]

    # 0-2 years with missing required skills -> eligible (skills never block)
    job_low = {
        "company": "Acme Corp",
        "title": "Marketing Lead",
        "location": "Tokyo",
        "description": "1+ years of experience. Required skills: Salesforce, Tableau.",
    }
    res_low = evaluate_job(job_low, cand, prefs)
    assert res_low["eligibility"] == "eligible"

    # 4+ years -> excluded
    job_4 = {"company": "Acme Corp", "title": "Data Engineer", "description": "4+ years of experience."}
    assert evaluate_job(job_4, cand, prefs)["eligibility"] == "ineligible"

    # Missing experience -> unknown (not rejected)
    job_unk = {"company": "Acme Corp", "title": "Data Engineer", "description": "Required skills: Rust."}
    assert evaluate_job(job_unk, cand, prefs)["eligibility"] == "unknown"
