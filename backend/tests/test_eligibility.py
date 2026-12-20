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
    assert result["eligibility"] == "potentially_eligible"
    assert result["experience_gap_years"] == 0.5
    assert "gap warning" in (result["experience_gap_warning"] or "").lower()


def test_missing_verified_candidate_experience_is_potentially_eligible():
    result = evaluate_job({"description": "At least 2 years experience."}, {})
    assert result["eligibility"] == "potentially_eligible"
    assert "years_experience" in result["missing_requirements"]


def test_missing_preferred_skill_does_not_fail_and_is_labelled_preferred():
    result = evaluate_job({"description": "Python required. Snowflake preferred."}, {"skills": fact(["Python"])})
    assert result["eligibility"] == "eligible"
    assert "Snowflake" in result["preferred_skills"]
    assert result["matched_required_skills"] == ["Python"]


def test_title_is_not_misread_as_a_required_skill():
    result = evaluate_job({"title": "Data Engineer", "description": "Required skills: Python"}, {"skills": fact(["Python"])})
    assert result["eligibility"] == "eligible"
    assert result["required_skills"] == ["Python"]


def test_experience_text_before_required_skills_is_not_misread_as_a_skill():
    result = evaluate_job({"description": "Experience: 4 - 7 years. Required Skills: Arista SDWAN and Cisco Firewall."},
                          {"years_experience": fact(7), "skills": fact(["Arista SDWAN", "Cisco Firewall"])})
    assert result["eligibility"] == "eligible"
    assert result["required_skills"] == ["Arista SDWAN", "Cisco Firewall"]


def test_missing_candidate_skill_facts_are_not_a_failed_hard_requirement():
    result = evaluate_job({"description": "Must have Python and SQL."}, {})
    assert result["eligibility"] == "potentially_eligible"
    assert result["missing_requirements"] == ["skills"]


def test_conflicting_experience_thresholds_remain_unknown():
    result = evaluate_job({"description": "Minimum 2 years experience, at least 3 years experience."}, {"years_experience": fact(5)})
    assert result["eligibility"] == "unknown"
    assert "ambiguous" in result["reasons"][0]


def test_self_reported_candidate_fact_is_labelled_in_reason():
    result = evaluate_job({"description": "Minimum 1 year experience."}, {"years_experience": fact(1.5, source="candidate_self_report")})
    assert result["eligibility"] == "eligible"
    assert "self-report" in result["reasons"][0]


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


def test_experience_policy_up_to_3_years_allowed_with_explicit_gap():
    cand = {"years_experience": fact(1.5), "skills": fact(["Python", "SQL"])}

    # 0-1 years -> eligible, no gap
    r01 = evaluate_job({"description": "0-1 years of data engineering experience."}, cand)
    assert r01["eligibility"] == "eligible"
    assert r01["experience_gap_years"] is None

    # 1-2 years -> eligible, no gap
    r12 = evaluate_job({"description": "1-2 years of experience."}, cand)
    assert r12["eligibility"] == "eligible"
    assert r12["experience_gap_years"] is None

    # 2-3 years -> allowed with explicit gap warning (never rounded up!)
    r23 = evaluate_job({"description": "2-3 years of professional experience in Data Engineering."}, cand)
    assert r23["eligibility"] == "potentially_eligible"
    assert r23["required_years"] == 2.0
    assert r23["required_experience_max"] == 3.0
    assert r23["experience_gap_years"] == 0.5
    assert "gap warning" in (r23["experience_gap_warning"] or "").lower()

    # Exactly 3 years -> allowed with explicit gap warning
    r3 = evaluate_job({"description": "Requires 3 years of experience."}, cand)
    assert r3["eligibility"] == "potentially_eligible"
    assert r3["required_years"] == 3.0
    assert r3["experience_gap_years"] == 1.5

    # 3+ years -> allowed with explicit gap warning
    r3p = evaluate_job({"description": "3+ years of data engineering experience."}, cand)
    assert r3p["eligibility"] == "potentially_eligible"
    assert r3p["required_years"] == 3.0
    assert r3p["experience_gap_years"] == 1.5

    # 4+ years -> excluded by default
    r4p = evaluate_job({"description": "4+ years of data engineering experience."}, cand)
    assert r4p["eligibility"] == "ineligible"
    assert r4p["required_years"] == 4.0
    assert r4p["experience_gap_years"] == 2.5

    # Ambiguous experience -> unknown (manual review)
    ramb = evaluate_job({"description": "2+ years of Python experience. Minimum 5 years of SQL experience."}, cand)
    assert ramb["eligibility"] == "unknown"

    # Missing experience requirement -> unknown (marked for review, never silently eligible)
    rmiss = evaluate_job({"description": "Build SQL and Python pipelines."}, cand)
    assert rmiss["eligibility"] == "unknown"

    # Capgemini remains permanently excluded even for 0-1 years
    rcap = evaluate_job({"company": "Capgemini", "description": "0-1 years of experience."}, cand)
    assert rcap["eligibility"] == "ineligible"
