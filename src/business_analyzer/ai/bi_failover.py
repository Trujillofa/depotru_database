"""Bounded chat generation for Groq-backed Vanna. Never retries SQL execution."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import httpx
from openai import APIConnectionError, APIStatusError

logger = logging.getLogger(__name__)


class GenerationUnavailable(RuntimeError):
    """Keep provider details, prompts and response bodies out of user errors."""


class GroqFailover:
    def __init__(self, client: Any, model: str, alternate: str, local: str):
        self.client = client.with_options(max_retries=0)
        self.models = tuple(dict.fromkeys(m for m in (model, alternate) if m))
        self.local = local
        self._lock = threading.Lock()
        self._retry_at: dict[str, float] = {}

    def _pause(self, model: str, seconds: float) -> None:
        with self._lock:
            self._retry_at[model] = max(
                self._retry_at.get(model, 0), time.monotonic() + seconds
            )

    def snapshot(self) -> dict[str, Any]:
        """Circuit view. Model ids and prompts stay out of the payload."""
        now = time.monotonic()
        with self._lock:
            paused = sum(
                1 for model in self.models if self._retry_at.get(model, 0) > now
            )
        if self.models and paused == len(self.models):
            state = "open"
        elif paused:
            state = "half_open"
        else:
            state = "closed"
        return {
            "state": state,
            "paused_models": paused,
            "configured_models": len(self.models),
            "local_configured": bool(self.local),
        }

    def _local_reply(
        self,
        prompt: list[dict[str, str]],
        timeout: float,
        num_predict: int = 512,
    ) -> str:
        # Do not forward Groq credentials, follow redirects or use a proxy.
        with httpx.Client(trust_env=False, follow_redirects=False) as session:
            response = session.post(
                "http://127.0.0.1:11434/api/chat",
                json={
                    "model": self.local,
                    "messages": prompt,
                    "stream": False,
                    "options": {
                        "temperature": 0,
                        "num_ctx": 8192,
                        "num_predict": num_predict,
                    },
                },
                timeout=httpx.Timeout(timeout, connect=1),
            )
            response.raise_for_status()
            data = response.json()
            if data.get("done") and data.get("done_reason") == "stop":
                return str(data["message"]["content"] or "").strip()
        return ""

    @staticmethod
    def _text_from_result(result: Any) -> str:
        choices = getattr(result, "choices", None)
        if not choices:
            return ""
        choice = choices[0]
        message = getattr(choice, "message", None)
        if message is None:
            return ""
        if choice.finish_reason == "content_filter" or getattr(
            message, "refusal", None
        ):
            raise GenerationUnavailable("Groq rechazó la solicitud.")
        if choice.finish_reason != "stop":
            return ""
        return str(choice.message.content or "").strip()

    def generate(
        self,
        prompt: list[dict[str, str]],
        temperature: float,
        max_tokens: int | None = None,
        deadline_s: float = 46,
    ) -> str:
        """Return model text. This method never executes SQL."""
        from .bi_telemetry import record_provider_event

        deadline = time.monotonic() + deadline_s
        for model in self.models:
            with self._lock:
                if self._retry_at.get(model, 0) > time.monotonic():
                    continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                kwargs: dict[str, Any] = {
                    "model": model,
                    "messages": prompt,
                    "temperature": temperature,
                    "timeout": min(12.0, remaining),
                }
                if max_tokens is not None:
                    kwargs["max_tokens"] = max_tokens
                result = self.client.chat.completions.create(**kwargs)
            except APIConnectionError:
                logger.warning("BI Groq connection failure")
                record_provider_event("fail", provider="groq", status="connection")
                for item in self.models:
                    self._pause(item, 30)
                break
            except APIStatusError as exc:
                status = exc.status_code
                billing = status == 402 or (
                    status == 403
                    and any(
                        word in str(exc).lower()
                        for word in ("credit", "billing", "spending limit")
                    )
                )
                logger.warning("BI Groq model=%s status=%d", model, status)
                record_provider_event("fail", provider="groq", status=str(status))
                if billing or status == 401 or status >= 500 or status == 408:
                    for item in self.models:
                        self._pause(item, 300 if billing or status == 401 else 30)
                    break
                if status == 429:
                    self._pause(model, 60)
                elif status == 404:
                    self._pause(model, 300)
                elif status != 413:
                    raise GenerationUnavailable("Groq rechazó la solicitud.") from None
                continue
            except (TimeoutError, httpx.TimeoutException):
                logger.warning("BI Groq timeout")
                record_provider_event("fail", provider="groq", status="timeout")
                for item in self.models:
                    self._pause(item, 30)
                break
            except Exception:
                logger.warning("BI Groq unexpected failure")
                record_provider_event("fail", provider="groq", status="unexpected")
                raise GenerationUnavailable(
                    "Generación BI temporalmente no disponible."
                ) from None
            try:
                text = self._text_from_result(result)
            except GenerationUnavailable:
                record_provider_event("fail", provider="groq", status="policy")
                raise
            except (AttributeError, TypeError, KeyError, IndexError, ValueError):
                logger.warning("BI malformed completion")
                record_provider_event("fail", provider="groq", status="malformed")
                continue
            if text:
                logger.info("BI generation provider=groq")
                record_provider_event("success", provider="groq", status="ok")
                return text
            logger.warning("BI incomplete completion")

        remaining = deadline - time.monotonic()
        if self.local and remaining > 1:
            predict = 512 if max_tokens is None else min(int(max_tokens), 768)
            try:
                reply = self._local_reply(prompt, remaining, num_predict=predict)
                if reply:
                    logger.info("BI generation provider=ollama")
                    record_provider_event("success", provider="ollama", status="ok")
                    return reply
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                logger.warning("BI local generation failed")
                record_provider_event("fail", provider="ollama", status="unavailable")
        record_provider_event("fail", provider="all", status="unavailable")
        raise GenerationUnavailable("Generación BI temporalmente no disponible.")
