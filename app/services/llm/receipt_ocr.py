from __future__ import annotations

import base64
import hashlib
import re
from io import BytesIO

import pytesseract
from PIL import Image
from collections.abc import Callable
from datetime import date
from typing import Any, Protocol

from sqlalchemy.orm import Session

from app.services.cache.provider_cache import JsonContainer
from app.services.llm.artifacts import AiArtifactStore
from app.services.llm.minimax import MiniMaxJsonResult
from app.services.product_intelligence import enrich_product_name
from app.services.provider_models import (
    ProviderServiceError,
    ReceiptOcrItemSuggestion,
    ReceiptOcrPreview,
)


PROMPT_VERSION = "receipt-ocr-v2"
TASK_TYPE = "receipt_ocr"
SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


RECEIPT_STOP_WORDS = {
    "итого", "скид", "внесено", "сдача", "наличные", "безнал", "карта",
    "спасибо", "продажа", "касса", "кассир", "док", "инн", "эклз", "фн",
    "фд", "фп", "чек", "ккт", "сайт", "адрес", "тел", "смена",
}

NON_FOOD_WORDS = {
    "порошок", "стираль", "кондиционер", "ополаскиватель", "отбеливатель",
    "средство", "чистящ", "моющ", "мыло", "шампун", "гель", "зубн",
    "паста зуб", "щетка", "салфет", "бумага", "пакет", "мешок", "губк",
    "перчат", "ламп", "батар", "игруш", "корм", "кош", "собак", "космет",
    "лекар", "таблет", "посуда", "фольга", "пленка", "уголь", "зажиг",
}

FOOD_WORDS = {
    "томат", "помид", "молоко", "соль", "колбас", "сметан", "масло",
    "ряжен", "кефир", "йогурт", "творог", "сыр", "гауда", "говядин",
    "свинин", "куриц", "рыба", "тунец", "лосось", "сахар", "банан",
    "яблок", "груш", "хлеб", "батон", "рис", "греч", "макарон", "паста",
    "печень", "овсян", "мука", "яйц", "чай", "кофе", "цикор", "сок",
    "вода", "круп", "картоф", "морков", "лук", "чеснок", "огур", "капуст",
}


class ReceiptOcrChatService(Protocol):
    @property
    def model(self) -> str:
        raise NotImplementedError

    def complete_json(
        self,
        *,
        messages: list[dict[str, Any]],
        max_completion_tokens: int = 2000,
        temperature: float = 0.2,
        top_p: float = 0.95,
    ) -> MiniMaxJsonResult:
        raise NotImplementedError


