
from openai import OpenAI, OpenAIError
from config import OPENROUTER_API_KEY, MODELS
import json
from time import perf_counter
from uuid import uuid4
from services.waiting import search_stage

client = OpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url="https://openrouter.ai/api/v1"
)

def _llm_log(request_id, message):
    print(f"[LLM {request_id}] {message}", flush=True)


def ask_llm(system_prompt, user_prompt, temperature=0.2, top_p=None,
                seed=None, *, redact_errors=False, request_timeout=None):
    """
    Отправляет запрос в OpenRouter.
    Если первая бесплатная модель недоступна,
    автоматически переключается на следующую.
    """

    request_id = uuid4().hex[:8]
    started = perf_counter()
    _llm_log(request_id, f"Начало запроса; моделей: {len(MODELS)}")

    last_error = None
    search_stage(slow_text="AI ещё не ответил. Продолжаю ожидание…")

    for attempt, model in enumerate(MODELS, start=1):
        attempt_started = perf_counter()
        _llm_log(request_id, f"Попытка {attempt}/{len(MODELS)}; модель: {model}; отправка запроса")
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temperature,
                top_p=top_p,
                seed=seed,
                **({"timeout": request_timeout} if request_timeout is not None else {}),
            )

            choice = response.choices[0]
            content = choice.message.content
            usage = getattr(response, "usage", None)
            actual_model = getattr(response, "model", None) or model
            _llm_log(
                request_id,
                f"Ответ получен; запрошенная модель: {model}; фактическая модель: {actual_model}; "
                f"время: {perf_counter() - attempt_started:.2f} с; "
                f"символов: {len(content) if isinstance(content, str) else 0}; "
                f"finish_reason: {getattr(choice, 'finish_reason', None)}",
            )
            if usage is not None:
                _llm_log(
                    request_id,
                    f"Токены; вход: {getattr(usage, 'prompt_tokens', None)}; "
                    f"выход: {getattr(usage, 'completion_tokens', None)}; "
                    f"всего: {getattr(usage, 'total_tokens', None)}",
                )
            if not isinstance(content, str) or not content.strip():
                _llm_log(request_id, "Предупреждение: текст ответа пустой")
            _llm_log(request_id, f"Запрос завершён; общее время: {perf_counter() - started:.2f} с")

            search_stage()
            return {
                "success": True,
                "model": model,
                "content": content,
                "usage": usage,
            }

        except Exception as e:
            _llm_log(
                request_id,
                f"Ошибка; модель: {model}; время: {perf_counter() - attempt_started:.2f} с; "
                f"тип: {type(e).__name__}; HTTP: {getattr(e, 'status_code', None)}"
                + ("" if redact_errors else f"; {e}"),
            )
            last_error = e
            if attempt < len(MODELS):
                _llm_log(request_id, f"Переход на следующую модель: {MODELS[attempt]}")
            continue

    _llm_log(request_id, f"Все модели завершились ошибкой; общее время: {perf_counter() - started:.2f} с")
    search_stage()
    return {
        "success": False,
        "model": None,
        "content": None,
        "error": type(last_error).__name__ if redact_errors else str(last_error),
    }

