"""Loopback-only OpenAI-compatible streaming client for Basalt and Ollama."""

from __future__ import annotations

import http.client
import ipaddress
import json
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any


def validate_loopback_url(url: str) -> urllib.parse.ParseResult:
    """Ensure endpoint URL targets loopback only (127.0.0.1, localhost, ::1)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme {parsed.scheme!r}; expected http or https")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"Missing host in URL {url!r}")
    if host == "localhost":
        return parsed
    try:
        addr = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(f"Refusing non-loopback host {host!r}; loopback only") from exc
    if not addr.is_loopback:
        raise ValueError(f"Refusing non-loopback IP {host!r}; loopback only")
    return parsed


@dataclass
class CompletionMetrics:
    ok: bool
    status_code: int
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    ttft_ms: float | None = None
    total_ms: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prefill_tok_s: float | None = None
    decode_tok_s: float | None = None
    effective_tok_s: float | None = None
    usage_estimated: bool = False
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(chunk["text"] for chunk in content
                       if isinstance(chunk, dict) and chunk.get("type") == "text"
                       and isinstance(chunk.get("text"), str))
    return ""


def _merge_tool_call_delta(acc: dict[int, dict[str, Any]], delta_calls: list[dict[str, Any]]) -> None:
    for item in delta_calls:
        idx = int(item.get("index", 0))
        entry = acc.setdefault(
            idx,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if item.get("id"):
            entry["id"] = str(item["id"])
        if item.get("type"):
            entry["type"] = str(item["type"])
        fn = item.get("function") or {}
        if fn.get("name"):
            entry["function"]["name"] += str(fn["name"])
        if fn.get("arguments") is not None:
            entry["function"]["arguments"] += str(fn["arguments"])


def _compute_rates(
    prompt_tokens: int,
    completion_tokens: int,
    ttft_ms: float | None,
    total_ms: float,
    server_timings: dict[str, Any] | None = None,
) -> tuple[float | None, float | None, float | None]:
    prefill_tok_s: float | None = None
    decode_tok_s: float | None = None
    effective_tok_s: float | None = None

    if server_timings:
        if isinstance(server_timings.get("prompt_per_second"), (int, float)):
            prefill_tok_s = float(server_timings["prompt_per_second"])
        if isinstance(server_timings.get("predicted_per_second"), (int, float)):
            decode_tok_s = float(server_timings["predicted_per_second"])

    if prefill_tok_s is None and ttft_ms is not None and ttft_ms > 0 and prompt_tokens > 0:
        prefill_tok_s = prompt_tokens / (ttft_ms / 1000.0)

    if decode_tok_s is None and ttft_ms is not None and completion_tokens > 0:
        decode_ms = total_ms - ttft_ms
        if decode_ms > 0:
            decode_tok_s = completion_tokens / (decode_ms / 1000.0)
        elif total_ms > 0:
            decode_tok_s = completion_tokens / (total_ms / 1000.0)

    if total_ms > 0 and completion_tokens > 0:
        effective_tok_s = completion_tokens / (total_ms / 1000.0)

    return prefill_tok_s, decode_tok_s, effective_tok_s


def stream_chat_completion(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.0,
    max_tokens: int = 256,
    tools: list[dict[str, Any]] | None = None,
    api_key: str = "local",
    timeout_sec: float = 180.0,
    extra_body: dict[str, Any] | None = None,
) -> CompletionMetrics:
    """Send a streaming OpenAI chat/completions request to a loopback endpoint."""
    validate_loopback_url(base_url)
    return _stream_chat_completion(base_url, model, messages, temperature=temperature,
                                   max_tokens=max_tokens, tools=tools, api_key=api_key,
                                   timeout_sec=timeout_sec, extra_body=extra_body)


def _stream_chat_completion(base_url, model, messages, *, temperature=0.0, max_tokens=256,
                            tools=None, api_key="local", timeout_sec=180.0, extra_body=None):
    parsed = urllib.parse.urlparse(base_url)
    endpoint = parsed.path.rstrip("/") + "/chat/completions"

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "seed": 0,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    if extra_body:
        payload.update(extra_body)

    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Authorization": f"Bearer {api_key}",
    }

    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout_sec)

    t0 = time.perf_counter()
    first_token_t: float | None = None
    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}

    try:
        conn.request("POST", endpoint, body=body, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        content_type = (resp.getheader("Content-Type") or "").lower()

        if status != 200:
            err_body = resp.read().decode("utf-8", errors="replace")[:500]
            total_ms = (time.perf_counter() - t0) * 1000.0
            return CompletionMetrics(
                ok=False,
                status_code=status,
                total_ms=total_ms,
                error=f"HTTP {status}: {err_body}",
            )

        if "text/event-stream" in content_type:
            saw_done = False
            saw_finish_reason = False
            while True:
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    saw_done = True
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk.get("usage"), dict):
                    usage = chunk["usage"]
                if isinstance(chunk.get("timings"), dict):
                    timings = chunk["timings"]
                choices = chunk.get("choices") or []
                if choices:
                    if choices[0].get("finish_reason") is not None:
                        saw_finish_reason = True
                    delta = choices[0].get("delta") or {}
                    text_piece = _content_text(delta.get("content"))
                    if text_piece:
                        if first_token_t is None:
                            first_token_t = time.perf_counter()
                        content_parts.append(text_piece)
                    delta_tools = delta.get("tool_calls")
                    if delta_tools:
                        if first_token_t is None:
                            first_token_t = time.perf_counter()
                        _merge_tool_call_delta(tool_acc, delta_tools)
            if not saw_done and not saw_finish_reason:
                total_ms = (time.perf_counter() - t0) * 1000.0
                return CompletionMetrics(
                    ok=False,
                    status_code=status,
                    total_ms=round(total_ms, 3),
                    error="truncated SSE stream: closed before [DONE] or finish_reason",
                    usage=usage,
                )
        else:
            raw = resp.read().decode("utf-8", errors="replace")
            first_token_t = time.perf_counter()
            data = json.loads(raw)
            if isinstance(data.get("usage"), dict):
                usage = data["usage"]
            if isinstance(data.get("timings"), dict):
                timings = data["timings"]
            choices = data.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                content_parts.append(_content_text(msg.get("content")))
                for idx, tc in enumerate(msg.get("tool_calls") or []):
                    tool_acc[idx] = tc

        t_end = time.perf_counter()
        total_ms = (t_end - t0) * 1000.0
        ttft_ms = ((first_token_t - t0) * 1000.0) if first_token_t is not None else total_ms

        content = "".join(content_parts)
        tool_calls = [tool_acc[i] for i in sorted(tool_acc.keys())]

        usage_estimated = False
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        if prompt_tokens <= 0:
            usage_estimated = True
            prompt_text = "\n".join(str(m.get("content", "")) for m in messages)
            prompt_tokens = _estimate_tokens(prompt_text)
        if completion_tokens <= 0:
            usage_estimated = True
            tool_text = json.dumps(tool_calls) if tool_calls else ""
            completion_tokens = _estimate_tokens(content + tool_text)

        prefill_tok_s, decode_tok_s, effective_tok_s = _compute_rates(
            prompt_tokens, completion_tokens, ttft_ms, total_ms, timings
        )
        return CompletionMetrics(
            ok=True,
            status_code=status,
            content=content,
            tool_calls=tool_calls,
            ttft_ms=round(ttft_ms, 3),
            total_ms=round(total_ms, 3),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            prefill_tok_s=round(prefill_tok_s, 3) if prefill_tok_s is not None else None,
            decode_tok_s=round(decode_tok_s, 3) if decode_tok_s is not None else None,
            effective_tok_s=round(effective_tok_s, 3) if effective_tok_s is not None else None,
            usage_estimated=usage_estimated,
            usage=usage,
        )
    except Exception as exc:
        total_ms = (time.perf_counter() - t0) * 1000.0
        return CompletionMetrics(
            ok=False,
            status_code=0,
            total_ms=round(total_ms, 3),
            error=str(exc),
            usage=usage,
        )
    finally:
        conn.close()


def check_endpoint_health(base_url: str, backend: str, timeout_sec: float = 5.0,
                          expected_model: str | None = None) -> dict[str, Any]:
    """Probe the backend on loopback without redirects or proxies."""
    parsed = validate_loopback_url(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    health_path = {"basalt": "/health", "strata": "/v1/models"}.get(backend, "/api/tags")
    url = f"{parsed.scheme}://{parsed.netloc}{health_path}"
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout_sec)
    try:
        conn.request("GET", health_path)
        resp = conn.getresponse()
        body = resp.read(2**20).decode("utf-8", errors="replace")
        ok = resp.status == 200
        if ok and backend == "strata":
            data = json.loads(body)["data"]
            ok = (isinstance(data, list) and len(data) == 1 and expected_model is not None
                  and isinstance(data[0], dict) and data[0].get("id") == expected_model)
        return {"ok": ok, "status_code": resp.status, "url": url, "body": body[:300]}
    except Exception as exc:
        return {"ok": False, "status_code": 0, "url": url, "error": str(exc)}
    finally:
        conn.close()
