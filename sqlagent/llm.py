"""Groq client for benchmark runs: disk cache, rate-limit handling, token and latency accounting.

Every response is cached under benchmarks/cache/llm/ keyed by (model, settings, prompts, run index),
so reruns are free and identical, and an interrupted run resumes where it stopped.
Free tier limits seen on 2026-12-09: 1,000 requests/day and 8,000 tokens/minute per model.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from collections import deque
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "benchmarks" / "cache" / "llm"
load_dotenv(ROOT / ".env")

MODEL = "openai/gpt-oss-120b"
SETTINGS = {"temperature": 0.0, "max_tokens": 2048, "reasoning_effort": "low"}
TPM_LIMIT = 7600                     # stay a little under the 8,000 tokens/minute limit

_window: dict[str, deque] = {}       # model -> deque[(timestamp, tokens)]
_client = None


class DailyLimitReached(RuntimeError):
    pass


def _get_client():
    global _client
    if _client is None:
        from groq import Groq
        _client = Groq(api_key=os.environ["GROQ_API_KEY"], max_retries=0, timeout=120)
    return _client


def _wait_for_budget(model: str, need: int) -> None:
    w = _window.setdefault(model, deque())
    while True:
        now = time.time()
        while w and now - w[0][0] > 60:
            w.popleft()
        used = sum(t for _, t in w)
        if used + need <= TPM_LIMIT or not w:
            return
        time.sleep(max(0.5, 60 - (now - w[0][0]) + 0.2))


def chat(system: str, user: str, run: int = 0, model: str = MODEL, **overrides) -> dict:
    """Returns {content, prompt_tokens, completion_tokens, latency_s, cached, error}."""
    settings = {**SETTINGS, **overrides}
    key = hashlib.sha256(json.dumps([model, settings, system, user, run]).encode()).hexdigest()
    path = CACHE / key[:2] / f"{key}.json"
    if path.exists():
        return {**json.loads(path.read_text(encoding="utf-8")), "cached": True}

    est_prompt = (len(system) + len(user)) // 3
    from groq import APIConnectionError, APIStatusError, RateLimitError
    patient = os.environ.get("BENCH_WAIT_ON_DAILY_LIMIT") == "1"
    attempt = 0
    while attempt < 10:
        _wait_for_budget(model, est_prompt + 600)
        t0 = time.time()
        try:
            r = _get_client().chat.completions.create(
                model=model, messages=[{"role": "system", "content": system},
                                       {"role": "user", "content": user}], **settings)
        except RateLimitError as e:
            msg = str(e)
            retry = e.response.headers.get("retry-after") if e.response is not None else None
            if "requests per day" in msg.lower() or "rpd" in msg.lower():
                if not patient:
                    raise DailyLimitReached(msg) from e
                # The daily allowance refills gradually (~1 request / 86 s): wait, don't count as a failure.
                time.sleep(float(retry) + 2 if retry else 90)
                continue
            time.sleep(float(retry) + 1 if retry else min(60, 5 * 2 ** attempt))
            attempt += 1
            continue
        except APIConnectionError:            # network drop or timeout: back off and retry
            time.sleep(5 * 2 ** min(attempt, 5))
            attempt += 1
            continue
        except APIStatusError as e:
            if e.status_code >= 500 and attempt < 5:
                time.sleep(5 * 2 ** attempt)
                attempt += 1
                continue
            out = {"content": "", "prompt_tokens": 0, "completion_tokens": 0,
                   "latency_s": round(time.time() - t0, 2), "error": f"{e.status_code}: {str(e)[:300]}"}
            return {**out, "cached": False}
        u = r.usage
        _window.setdefault(model, deque()).append((time.time(), u.total_tokens))
        out = {"content": (r.choices[0].message.content or "").strip(),
               "prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
               "latency_s": round(time.time() - t0, 2), "error": ""}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out), encoding="utf-8")
        return {**out, "cached": False}
    return {"content": "", "prompt_tokens": 0, "completion_tokens": 0, "latency_s": 0,
            "error": "rate limited: gave up after retries", "cached": False}
