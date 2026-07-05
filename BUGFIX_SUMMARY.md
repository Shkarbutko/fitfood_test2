# Bugfix summary

## Fixed

- Fixed a TypeScript syntax bug in `frontend/src/lib/api/fallback.ts`: `estimateFallbackGoal` was accidentally declared twice.
- Added frontend API support for the backend RAG-like recipe recommendation endpoint:
  - `getRecipeRecommendations(...)` in the `FitFoodApi` interface.
  - HTTP client call for `GET /api/v1/fridges/{fridge_id}/recipe-recommendations`.
  - fallback/offline implementation for demo mode.
  - type-safe normalization for recommendation responses.
  - React Query helper `recipeRecommendationsQueryOptions(...)`.
- Connected the Recipes page to the recommendation endpoint and added a small “AI recommendation” summary block.
- Kept the backend LLM recommendation flow safe: it still falls back to deterministic recommendations when an LLM provider is unavailable.

## Verified

Backend tests were run file-by-file because a full single pytest command could exceed the tool timeout in this environment. All backend test files passed.

Frontend checks:

- `npm ci --ignore-scripts --offline` completed successfully.
- `npm test` passed: 4 test files, 33 tests.
- `npm run build` completed successfully.
