# Changelog

All notable changes to the FitFood project will be documented in this file. This project adheres to Semantic Versioning (`vMAJOR.MINOR.PATCH`).

## [1.0.0-mvp] - 2026-06-21

### Added
* Initial SQLite database integration with SQLAlchemy models for inventory management.
* Core product manual logging and receipt QR code parsing layout definitions.
* Automated Scrum project boards and custom configuration views.
* Standardized issue and PR tracking workflows.


## AI/provider hardening

- Added a universal OpenAI-compatible LLM client.
- Added Codex Sale/OpenAI-compatible environment variables.
- Receipt OCR, meal plan generation, and recipe recommendations can now use `FITFOOD_LLM_PROVIDER=openai`.
- Barcode import no longer fails when OpenFoodFacts is unavailable or does not know the barcode; the backend returns/imports a manual barcode draft instead.
- Backend tests pass: 106 passed.
