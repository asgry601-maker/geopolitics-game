# -*- coding: utf-8 -*-
"""Server-side provider adapters for the game's informational AI workflows.

Uses only Python's standard library and keeps credentials out of browser code,
logs and workflow diagnostics. No provider is allowed to mutate game state.
Python 3.8 compatible.
"""
from __future__ import unicode_literals

import json
import os
import time
import socket
import threading
from urllib import request as urlrequest
from urllib import error as urlerror

import ai_manager
import provider_resilience

_MAX_RESPONSE_BYTES = 65536
_DEFAULT_TIMEOUT = 45

_PROVIDER_CONFIG = {
    "openai": {
        "key_env": "OPENAI_API_KEY",
        "model_env": "OPENAI_MODEL",
        "default_model": "gpt-6.2-astra",
        "url": "https://api.openai.com/v1/responses",
    },
    "gemini": {
        "key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-3.8-flash",
        "url_template": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
    },
    "deepseek": {
        "key_env": "DEEPSEEK_API_KEY",
        "model_env": "DEEPSEEK_MODEL",
        "default_model": "deepseek-flash",
        "url": "https://api.deepseek.com/chat/completions",
    },
}


class ProviderCallError(Exception):
    """Safe, bounded provider error without request or credential contents."""

    def __init__(self, code, retryable=False):
        Exception.__init__(self, str(code))
        self.code = str(code)[:100]
        self.retryable = bool(retryable)


