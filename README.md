# Enterprise Workforce Portal, IAM & AI Productivity Engine

![CI Quality Gate](https://github.com/SaiTarunKarnatakam/Employee-curd-flask/actions/workflows/ci.yml/badge.svg)
![Architecture](https://img.shields.io/badge/Architecture-Clean%20Python%20%7C%20Zero--ORM-blue)
![Governance](https://img.shields.io/badge/Compliance-PDPA%20%2F%20SOC%202%20Audit%20Trails-green)
![AI Engine](https://img.shields.io/badge/AI-ChromaDB%20RAG%20%7C%20Task%20Coach-purple)

A modular, enterprise-grade Employee Lifecycle, Zero-Trust Identity & Access Management (IAM), and AI Productivity Portal developed for modernizing manual corporate record systems. Engineered with a native SQLite3 parameterized data layer (8 normalized tables), ChromaDB semantic vector search, Multi-Factor Step-Up Authentication (2FA), Role-Based Access Control (RBAC), immutable administrative mutation audit logs (PDPA / SOC 2), and an AI-powered Smart Task Manager.

---

## Enterprise Modernization Matrix

| Capability | Legacy Baseline (Phase 1) | Modern Enterprise State (Phases 2 & 3) | Business & Compliance Impact |
| :--- | :--- | :--- | :--- |
| **Authentication** | Unauthenticated | Session-managed with 30-min auto-invalidation & forced first-login password rotation | Eliminates credential and session hijacking risks |
| **Privileged Access** | Flat access | 2-Step OTP Authentication for HR & IT Admins | Implements Zero-Trust verification for root roles |
| **IAM Lifecycle** | Shared/manual logins | HR-to-IT separation of duties, cryptographic temp passwords, IT resend/re-issue & auto-offboarding revocation | Prevents orphaned accounts and shared credentials |
| **Access Governance** | Unrestricted | Role-Based Access Control (RBAC) | Enforces strict segregation of operational duties |
| **Data Retention** | Hard Deletes (Data Loss) | Non-destructive soft-delete with re-hire tracking | Preserves organizational tenure & generates fresh IDs |
| **Auditability** | Zero observability | Dual logging: Session logins + Immutable mutation ledger | Ensures complete compliance traceability (PDPA/SOC 2) |
| **Knowledge & RAG** | Static policy docs | Hybrid RAG Assistant (`ChromaDB` + `all-MiniLM-L6-v2` + optional Gemini synthesis) | Sub-second semantic policy retrieval with live SQLite sync |
| **Task Productivity** | Unprioritized lists | Smart Task Manager with overdue escalation, NLP Quick-Add, Semantic Auto-Router & AI Coach | Surfaces `#1 Next Best Action` and prevents team bottlenecks |
| **Quality Gate** | Manual local checks | Automated `unittest` regression suite via GitHub Actions CI | Automated verification on every push to `main` |

---

## Core API & System Endpoints

### Authentication & IAM Lifecycle
- `GET /login` & `POST /login`: Credential verification with automatic 2FA routing for privileged `HR` and `IT` accounts.
- `GET /verify-2fa` & `POST /verify-2fa`: Six-digit `secrets`-generated OTP step-up verification.
- `POST /forgot-password`: Self-service password reset ticket submission without username enumeration.
- `POST /it/provision`, `POST /it/resend/<user_id>`, `POST /it/reissue/<user_id>`, `POST /it/reset-password/<ticket_id>`, `POST /it/revoke/<user_id>`: IT-exclusive credential lifecycle management with dual-mode SMTP/console email dispatch.
- `GET /profile` & `POST /profile`: Self-service password rotation with zero-knowledge purge of temporary credentials.

### Workforce Governance & Telemetry
- `GET /department/<dept_name>`: Role-scoped active personnel directory and Smart Task Manager dashboard.
- `GET /audit/governance`: Immutable administrative ledger recording actor attribution, action type, target IDs, and timestamps.
- `GET /audit/logins`: Session authentication tracking log.
- `GET /api/v1/workforce-summary`: AI telemetry endpoint generating structured headcount distribution, attrition metrics, and LLM-ready context prompts.

### Applied AI & Smart Task Manager
- `GET /faq-assistant` & `POST /api/v1/faq/ask`: Hybrid semantic/generative RAG policy assistant backed by ChromaDB (`./chroma_faq_db`).
- `POST /tasks/add`, `GET|POST /tasks/edit/<task_id>`, `POST /tasks/status/<task_id>`, `POST /tasks/delete/<task_id>`: Role-scoped Task CRUD with automatic overdue escalation.
- `POST /api/v1/tasks/ai-parse`: Natural-language "AI Quick-Add" parser extracting structured task fields from plain English.
- `POST /api/v1/tasks/ai-recommend-assignee`: Semantic role-matching and workload-balanced assignee auto-router.
- `GET /api/v1/tasks/ai-coach`: Live task velocity analyzer recommending the `#1 Next Best Action`.

---

## Local Development & Testing (Windows PowerShell)

1. **Activate Virtual Environment:**
   ```powershell
   .\venv\Scripts\Activate.ps1