class ReceiptOcrService:
    def __init__(
        self,
        *,
        chat_service: ReceiptOcrChatService,
        artifact_store: AiArtifactStore,
        product_lookup_session: Session | None = None,
        before_provider_call: Callable[[], None] | None = None,
    ) -> None:
        self._chat_service = chat_service
        self._artifact_store = artifact_store
        self._product_lookup_session = product_lookup_session
        self._before_provider_call = before_provider_call

    def _extract_text_from_image(self, image_bytes: bytes) -> str:
        try:
            image = Image.open(BytesIO(image_bytes))
            text = pytesseract.image_to_string(image, lang="rus+eng")
        except Exception as exc:
            raise ProviderServiceError("Local OCR failed") from exc

        text = text.strip()

        if not text:
            raise ProviderServiceError("Local OCR did not find any text on the receipt")

        return text
    
    def preview_from_image(self, image_bytes: bytes, content_type: str) -> ReceiptOcrPreview:
        normalized_content_type = content_type.strip().lower()
        self._validate_image(image_bytes, normalized_content_type)

        image_hash = hashlib.sha256(image_bytes).hexdigest()
        receipt_id = f"receipt:{image_hash}"

        raw_ocr_text = self._extract_text_from_image(image_bytes)
        item_lines = self._extract_receipt_item_lines(raw_ocr_text)
        local_items = self._local_items_from_lines(item_lines)

        input_payload = {
            "byte_size": len(image_bytes),
            "content_type": normalized_content_type,
            "image_sha256": image_hash,
            "receipt_id": receipt_id,
            "ocr_text_sha256": hashlib.sha256(raw_ocr_text.encode("utf-8")).hexdigest(),
            "prompt_input": item_lines,
        }

        cached_output = self._artifact_store.get_output(
            task_type=TASK_TYPE,
            model=self._chat_service.model,
            input_payload=input_payload,
            prompt_version=PROMPT_VERSION,
        )
        if cached_output is not None:
            try:
                return self._preview_from_output(cached_output, receipt_id)
            except ProviderServiceError:
                pass

        print("=" * 60)
        print("RAW OCR TEXT:")
        print(raw_ocr_text)
        print("=" * 60)
        print("CLEANED RECEIPT ITEM LINES:")
        print(item_lines)
        print("=" * 60)

        if self._before_provider_call is not None:
            self._before_provider_call()

        messages = self._build_messages(item_lines)

        try:
            result = self._chat_service.complete_json(
                messages=messages,
                max_completion_tokens=500,
                temperature=0.0,
                top_p=1.0,
            )
            output_json = result.output_json
            input_tokens = result.input_tokens
            output_tokens = result.output_tokens
        except ProviderServiceError:
            # Local fallback: the import still works even if the LLM provider is slow or unavailable.
            output_json = {
                "merchant": None,
                "purchase_date": None,
                "items": local_items,
            }
            input_tokens = 0
            output_tokens = 0

        output_json = self._merge_llm_and_local_items(output_json, local_items)
        preview = self._preview_from_output(output_json, receipt_id)
        stored_output = self._artifact_store.store_output(
            task_type=TASK_TYPE,
            model=self._chat_service.model,
            input_payload=input_payload,
            output_json=preview.model_dump(mode="json"),
            prompt_version=PROMPT_VERSION,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        return self._preview_from_output(stored_output, receipt_id)

    def _validate_image(self, image_bytes: bytes, content_type: str) -> None:
        if content_type not in SUPPORTED_IMAGE_TYPES:
            supported_types = ", ".join(sorted(SUPPORTED_IMAGE_TYPES))
            raise ProviderServiceError(
                f"Unsupported receipt image type. Supported types: {supported_types}"
            )
        if not image_bytes:
            raise ProviderServiceError("Receipt image is empty")
        if len(image_bytes) > MAX_IMAGE_BYTES:
            raise ProviderServiceError("Receipt image is larger than 5 MB")
        if not _content_matches_type(image_bytes, content_type):
            raise ProviderServiceError("Receipt image content does not match declared type")

    def _build_messages(self, cleaned_ocr_text: str) -> list[dict[str, Any]]:
        return [
            {
                "role": "system",
                "content": (
                    "You convert cleaned grocery receipt item lines into JSON. "
                    "Input already contains only possible product lines. "
                    "Keep ONLY edible food or drink. "
                    "Reject household chemicals, cosmetics, medicine, pet food, paper goods, bags, tools, batteries. "
                    "Normalize names: remove brand noise, prices, percentages and weights if they are not part of the product identity. "
                    "Do not invent products. "
                    "Return only valid JSON with this exact shape: "
                    "{\"merchant\":null,\"purchase_date\":null,\"items\":["
                    "{\"display_name\":\"Milk\",\"quantity\":1,\"unit\":\"pcs\","
                    "\"category\":\"dairy\",\"confidence\":0.8,"
                    "\"expiration_date\":null,\"expiration_date_source\":null,"
                    "\"expiration_confidence\":null}]}"
                ),
            },
            {
                "role": "user",
                "content": cleaned_ocr_text,
            },
        ]

    def _extract_receipt_item_lines(self, raw_text: str) -> str:
        lines: list[str] = []
        for raw_line in raw_text.splitlines():
            line = " ".join(raw_line.strip().split())
            if not line or self._is_receipt_noise_line(line):
                continue
            if not self._looks_like_item_line(line):
                continue
            name = self._clean_item_line(line)
            if not name or self._is_non_food_text(name):
                continue
            lines.append(name)
        return "\n".join(lines) if lines else raw_text.strip()

    def _is_receipt_noise_line(self, line: str) -> bool:
        lower = line.lower()
        return any(word in lower for word in RECEIPT_STOP_WORDS)

    def _looks_like_item_line(self, line: str) -> bool:
        if re.match(r"^\d{1,3}\s+", line):
            return True
        lower = line.lower()
        return any(word in lower for word in FOOD_WORDS)

    def _clean_item_line(self, line: str) -> str:
        line = re.sub(r"^\d{1,3}\s+", "", line)
        line = re.sub(r"\d+[,.]\d+\s*[xх]\s*\d+[,.]?\d*", "", line, flags=re.IGNORECASE)
        line = re.sub(r"[=:].*$", "", line)
        line = re.sub(r"\b\d+[,.]\d+\b", "", line)
        line = re.sub(r"\s+", " ", line)
        return line.strip(" -.,;:|/")

    def _is_non_food_text(self, text: str) -> bool:
        lower = text.lower()
        return any(word in lower for word in NON_FOOD_WORDS)

    def _local_items_from_lines(self, item_lines: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for line in item_lines.splitlines():
            name = " ".join(line.strip().split())
            if not name or self._is_non_food_text(name):
                continue
            if not self._is_probably_food_text(name):
                continue
            items.append(
                {
                    "display_name": self._normalize_local_name(name),
                    "quantity": 1,
                    "unit": "pcs",
                    "category": self._guess_category(name),
                    "confidence": 0.55,
                    "expiration_date": None,
                    "expiration_date_source": None,
                    "expiration_confidence": None,
                }
            )
        return items

    def _is_probably_food_text(self, text: str) -> bool:
        lower = text.lower()
        return any(word in lower for word in FOOD_WORDS)

    def _normalize_local_name(self, name: str) -> str:
        replacements = {
            "томаты": "Томаты",
            "томат": "Томаты",
            "молоко": "Молоко",
            "соль": "Соль",
            "колбаса": "Колбаса вареная",
            "сметана": "Сметана",
            "масло": "Масло сливочное",
            "ряженка": "Ряженка",
            "ряменка": "Ряженка",
            "цикорий": "Цикорий",
            "говядина": "Говядина тушеная",
            "сахар": "Сахар",
            "бананы": "Бананы",
            "банан": "Бананы",
            "макарон": "Макароны",
            "сыр": "Сыр Гауда",
            "печенье": "Печенье овсяное",
            "хлеб": "Хлеб",
            "рис": "Рис",
        }
        lower = name.lower()
        for key, value in replacements.items():
            if key in lower:
                return value
        return name[:120]

    def _guess_category(self, name: str) -> str:
        lower = name.lower()
        if any(word in lower for word in ("молоко", "сметан", "сыр", "масло", "ряжен", "кефир", "йогурт", "творог")):
            return "dairy"
        if any(word in lower for word in ("колбас", "говядин", "свинин", "куриц", "мяс")):
            return "meat"
        if any(word in lower for word in ("томат", "помид", "банан", "яблок", "огур", "картоф", "морков")):
            return "produce"
        if any(word in lower for word in ("рис", "макарон", "греч", "круп", "мука")):
            return "grains"
        if any(word in lower for word in ("печень", "хлеб")):
            return "snacks"
        if any(word in lower for word in ("сахар", "соль", "цикор", "чай", "кофе")):
            return "pantry staples"
        return "other"

    def _merge_llm_and_local_items(
        self,
        output_json: JsonContainer,
        local_items: list[dict[str, Any]],
    ) -> JsonContainer:
        output = _as_object(output_json)
        raw_items = output.get("items")
        if not isinstance(raw_items, list) or not raw_items:
            output["items"] = local_items
            return output

        filtered_items: list[dict[str, Any]] = []
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                continue
            name = _first_string(raw_item, ("display_name", "name", "item_name", "product_name"))
            if name is None or self._is_non_food_text(name):
                continue
            category = _string_or_none(raw_item.get("category"), max_length=50) or "other"
            if self._is_non_food_text(category):
                continue
            filtered_items.append(raw_item)

        if not filtered_items:
            output["items"] = local_items
        else:
            output["items"] = filtered_items
        return output

    def _preview_from_output(
        self,
        output_json: JsonContainer,
        receipt_id: str,
    ) -> ReceiptOcrPreview:
        try:
            output = _as_object(output_json)
            purchase_date = _date_or_none(output.get("purchase_date"))
            items = _items_from_output(
                output,
                purchase_date=purchase_date,
                product_lookup_session=self._product_lookup_session,
            )
            return ReceiptOcrPreview(
                receipt_id=receipt_id,
                merchant=_string_or_none(output.get("merchant"), max_length=120),
                purchase_date=purchase_date.isoformat() if purchase_date else None,
                items=items,
                summary={
                    "detected_count": len(items),
                    "model": self._chat_service.model,
                    "receipt_id": receipt_id,
                    "source": "minimax_ocr",
                },
            )
        except (TypeError, ValueError) as exc:
            raise ProviderServiceError("MiniMax receipt OCR output was invalid") from exc


def _as_object(output_json: JsonContainer) -> dict[str, Any]:
    if isinstance(output_json, dict):
        return output_json
    if isinstance(output_json, list):
        return {"items": output_json}
    raise ProviderServiceError("MiniMax receipt OCR output was invalid")


def _items_from_output(
    output: dict[str, Any],
    *,
    purchase_date: date | None,
    product_lookup_session: Session | None,
) -> list[ReceiptOcrItemSuggestion]:
    raw_items = output.get("items")
    if not isinstance(raw_items, list):
        return []

    items: list[ReceiptOcrItemSuggestion] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue

        display_name = _first_string(
            raw_item,
            ("display_name", "name", "item_name", "product_name"),
        )
        if display_name is None:
            continue

        item_purchase_date = (
            _date_or_none(raw_item.get("purchase_date"))
            or purchase_date
            or date.today()
        )
        raw_expiration_date = _date_or_none(raw_item.get("expiration_date"))
        raw_expiration_source = _string_or_none(
            raw_item.get("expiration_date_source"),
            max_length=40,
        )
        enriched_product = enrich_product_name(
            display_name,
            purchase_date=item_purchase_date,
            category=_string_or_none(raw_item.get("category"), max_length=50),
            location=_string_or_none(raw_item.get("location"), max_length=50),
            session=product_lookup_session,
        )
        items.append(
            ReceiptOcrItemSuggestion(
                display_name=enriched_product.display_name,
                normalized_name=enriched_product.normalized_name,
                quantity=_positive_float(raw_item.get("quantity"), default=1),
                unit=_string_or_none(raw_item.get("unit"), max_length=30) or "pcs",
                location=enriched_product.location,
                category=enriched_product.category,
                purchase_date=item_purchase_date,
                expiration_date=raw_expiration_date or enriched_product.expiration_date,
                expiration_date_source=raw_expiration_source
                or (
                    "ocr"
                    if raw_expiration_date is not None
                    else enriched_product.expiration_date_source
                ),
                expiration_confidence=_confidence(raw_item.get("expiration_confidence"))
                if raw_item.get("expiration_confidence") is not None
                else (
                    0.65
                    if raw_expiration_date is not None
                    else enriched_product.expiration_confidence
                ),
                confidence=_confidence(raw_item.get("confidence")),
            )
        )
    return items


def _first_string(raw_item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = _string_or_none(raw_item.get(key), max_length=120)
        if value is not None:
            return value
    return None


def _string_or_none(value: object, *, max_length: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    normalized_value = " ".join(value.strip().split())
    if max_length is not None:
        normalized_value = normalized_value[:max_length]
    return normalized_value or None


def _date_string_or_none(value: object) -> str | None:
    parsed_date = _date_or_none(value)
    return parsed_date.isoformat() if parsed_date else None


def _date_or_none(value: object) -> date | None:
    value_string = _string_or_none(value)
    if value_string is None:
        return None
    try:
        return date.fromisoformat(value_string)
    except ValueError:
        return None


def _positive_float(value: object, *, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str):
        try:
            parsed = float(value.replace(",", "."))
        except ValueError:
            return default
        return parsed if parsed > 0 else default
    return default


def _confidence(value: object) -> float:
    confidence = _positive_float(value, default=0.5)
    return min(confidence, 1.0)


def _content_matches_type(image_bytes: bytes, content_type: str) -> bool:
    if content_type == "image/jpeg":
        return image_bytes.startswith(b"\xff\xd8")
    if content_type == "image/png":
        return image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/webp":
        return (
            len(image_bytes) >= 12
            and image_bytes[:4] == b"RIFF"
            and image_bytes[8:12] == b"WEBP"
        )
    return False
