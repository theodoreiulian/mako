"""Decision-model client: Jev (TypeSafe) or Gemini Decision 1.

Both take a `state` plus named typed questions (noul = yes/no probability,
choice, score) and return calibrated probabilities with zero output tokens.
Answers are normalised to the same shape whichever provider is used.
"""

from __future__ import annotations

import json

from .. import storage
from ..config import price_for
from ..net import Fetcher

JEV_URL = "https://api.typesafe.ai/v1/systemone"
GEMINI_DECISION_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


def noul(instructions: str) -> dict:
    return {"type": "noul", "instructions": instructions}


def choice(instructions: str, criteria: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def score(instructions: str, levels: list[str]) -> dict:
    return {"type": "score", "instructions": instructions, "criteria": levels}


class Decision:
    def __init__(self, fetcher: Fetcher, provider: str, key: str, model: str, scan_id: int | None = None):
        self.f = fetcher
        self.provider = provider  # "jev" | "gemini"
        self.key = key
        self.model = model if provider == "jev" else "gemini-decision-1"
        self.scan_id = scan_id
        self.spent_usd = 0.0
        self.calls = 0

    @property
    def label(self) -> str:
        return "Jev" if self.provider == "jev" else "Gemini Decision 1"

    async def ask(self, state, questions: dict) -> dict:
        if self.provider == "jev":
            body = {"model": self.model, "state": state, "questions": questions}
            data = await self.f.post_json(
                JEV_URL, body, headers={"Authorization": f"Bearer {self.key}"}, retries=3, timeout=60
            )
            usage = data.get("usage") or {}
            tokens = int(usage.get("input_tokens") or 0)
        else:
            text = state if isinstance(state, str) else json.dumps(state, ensure_ascii=False)
            body = {"model": self.model, "input": [{"type": "text", "text": text}], "questions": questions}
            data = await self.f.post_json(
                GEMINI_DECISION_URL, body, headers={"x-goog-api-key": self.key}, retries=3, timeout=60
            )
            usage = data.get("usage") or {}
            tokens = int(usage.get("total_input_tokens") or usage.get("input_tokens") or 0)
        cost = tokens / 1e6 * price_for("jev" if self.provider == "jev" else "gemini-decision-1")[0]
        storage.log_usage(self.provider if self.provider == "jev" else "gemini", self.model, tokens, 0, 0, cost, self.scan_id)
        self.spent_usd += cost
        self.calls += 1
        out = {}
        for name, a in (data.get("answers") or {}).items():
            t = a.get("type")
            if t == "noul":
                out[name] = {"p": float(a.get("noul", 0.5))}
            elif t == "choice":
                out[name] = {"choice": a.get("choice"), "probabilities": a.get("probabilities") or {},
                             "confidence": a.get("confidence")}
            elif t == "score":
                probs = a.get("probabilities") or {}
                out[name] = {"score": float(a.get("score", 0)), "probabilities": probs,
                             "confidence": a.get("confidence"), "levels": len(probs) or None}
        return out
