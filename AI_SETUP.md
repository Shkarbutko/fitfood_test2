# FitFood AI setup

The project now uses an OpenAI-compatible LLM provider as the primary AI runtime.
This works with Codex Sale, OpenAI, or any gateway that implements `/v1/chat/completions`.

## Recommended `.env` values for Codex Sale

```env
FITFOOD_LLM_ENABLED=true
FITFOOD_LLM_PROVIDER=openai
FITFOOD_OPENAI_BASE_URL=https://codex.sale/v1
FITFOOD_OPENAI_API_KEY=your_codex_sale_key
FITFOOD_OPENAI_MODEL=gpt-5.4
FITFOOD_OPENAI_VISION_MODEL=gpt-5.4
FITFOOD_LLM_DAILY_REQUEST_BUDGET=100
```

## What uses AI

- Receipt OCR: image -> structured JSON preview -> user confirmation -> inventory items.
- Recipe recommendations: backend ranks recipes first, then the LLM explains the best choices.
- Meal planning: backend sends candidate recipes and targets, LLM returns JSON with selected recipe IDs.

## What does not require AI

- Barcode lookup uses OpenFoodFacts first. If OpenFoodFacts is down or the barcode is missing, FitFood now falls back to a manual barcode draft instead of failing the flow.
- Inventory CRUD, expiration tracking, shopping list, and regular recipe matching do not require AI.

## Barcode fallback

`GET /api/v1/imports/barcode/{barcode}` now always returns a usable suggestion.
If OpenFoodFacts succeeds, the suggestion comes from OpenFoodFacts. If it fails, the suggestion is:

```json
{
  "provider": "manual_barcode",
  "display_name": "Barcode product 5449000000996",
  "category": "Other",
  "unit": "pcs"
}
```

`POST /api/v1/imports/barcode/{barcode}` also no longer blocks import when OpenFoodFacts is unavailable. The product can still be added using the reviewed form data.
