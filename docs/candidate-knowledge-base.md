# Candidate Knowledge Base storage and deletion

Career documents are stored as private PDF blobs in the application database. Each record is scoped to its authenticated owner and includes its original filename, category, upload time, size, checksum, processing status and version group. The API does not publish document URLs or filesystem paths. Downloads require the same owner authorization as the profile.

The first release parses embedded PDF text only. Image-only PDFs are retained and marked `scanned_image_only`; OCR is not run. Extraction is deterministic and source backed. Extracted facts remain unverified until the candidate confirms them. A document that fails parsing remains available with a failure status and no extracted facts. No document is sent to OpenRouter by this ingestion flow.

Uploading a changed document as a version creates a new record and preserves earlier versions. Duplicate checksums for the same owner are reported without creating another document or processing record. Career preferences are stored independently from document facts because they describe current intent rather than document claims.

When a candidate deletes a document, the database cascades deletion to its processing record and extracted facts. Conflict links to deleted facts are removed; a conflict with fewer than two remaining competing facts is deleted, and surviving facts that were marked conflicting solely for that conflict return to `extracted`. User-entered preferences and manually corrected facts are not tied to the source document and are retained. Deleting a document cannot delete another owner's data.

PDF uploads are limited by `CAREEROPS_MAX_PDF_BYTES` (10 MiB default, capped at 20 MiB) and 50 pages. Extracted text is capped at 200,000 characters. Parsing does not execute embedded content. Scanned PDFs are not OCR processed.