def _local_credentials(provider):
    """Read the optional local credential file; never expose it in metadata."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_key.local")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, TypeError):
        return None, None
    if not isinstance(data, dict) or data.get("provider") != str(provider):
        return None, None
    key = data.get("key")
    model = data.get("model")
    if not isinstance(key, str) or not key.strip():
        key = None
    if not isinstance(model, str) or not model.strip() or len(model.strip()) > 120:
        model = None
    return (key.strip() if key else None), (model.strip() if model else None)


def _provider_credentials(provider):
    """Resolve environment credentials first, then the matching local file."""
    config = _PROVIDER_CONFIG.get(str(provider))
    if config is None:
        raise ProviderCallError("unknown_provider")
    local_key, local_model = _local_credentials(provider)
    key = os.environ.get(config["key_env"], "").strip() or local_key
    model = os.environ.get(config["model_env"], "").strip() or local_model
    return key, model or config["default_model"]


def provider_configuration(provider):
    """Return non-secret configuration metadata for one provider."""
    config = _PROVIDER_CONFIG.get(str(provider))
    if config is None:
        return None
    key, model = _provider_credentials(provider)
    return {
        "provider": str(provider),
        "configured": bool(key),
        "model_configured": bool(model),
        "model": model,
        "credential_env": config["key_env"],
        "model_env": config["model_env"],
        "credential_source": (
            "environment" if os.environ.get(config["key_env"], "").strip()
            else ("local_file" if _local_credentials(provider)[0] else "none")
        ),
    }


def _prompt_parts(request_payload):
    if not isinstance(request_payload, dict):
        raise ProviderCallError("invalid_request_envelope")
    if request_payload.get("scope") != "game_only":
        raise ProviderCallError("invalid_request_scope")
    prompt = request_payload.get("prompt")
    if not isinstance(prompt, dict):
        raise ProviderCallError("prompt_missing")
    messages = prompt.get("messages")
    if not isinstance(messages, list) or len(messages) != 2:
        raise ProviderCallError("invalid_prompt_messages")
    if (not isinstance(messages[0], dict) or not isinstance(messages[1], dict)
            or messages[0].get("role") != "system"
            or messages[1].get("role") != "user"):
        raise ProviderCallError("invalid_prompt_roles")
    system_text = messages[0].get("content")
    user_text = messages[1].get("content")
    if not isinstance(system_text, str) or not isinstance(user_text, str):
        raise ProviderCallError("invalid_prompt_content")
    if len(system_text) > 12000 or len(user_text) > 20000:
        raise ProviderCallError("prompt_too_large")
    return system_text, user_text


def build_provider_http_request(provider, request_payload):
    """Build provider-specific HTTP request; never returns or logs credentials."""
    provider = str(provider)
    config = _PROVIDER_CONFIG.get(provider)
    if config is None:
        raise ProviderCallError("unknown_provider")
    api_key, model = _provider_credentials(provider)
    if not api_key:
        raise ProviderCallError("api_key_not_configured")
    if not model or len(model) > 120:
        raise ProviderCallError("model_not_configured")

    system_text, user_text = _prompt_parts(request_payload)
    headers = {"Content-Type": "application/json"}
    if provider == "openai":
        url = config["url"]
        headers["Authorization"] = "Bearer " + api_key
        body = {
            "model": model,
            "instructions": system_text,
            "input": user_text,
            "text": {"format": {"type": "json_object"}},
            "max_output_tokens": 2048,
        }
    elif provider == "gemini":
        url = config["url_template"].format(model=model)
        headers["x-goog-api-key"] = api_key
        body = {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "maxOutputTokens": 2048,
            },
        }
    else:
        url = config["url"]
        headers["Authorization"] = "Bearer " + api_key
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_text},
                {"role": "user", "content": user_text},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 2048,
            "stream": False,
            "safety_check": {"level": "high"},
        }

    encoded = json.dumps(
        body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > 32768:
        raise ProviderCallError("request_too_large")
    return url, headers, encoded


def _extract_openai_text(data):
    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct
    output = data.get("output")
    if isinstance(output, list):
        pieces = []
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            for part in item.get("content", []):
                if isinstance(part, dict) and part.get("type") in (
                        "output_text", "text"):
                    value = part.get("text")
                    if isinstance(value, str):
                        pieces.append(value)
        if pieces:
            return "".join(pieces)
    raise ProviderCallError("provider_response_text_missing")


def _extract_gemini_text(data):
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ProviderCallError("provider_response_candidates_missing")
    candidate = candidates[0]
    if not isinstance(candidate, dict):
        raise ProviderCallError("provider_response_invalid")
    content = candidate.get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else []
    pieces = [part.get("text") for part in parts
              if isinstance(part, dict) and isinstance(part.get("text"), str)]
    if not pieces:
        raise ProviderCallError("provider_response_text_missing")
    return "".join(pieces)


def _extract_deepseek_text(data):
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderCallError("provider_response_choices_missing")
    message = choices[0].get("message", {})
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ProviderCallError("provider_response_text_missing")
    return text


def extract_provider_payload(provider, response_data):
    """Extract strict JSON object from a provider response."""
    if not isinstance(response_data, dict):
        raise ProviderCallError("provider_response_invalid")
    provider = str(provider)
    if provider == "openai":
        output_text = _extract_openai_text(response_data)
    elif provider == "gemini":
        output_text = _extract_gemini_text(response_data)
    elif provider == "deepseek":
        output_text = _extract_deepseek_text(response_data)
    else:
        raise ProviderCallError("unknown_provider")
    try:
        payload = json.loads(output_text)
    except (TypeError, ValueError):
        raise ProviderCallError("provider_output_not_json")
    if not isinstance(payload, dict):
        raise ProviderCallError("provider_output_must_be_object")
    return payload


def _http_post(url, headers, encoded_body, timeout=_DEFAULT_TIMEOUT):
    req = urlrequest.Request(url, data=encoded_body, headers=headers, method="POST")
    try:
        response = urlrequest.urlopen(req, timeout=timeout)
        try:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
            status = getattr(response, "status", 200)
        finally:
            response.close()
    except urlerror.HTTPError as exc:
        status = int(getattr(exc, "code", 0) or 0)
        retryable = status in (408, 409, 425, 429) or status >= 500
        raise ProviderCallError("http_status_%s" % status, retryable)
    except urlerror.URLError:
        raise ProviderCallError("network_unavailable", True)
    except socket.timeout:
        raise ProviderCallError("network_timeout", True)
    except (OSError, ValueError):
        raise ProviderCallError("network_error", True)
    if status < 200 or status >= 300:
        retryable = status in (408, 409, 425, 429) or status >= 500
        raise ProviderCallError("http_status_%s" % status, retryable)
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise ProviderCallError("provider_response_too_large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProviderCallError("provider_response_not_json")
    if not isinstance(data, dict):
        raise ProviderCallError("provider_response_invalid")
    if data.get("error"):
        raise ProviderCallError("provider_reported_error")
    return data


def call_provider(provider, request_payload, transport=None, timeout=_DEFAULT_TIMEOUT):
    """Call one provider and return its validated-shape JSON object.

    transport is injectable for offline tests. The default transport is HTTPS.
    """
    url, headers, encoded = build_provider_http_request(provider, request_payload)
    started = time.time()
    sender = transport or _http_post
    try:
        data = sender(url, headers, encoded, timeout)
        payload = extract_provider_payload(provider, data)
    except ProviderCallError:
        raise
    except Exception:
        raise ProviderCallError("provider_transport_error", True)
    latency_ms = int((time.time() - started) * 1000)
    return payload, latency_ms


def test_provider_connection(provider, transport=None, timeout=15):
    """Perform one explicit, minimal connection check; return no provider text."""
    provider = str(provider)
    config = provider_configuration(provider)
    if not config or not config.get("configured"):
        raise ProviderCallError("api_key_not_configured")
    request_payload = {
        "scope": "game_only",
        "prompt": {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "This is a connection check for an in-game informational AI. "
                        "Do not provide real-world advice. Return only the JSON object "
                        "{\"ok\":true,\"message\":\"connected\"}."
                    ),
                },
                {
                    "role": "user",
                    "content": "{\"task\":\"provider_connection_test\","
                               "\"scope\":\"game_only\"}",
                },
            ],
        },
    }
    try:
        payload, latency_ms = call_provider(
            provider, request_payload, transport=transport, timeout=timeout)
        if payload.get("ok") is not True:
            raise ProviderCallError("connection_test_invalid_response")
    except ProviderCallError as exc:
        ai_manager.report_provider_failure(provider, exc.code, exc.retryable)
        raise
    ai_manager.report_provider_success(provider, latency_ms)
    return {"ok": True, "provider": provider, "latency_ms": latency_ms}


def process_pending(provider, limit=5, transport=None):
    """Process queued workflows for one provider; isolate failures per request."""
    provider = str(provider)
    if provider not in _PROVIDER_CONFIG:
        return {"processed": 0, "failed": 0, "items": []}
    try:
        count = max(1, min(int(limit), 10))
    except (TypeError, ValueError):
        count = 5

    allowed, circuit_reason = provider_resilience.allow_request(provider)
    if not allowed:
        return {"processed": 0, "failed": 0, "deferred": 0,
                "circuit": circuit_reason, "items": []}

    # Process one item per cycle: if it fails and opens the circuit, no other
    # already-received messages are stranded in the mailbox as unacknowledged.
    messages = ai_manager.poll_messages(provider, 1)
    result = {"processed": 0, "failed": 0, "deferred": 0, "items": []}
    for message in messages:
        envelope = message.get("content", {})
        request_id = envelope.get("request_id") if isinstance(envelope, dict) else None
        request_payload = envelope.get("request") if isinstance(envelope, dict) else None
        correlation_id = message.get("correlation_id")
        role = message.get("recipient_role")

        if not request_id or not correlation_id:
            ai_manager.acknowledge_message(provider, message.get("id"), "rejected")
            result["failed"] += 1
            result["items"].append({"status": "rejected", "reason": "invalid_queue_envelope"})
            continue

        started, reason = ai_manager.mark_workflow_processing(provider, request_id)
        if not started:
            ai_manager.acknowledge_message(provider, message.get("id"), "rejected")
            result["failed"] += 1
            result["items"].append({"request_id": request_id, "status": "rejected",
                                    "reason": reason})
            continue

        try:
            payload, latency = call_provider(
                provider, request_payload, transport=transport)
            import ai_response_gateway
            accepted, staged = ai_response_gateway.receive_provider_response(
                provider, role, request_id, correlation_id, payload)
            if not accepted:
                ai_manager.report_provider_failure(provider, "response_validation_failed", False)
                ai_manager.acknowledge_message(provider, message.get("id"), "rejected")
                result["failed"] += 1
                result["items"].append({"request_id": request_id,
                                        "status": "rejected",
                                        "reason": str(staged)[:100]})
                continue
            provider_resilience.record_success(provider)
            ai_manager.report_provider_success(provider, latency)
            ai_manager.acknowledge_message(provider, message.get("id"), "processed")
            result["processed"] += 1
            result["items"].append({"request_id": request_id,
                                    "status": "staged",
                                    "stage_id": staged.get("stage_id")})
        except ProviderCallError as exc:
            provider_resilience.record_failure(provider, exc.code)
            ai_manager.report_provider_failure(provider, exc.code, exc.retryable)
            ai_manager.fail_workflow_request(
                provider, request_id, exc.code, retryable=exc.retryable)
            current_request = ai_manager.get_workflow_request(request_id)
            retry_was_queued = bool(
                exc.retryable and current_request
                and current_request.get("status") == "queued")
            if not retry_was_queued:
                ai_manager.acknowledge_message(
                    provider, message.get("id"), "rejected")
            result["failed"] += 1
            result["items"].append({"request_id": request_id,
                                    "status": "retry_queued" if retry_was_queued else "failed",
                                    "reason": exc.code})
        except Exception:
            ai_manager.report_provider_failure(provider, "adapter_internal_error", False)
            ai_manager.fail_workflow_request(
                provider, request_id, "adapter_internal_error", retryable=False)
            ai_manager.acknowledge_message(provider, message.get("id"), "rejected")
            result["failed"] += 1
            result["items"].append({"request_id": request_id,
                                    "status": "failed",
                                    "reason": "adapter_internal_error"})
    return result


def process_all_pending(limit_per_provider=5, transport=None):
    """Process each provider independently; one provider failure never blocks others."""
    return dict((provider, process_pending(provider, limit_per_provider, transport))
                for provider in ("openai", "gemini", "deepseek"))


_WORKER_LOCK = threading.RLock()
_WORKER_THREADS = {}
_WORKER_STOP = threading.Event()


def _provider_worker(provider, poll_interval):
    """Independent daemon worker; failures in one provider do not stop others."""
    while not _WORKER_STOP.is_set():
        try:
            process_pending(provider, limit=2)
        except Exception:
            ai_manager.report_provider_failure(
                provider, "worker_internal_error", True)
        _WORKER_STOP.wait(poll_interval)


def start_workers(poll_interval=1.0):
    """Start one isolated worker for each provider with a local API key."""
    try:
        interval = max(0.25, min(float(poll_interval), 10.0))
    except (TypeError, ValueError):
        interval = 1.0
    started = []
    with _WORKER_LOCK:
        for provider in ("openai", "gemini", "deepseek"):
            existing = _WORKER_THREADS.get(provider)
            configured = bool(provider_configuration(provider).get("configured"))
            ai_manager.set_provider_configured(provider, configured)
            if existing is not None and existing.is_alive():
                continue
            if not configured:
                continue
            thread = threading.Thread(
                target=_provider_worker,
                args=(provider, interval),
                name="ai-provider-" + provider,
            )
            thread.daemon = True
            _WORKER_THREADS[provider] = thread
            thread.start()
            started.append(provider)
    return started


def worker_status():
    """Return worker names and liveness only; no credentials or prompt data."""
    with _WORKER_LOCK:
        return dict((name, bool(thread.is_alive()))
                    for name, thread in _WORKER_THREADS.items())
