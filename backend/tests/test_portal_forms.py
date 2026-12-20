import asyncio
import httpx

from careerops.portal_forms import inspect_portal_form, map_candidate_to_portal_fields


def test_greenhouse_portal_form_inspection_and_mapping():
    def handler(request):
        return httpx.Response(200, json={
            "questions": [
                {"label": "First Name", "required": True, "fields": [{"name": "first_name", "type": "input_text", "values": []}]},
                {"label": "Last Name", "required": True, "fields": [{"name": "last_name", "type": "input_text", "values": []}]},
                {"label": "Email", "required": True, "fields": [{"name": "email", "type": "input_text", "values": []}]},
                {"label": "Resume/CV", "required": True, "fields": [{"name": "resume", "type": "input_file", "values": []}]},
                {"label": "Years of Experience", "required": True, "fields": [{"name": "question_1", "type": "input_text", "values": []}]},
                {"label": "Notice Period", "required": False, "fields": [{"name": "question_2", "type": "input_text", "values": []}]},
            ]
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await inspect_portal_form({
                "source_provider": "greenhouse",
                "source_board_id": "databricks",
                "external_id": "8967979002",
                "posting_url": "https://databricks.com/company/careers/open-positions/job?gh_jid=8967979002",
            }, client=client)

    inspected = asyncio.run(run())
    assert inspected["portal_status"] == "form_fields_extracted"
    assert len(inspected["fields"]) == 6

    mapped = map_candidate_to_portal_fields(
        inspected["fields"],
        profile={"display_name": "Sameer Nazir"},
        facts={"years_experience": {"value": 1.5, "verification_status": "verified"}},
        knowledge_facts=[],
        primary_doc={"id": 1, "original_filename": "resume.pdf", "file_size": 1024},
    )
    by_name = {f["name"]: f for f in mapped["mapped_fields"]}
    assert by_name["first_name"]["value"] == "Sameer"
    assert by_name["last_name"]["value"] == "Nazir"
    assert by_name["resume"]["value"] == "Attach file: resume.pdf"
    assert "1.5" in by_name["question_1"]["value"]
    assert by_name["email"]["status"] == "missing_candidate_info"
    assert "Email" in mapped["missing_required_fields"]
    assert "Notice Period" in mapped["missing_optional_fields"]
    assert mapped["submission_policy"] == "manual_approval_required_never_auto_submit"


def test_blocked_portal_is_reported_without_bypass():
    def handler(request):
        return httpx.Response(403, text="Access denied")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await inspect_portal_form({
                "source_provider": "manual_official_url",
                "posting_url": "https://careers.cognizant.com/india-en/jobs/123/",
            }, client=client)

    inspected = asyncio.run(run())
    assert inspected["portal_status"] == "blocked_or_unsupported"
    assert "403" in inspected["reason"]
