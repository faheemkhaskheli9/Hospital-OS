# Open-Source References — Hospital-OS

Candidate repositories to review and possibly integrate. Stack: Django + PostgreSQL.

Status values: `To review` → `Evaluating` → `Adopted` / `Rejected`. Licenses are as last known; verify before use. AGPL/GPL/source-available licenses can restrict commercial or SaaS use.

## Platform & backend

### [keycloak/keycloak](https://github.com/keycloak/keycloak)
- **What:** Identity and access management: login, SSO, roles, OTP, social login.
- **Possible use:** SSO across hospitals, role-based staff access, MFA for doctors/admins.
- **License:** Apache-2.0
- **Status:** To review

### [celery/celery](https://github.com/celery/celery)
- **What:** Distributed task queue for background and scheduled jobs in Python.
- **Possible use:** Lab result notifications, billing batches, report generation.
- **License:** BSD-3-Clause
- **Status:** To review

### [minio/minio](https://github.com/minio/minio)
- **What:** S3-compatible self-hosted object storage.
- **Possible use:** Store scans, lab PDFs, consent forms.
- **License:** AGPL-3.0
- **Status:** To review

### [novuhq/novu](https://github.com/novuhq/novu)
- **What:** Notification infrastructure: SMS, email, push, in-app, chat channels.
- **Possible use:** SMS/WhatsApp appointment and lab-result notifications.
- **License:** MIT
- **Status:** To review

## Analytics & ops

### [metabase/metabase](https://github.com/metabase/metabase)
- **What:** Self-service BI: dashboards and questions over SQL databases.
- **Possible use:** OPD/IPD volume, revenue and pharmacy stock reports.
- **License:** AGPL-3.0
- **Status:** To review

### [apache/superset](https://github.com/apache/superset)
- **What:** BI and data-exploration platform with embeddable dashboards.
- **Possible use:** Embedded management dashboards per hospital.
- **License:** Apache-2.0
- **Status:** To review

### [PostHog/posthog](https://github.com/PostHog/posthog)
- **What:** Product analytics, feature flags, session replay, A/B tests.
- **Possible use:** Usage analytics per module.
- **License:** MIT (ee/ separate)
- **Status:** To review

### [getsentry/sentry](https://github.com/getsentry/sentry)
- **What:** Error tracking and performance monitoring.
- **Possible use:** Production error tracking.
- **License:** FSL (source-available)
- **Status:** To review

### [louislam/uptime-kuma](https://github.com/louislam/uptime-kuma)
- **What:** Self-hosted uptime and status-page monitoring.
- **Possible use:** Uptime monitoring and status page.
- **License:** MIT
- **Status:** To review

## Healthcare standards & references

### [medplum/medplum](https://github.com/medplum/medplum)
- **What:** FHIR-native healthcare platform: FHIR R4 store, APIs, SDK, React components, SMART on FHIR.
- **Possible use:** FHIR R4 models and APIs; reference for interoperability layer.
- **License:** Apache-2.0
- **Status:** To review

### [hapifhir/hapi-fhir](https://github.com/hapifhir/hapi-fhir)
- **What:** Reference Java FHIR server and libraries.
- **Possible use:** FHIR server for exchanging data with labs/insurers.
- **License:** Apache-2.0
- **Status:** To review

### [openmrs/openmrs-core](https://github.com/openmrs/openmrs-core)
- **What:** Open-source EMR widely used in low-resource settings.
- **Possible use:** Reference EMR data model (encounters, observations, orders).
- **License:** MPL-2.0 + HD
- **Status:** To review

### [Bahmni](https://github.com/Bahmni)
- **What:** Hospital system built on OpenMRS + Odoo for developing countries.
- **Possible use:** Reference for full hospital flows (registration, IPD, lab, billing) in low-resource settings.
- **License:** AGPL-3.0
- **Status:** To review

### [ohcnetwork/care](https://github.com/ohcnetwork/care)
- **What:** Django hospital/patient-care management system (Open Healthcare Network).
- **Possible use:** Django hospital system — closest stack match to compare models and workflows.
- **License:** MIT
- **Status:** To review

### [jodogne/OrthancMirror](https://github.com/jodogne/OrthancMirror)
- **What:** Lightweight DICOM server / mini-PACS with REST API.
- **Possible use:** DICOM/PACS for radiology images.
- **License:** GPL-3.0
- **Status:** To review

## AI

### [Project-MONAI/MONAI](https://github.com/Project-MONAI/MONAI)
- **What:** PyTorch framework for medical-imaging AI (segmentation, classification).
- **Possible use:** Medical image segmentation/classification on radiology data.
- **License:** Apache-2.0
- **Status:** To review

### [docling-project/docling](https://github.com/docling-project/docling)
- **What:** Document parsing: PDF, DOCX, tables and layout to structured text.
- **Possible use:** Parse referral letters and external lab reports.
- **License:** MIT
- **Status:** To review

### [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)
- **What:** Multilingual OCR toolkit (incl. Urdu/Arabic scripts).
- **Possible use:** OCR on handwritten prescriptions and old paper records.
- **License:** Apache-2.0
- **Status:** To review

### [SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- **What:** Fast Whisper speech-to-text (supports Urdu).
- **Possible use:** Doctor dictation to clinical notes (English/Urdu).
- **License:** MIT
- **Status:** To review

### [567-labs/instructor](https://github.com/567-labs/instructor)
- **What:** Structured, validated LLM outputs with Pydantic.
- **Possible use:** Extract structured fields (diagnosis, meds, dosage) from notes.
- **License:** MIT
- **Status:** To review

### [BerriAI/litellm](https://github.com/BerriAI/litellm)
- **What:** One OpenAI-style API/proxy for 100+ LLM providers, with budgets and fallbacks.
- **Possible use:** LLM gateway with local-first routing for patient data privacy.
- **License:** MIT (enterprise separate)
- **Status:** To review

### [ollama/ollama](https://github.com/ollama/ollama)
- **What:** Run open LLMs locally with a simple API.
- **Possible use:** Run models on-premise so patient data stays in the hospital.
- **License:** MIT
- **Status:** To review

### [langfuse/langfuse](https://github.com/langfuse/langfuse)
- **What:** LLM observability: tracing, prompt management, evals.
- **Possible use:** Audit trail and evaluation of AI outputs.
- **License:** MIT (ee/ separate)
- **Status:** To review

### [qdrant/qdrant](https://github.com/qdrant/qdrant)
- **What:** Vector database for semantic search and RAG.
- **Possible use:** RAG over clinical guidelines and hospital SOPs.
- **License:** Apache-2.0
- **Status:** To review

### [explodinggradients/ragas](https://github.com/explodinggradients/ragas)
- **What:** Evaluation metrics for RAG pipelines.
- **Possible use:** Evaluate accuracy of the clinical RAG assistant.
- **License:** Apache-2.0
- **Status:** To review
