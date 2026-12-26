from typing import Dict
from .models import ModelPrice, PriceCalculationRequest, PriceCalculationResponse

# 每百萬 token。
# Gemini 照官方價格頁（https://aistudio.google.com/docs/pricing，2026-12-08 查，#393）的標準模式單價。
MODEL_PRICES: Dict[str, ModelPrice] = {
    "gemini-4-hydrogen": ModelPrice(
        input_text=1.50,
        input_audio=1.50,
        output_text=7.50
    ),
    # 2027-01-01 起的單價；到 2026-12-31 是優惠價（輸入 0.75、輸出 3.75）
    "gemini-3.8-flash": ModelPrice(
        input_text=1.50,
        input_audio=1.50,
        output_text=7.50
    ),
    "gemini-3.5-flash-lite": ModelPrice(
        input_text=0.30,
        input_audio=0.30,
        output_text=2.50
    ),
    "moss-align": ModelPrice(
        input_text=0.0,
        input_audio=0.0,
        output_text=0.0
    ),
    "moss-qwen3-asr": ModelPrice(
        input_text=0.0,
        input_audio=0.0,
        output_text=0.0
    ),
    "vibevoice-qwen3-asr": ModelPrice(
        input_text=0.0,
        input_audio=0.0,
        output_text=0.0
    ),
    "default": ModelPrice(
        input_text=0.30,
        input_audio=1.00,
        output_text=2.50
    )
}


def calculate_price_flow(request: PriceCalculationRequest) -> PriceCalculationResponse:
    model_price = MODEL_PRICES.get(request.model, MODEL_PRICES["default"])

    total_cost = 0.0
    total_input_cost = 0.0
    total_output_cost = 0.0
    total_tokens = 0
    breakdown = []

    for item in request.items:
        item_tokens = item.input_tokens + item.output_tokens
        total_tokens += item_tokens

        if item.content_type == 'audio':
            item_input_cost = (item.input_tokens / 1_000_000) * \
                model_price.input_audio
        else:
            item_input_cost = (item.input_tokens / 1_000_000) * \
                model_price.input_text

        item_output_cost = (item.output_tokens / 1_000_000) * model_price.output_text
        item_cost = item_input_cost + item_output_cost

        total_input_cost += item_input_cost
        total_output_cost += item_output_cost
        total_cost += item_cost

        breakdown.append({
            "task_name": item.task_name,
            "input_tokens": item.input_tokens,
            "output_tokens": item.output_tokens,
            "content_type": item.content_type,
            "cost": item_cost,
            "input_cost": item_input_cost,
            "output_cost": item_output_cost,
        })

    return PriceCalculationResponse(
        total_tokens=total_tokens,
        cost=total_cost,
        input_cost=total_input_cost,
        output_cost=total_output_cost,
        model=request.model,
        breakdown=breakdown,
        processing_time_seconds=request.processing_time_seconds,
        audio_duration_seconds=request.audio_duration_seconds
    )
