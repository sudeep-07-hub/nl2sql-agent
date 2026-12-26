"""Ollama chat adapter: deterministic options, prompt-hash cache, token/latency stats."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .config import CACHE_DIR, MODEL, NUM_CTX, NUM_PREDICT, OLLAMA_URL, SEED, TEMPERATURE


@dataclass
class LLMResponse:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    cached: bool = False
    meta: dict = field(default_factory=dict)


class OllamaClient:
    def __init__(
        self,
        model: str = MODEL,
        url: str = OLLAMA_URL,
        cache_dir: Path = CACHE_DIR / "llm",
        temperature: float = TEMPERATURE,
        seed: int = SEED,
        num_ctx: int = NUM_CTX,
        num_predict: int = NUM_PREDICT,
        think: bool = True,
    ):
        self.model = model
        self.url = url.rstrip("/")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.temperature = temperature
        self.seed = seed
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.think = think

    # --- cache ---------------------------------------------------------
    def _cache_key(self, payload: dict) -> str:
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(blob).hexdigest()[:24]

    def _cache_read(self, key: str) -> LLMResponse | None:
        p = self.cache_dir / f"{key}.json"
        if not p.exists():
            return None
        d = json.loads(p.read_text())
        return LLMResponse(
            text=d["text"], model=d["model"], prompt_tokens=d["prompt_tokens"],
            completion_tokens=d["completion_tokens"], latency_ms=d["latency_ms"],
            cached=True, meta=d.get("meta", {}),
        )

    def _cache_write(self, key: str, r: LLMResponse) -> None:
        p = self.cache_dir / f"{key}.json"
        p.write_text(json.dumps({
            "text": r.text, "model": r.model, "prompt_tokens": r.prompt_tokens,
            "completion_tokens": r.completion_tokens, "latency_ms": r.latency_ms,
            "meta": r.meta,
        }, ensure_ascii=False, indent=1))

    # --- api -----------------------------------------------------------
    def chat(self, messages: list[dict], **overrides) -> LLMResponse:
        opts = {
            "temperature": overrides.get("temperature", self.temperature),
            "seed": overrides.get("seed", self.seed),
            "num_ctx": overrides.get("num_ctx", self.num_ctx),
            "num_predict": overrides.get("num_predict", self.num_predict),
        }
        think = overrides.get("think", self.think)
        payload = {
            "model": self.model, "messages": messages, "stream": False,
            "think": think, "options": opts, "keep_alive": "30m",
        }
        key = self._cache_key(payload)
        if overrides.get("use_cache", True):
            hit = self._cache_read(key)
            if hit is not None:
                return hit

        body = json.dumps(payload).encode()
        req = urllib.request.Request(
            f"{self.url}/api/chat", data=body,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Ollama HTTP {e.code}: {e.read()[:400]!r}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"Ollama unreachable at {self.url}: {e}") from e
        wall_ms = (time.perf_counter() - t0) * 1000

        msg = data.get("message") or {}
        r = LLMResponse(
            text=(msg.get("content") or "").strip(),
            model=data.get("model", self.model),
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            latency_ms=round(wall_ms, 1),
            meta={
                "done_reason": data.get("done_reason"),
                "total_duration_ms": round((data.get("total_duration") or 0) / 1e6, 1),
                "options": opts,
                "think": think,
                # qwen3:4b reasoning text: when think=True it arrives here, not in content.
                # (With think=False this Ollama build leaks it into content instead.)
                "reasoning": (msg.get("thinking") or "").strip(),
            },
        )
        if overrides.get("use_cache", True):
            self._cache_write(key, r)
        return r

    # --- health --------------------------------------------------------
    def tags(self) -> list[str]:
        with urllib.request.urlopen(f"{self.url}/api/tags", timeout=10) as resp:
            data = json.loads(resp.read())
        return [m["name"] for m in data.get("models", [])]
