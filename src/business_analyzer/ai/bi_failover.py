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

    def _local_reply(self, prompt: list[dict[str, str]], timeout: float) -> str:
        # Do not forward Groq credentials, follow redirects or use a proxy.
        with httpx.Client(trust_env=False, follow_redirects=False) as session:
            response = session.post(
                "http://127.0.0.1:11434/api/chat",
                json={
                    "model": self.local,
                    "messages": prompt,
                    "stream": False,
                    "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 512},
                },
                timeout=httpx.Timeout(timeout, connect=1),
            )
            response.raise_for_status()
            data = response.json()
            if data.get("done") and data.get("done_reason") == "stop":
                return str(data["message"]["content"] or "").strip()
        return ""

    def generate(self, prompt: list[dict[str, str]], temperature: float) -> str:
        deadline = time.monotonic() + 46
        for model in self.models:
            with self._lock:
                if self._retry_at.get(model, 0) > time.monotonic():
                    continue
            try:
                result = self.client.chat.completions.create(
                    model=model, messages=prompt, temperature=temperature, timeout=12
                )
            except APIConnectionError:
                logger.warning("BI Groq connection failure")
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
            if result.choices:
                choice = result.choices[0]
                if choice.finish_reason == "content_filter" or getattr(
                    choice.message, "refusal", None
                ):
                    raise GenerationUnavailable("Groq rechazó la solicitud.")
                if (
                    choice.finish_reason == "stop"
                    and (choice.message.content or "").strip()
                ):
                    logger.info("BI generation provider=groq model=%s", model)
                    return str(choice.message.content)
            logger.warning("BI incomplete completion model=%s", model)

        remaining = deadline - time.monotonic()
        if self.local and remaining > 1:
            try:
                reply = self._local_reply(prompt, remaining)
                if reply:
                    logger.info("BI generation provider=ollama model=%s", self.local)
                    return reply
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                logger.warning("BI local generation failed")
        raise GenerationUnavailable("Generación BI temporalmente no disponible.")
