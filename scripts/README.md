# Scripts

One-off utilities, not part of the running app. Run them from the repository root with the
virtual environment active, e.g. `python scripts/migrations/run_cfm_migration.py`.

| Script | Purpose |
|---|---|
| `migrations/run_cfm_migration.py` | Adds the CFM / flow-rate fields to HVAC components and segments |
| `migrations/run_path_migration.py` | Adds the newer HVAC path fields to an existing database |
| `migrations/migrate_materials_to_component_library.py` | Imports `STANDARD_MATERIALS` into the Component Library (see `docs/guides/migrations/MATERIALS_MIGRATION_GUIDE.md`) |
| `data/populate_silencer_database.py` | Fills the silencer product database |
| `debug/debug_segment_data.py` | Compares segment data in the database with what it should be |
| `debug/check_button_placement.py` | Checks that the Advanced Material Search button gets created |
| `dev/install_dev.py` | Development install (installs `requirements.txt`; run from repo root) |
| `dev/setup_enhanced_tracer.py` | Sets up the calculator flow tracer; called by `./init.sh setup` |
