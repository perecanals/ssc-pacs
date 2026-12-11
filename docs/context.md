# PACS documentation context

One **Orthanc** container (`ssc-orthanc`), one native-host **Web App** service on port `8043` (systemd `ssc-web-app` on Linux; launchd `com.ssc.webapp` on macOS), and **two logical PostgreSQL databases** (`orthanc_db` + `stanford-stroke`).

**Give an agent only what it needs:**

| Topic | Doc |
|--------|-----|
| **End-to-end system overview (start here)** | [`reference/system_overview.md`](reference/system_overview.md) |
| Diagrams of the whole system (architecture, components, data model, storage, ingestion, data out, UI) and how to rebuild them | [`figures/README.md`](figures/README.md) |
| Architecture / data flow | [`reference/architecture.md`](reference/architecture.md) |
| Runtime, config files, ports, scripts | [`reference/runtime_and_config.md`](reference/runtime_and_config.md) |
| **Config sources of truth + sync points (deploy map)** | [`reference/configuration_sources.md`](reference/configuration_sources.md) |
| Schema / tables / SQL behavior | [`reference/data_stores.md`](reference/data_stores.md) |
| Data Exports: staff/admin research tables, reports and exports | [`reference/data_exports.md`](reference/data_exports.md) |
| Data Exports credentials, limits, recovery and removal | [`operations/data_exports.md`](operations/data_exports.md) |
| Web App product + UI model | [`reference/web_app.md`](reference/web_app.md) |
| Web App React / `DataTable` detail | [`reference/web_app_frontend.md`](reference/web_app_frontend.md) |
| Image ingestion protocol (ingesting new data) | [`reference/image_ingestion_protocol.md`](reference/image_ingestion_protocol.md) |
| Dataset-specific automatic labels, rule authoring and CLI | [`reference/dataset_autolabelling.md`](reference/dataset_autolabelling.md) |
| Testing, linting, CI (developer setup) | [`guides/installation_and_deployment.md` §8](guides/installation_and_deployment.md) |
| Fresh install | [`guides/installation_and_deployment.md`](guides/installation_and_deployment.md) |
| Deploy on macOS (Linux→Mac deltas, launchd, boot) | [`guides/deployment_on_mac.md`](guides/deployment_on_mac.md) |
| Direct read-only DB access from Python (collaborators, pandas/SQLAlchemy) | [`guides/direct_db_access.md`](guides/direct_db_access.md) |
| Port the stack to a new host (cluster + Orthanc, no reindex) | [`operations/cluster_migration.md`](operations/cluster_migration.md) |
| Day-2 commands | [`operations/commands.md`](operations/commands.md) |
| Upgrading dependencies, staged OHIF/Orthanc qualification and rollback | [`operations/upgrading_dependencies.md`](operations/upgrading_dependencies.md) |
| Schema migrations (Alembic, `stanford-stroke` DB) | [`operations/schema_migrations.md`](operations/schema_migrations.md) |
| PostgreSQL provisioning (cluster OS user, version floor, `provision_postgres.sh`) | [`operations/postgres_provisioning.md`](operations/postgres_provisioning.md) |
| Secret rotation (JWT, Orthanc admin, DB) | [`operations/secret_rotation.md`](operations/secret_rotation.md) |
| Observability (logs, /healthz, /metrics, Grafana) | [`operations/observability.md`](operations/observability.md) |
| Two-DB reconciliation (image_series vs Orthanc) | [`operations/reconciliation.md`](operations/reconciliation.md) |
| Potentially duplicated series (resumable pixel verification, protected patients and label-preserving approval review) | [`operations/duplicate_series.md`](operations/duplicate_series.md) |
| Deleting studies/series (CLI + admin UI, 3 layers) | [`operations/deleting_studies.md`](operations/deleting_studies.md) |
| Dataset layout on disk (`<root>/<slug>/<patient_id>/<StudyUID>`), moving / relocating studies, the linked view | [`operations/dataset_layout.md`](operations/dataset_layout.md) |
| Per-user dataset access (grants, /admin page, enforcement) | [`reference/architecture.md` §5.4](reference/architecture.md) + [`operations/commands.md`](operations/commands.md) |
| Patient identity: datasets, enrollments, linking patients across datasets, per-dataset clinical tables (`import-clinical`) | [`operations/linking_patients.md`](operations/linking_patients.md) |
| Annotation audit trail (history table, trigger, API) | [`operations/annotation_history.md`](operations/annotation_history.md) |
| Backup strategy (Tier 1 active, Tier 2 dormant) | [`operations/backup_strategy.md`](operations/backup_strategy.md) |
| Remote encrypted backups (opt-in SSH/SFTP jobs, retention, activation) | [`operations/remote_backups.md`](operations/remote_backups.md) |
| Restore runbook (DB recovery procedure) | [`operations/restore_runbook.md`](operations/restore_runbook.md) |
| Cold storage design | [`cold_storage/design.md`](cold_storage/design.md) |
| Cold storage operations | [`cold_storage/runbook.md`](cold_storage/runbook.md) |
| Archive volumes (multi-disk cold archive, sentinel, offline behaviour, per-volume backups) | [`cold_storage/archive_volumes.md`](cold_storage/archive_volumes.md) |
| DICOM processing recipes (NIFTI, archive inspection, cleanup) | [`recipes/dicom_processing.md`](recipes/dicom_processing.md) |
| Dated changelog snapshot (frozen; superseded by root `CHANGELOG.md`) | [`history/current_state_changelog.md`](history/current_state_changelog.md) |
