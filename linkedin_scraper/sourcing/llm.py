"""Chat Completions client for the sourcing agent: an Azure OpenAI deployment, or OpenAI gpt-5.4."""

import json
import logging
import os
import re
from typing import Any, Dict, Optional
from urllib.parse import quote

import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

MODEL = "gpt-5.4"
OPENAI_BASE_URL = "https://api.openai.com/v1"
AZURE_API_VERSION = "2025-01-01-preview"


class LLMError(Exception):
    """Raised when the model call fails or returns unusable output."""


class LLMClient:
    """
    Chat Completions client. Every AI task uses the one model configured here.

    Configure through .env (Azure OpenAI wins when its key is set):
        AZURE_OPENAI_API_KEY, AZURE_OPENAI_ENDPOINT, DEPLOYMENT_NAME, AZURE_API_VERSION (optional)
        LLM_API_KEY   OpenAI API key; uses gpt-5.4
    """

    # Scoring sends the whole candidate list in one call, so allow a long reply.
    def __init__(self, url: str, api_key: str, model: str, azure: bool = False, timeout: int = 300):
        self.url = url
        self.model = model
        self.azure = azure
        self._api_key = api_key
        self.timeout = timeout

    @classmethod
    def openai(cls, api_key: str) -> "LLMClient":
        return cls(f"{OPENAI_BASE_URL}/chat/completions", api_key, MODEL)

    @classmethod
    def azure_openai(
        cls, api_key: str, endpoint: str, deployment: str, api_version: str = AZURE_API_VERSION
    ) -> "LLMClient":
        url = (
            f"{endpoint.rstrip('/')}/openai/deployments/{quote(deployment, safe='')}/chat/completions"
            f"?api-version={quote(api_version, safe='')}"
        )
        return cls(url, api_key, deployment, azure=True)

    @classmethod
    def from_env(cls) -> Optional["LLMClient"]:
        """Azure OpenAI client, OpenAI client, or None when no key is configured."""
        load_dotenv()
        azure_key = os.getenv("AZURE_OPENAI_API_KEY")
        if azure_key:
            endpoint, deployment = os.getenv("AZURE_OPENAI_ENDPOINT"), os.getenv("DEPLOYMENT_NAME")
            if not endpoint or not deployment:
                logger.warning("Set AZURE_OPENAI_ENDPOINT and DEPLOYMENT_NAME with AZURE_OPENAI_API_KEY in .env")
                return None
            return cls.azure_openai(azure_key, endpoint, deployment, os.getenv("AZURE_API_VERSION") or AZURE_API_VERSION)
        api_key = os.getenv("LLM_API_KEY")
        return cls.openai(api_key) if api_key else None

    @property
    def provider(self) -> str:
        return "Azure OpenAI" if self.azure else "OpenAI"

    def __repr__(self) -> str:
        return f"<LLMClient {self.model} via {self.provider}>"

    def _headers(self) -> Dict[str, str]:
        if self.azure:
            return {"Content-Type": "application/json", "api-key": self._api_key}
        return {"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"}

    def chat(self, system: str, user: str, json_mode: bool = False, reasoning_effort: Optional[str] = None,
             *, response_schema: Optional[Dict[str, Any]] = None) -> str:
        """Send one system + user message and return the reply text."""
        # No temperature: GPT-5 reasoning deployments only accept the default.
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": response_schema["title"], "schema": response_schema, "strict": True},
            }
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        try:
            response = requests.post(self.url, headers=self._headers(), json=payload, timeout=self.timeout)
            if response.status_code == 400 and (response_schema is not None or json_mode or reasoning_effort):
                # Some models/API versions reject response_format or reasoning_effort; retry without them.
                payload.pop("response_format", None)
                payload.pop("reasoning_effort", None)
                if response_schema is not None:
                    logger.info("%s rejected structured-output options; retrying with the schema in the prompt.",
                                self.provider)
                    payload["messages"][0]["content"] = (
                        f"{system}\nReturn only a JSON object matching this schema:\n{json.dumps(response_schema)}"
                    )
                response = requests.post(self.url, headers=self._headers(), json=payload, timeout=self.timeout)
            if response.status_code >= 400:
                raise LLMError(f"{self.provider} returned HTTP {response.status_code}: {response.text[:300]}")
            return response.json()["choices"][0]["message"]["content"] or ""
        except (requests.RequestException, KeyError, IndexError, TypeError, ValueError) as e:
            raise LLMError(f"LLM request failed: {e}") from e

    def chat_json(self, system: str, user: str, reasoning_effort: Optional[str] = None) -> Dict[str, Any]:
        """Like chat(), but parses the reply as a JSON object."""
        return parse_json_object(self.chat(system, user, json_mode=True, reasoning_effort=reasoning_effort))


def parse_json_object(text: str) -> Dict[str, Any]:
    """Parse the JSON object in a model reply (tolerates ```json fences and surrounding text)."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise LLMError("Model reply did not contain a JSON object")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError as e:
        raise LLMError(f"Model reply was not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise LLMError("Model reply JSON was not an object")
    return data
