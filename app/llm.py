"""Client OpenRouter (API compatible OpenAI) + parsing JSON robuste."""
from __future__ import annotations

import json
import re
from typing import Any

from openai import OpenAI

from .config import OPENROUTER_API_KEY

_client: OpenAI | None = None


def client() -> OpenAI:
    global _client
    if _client is None:
        if not OPENROUTER_API_KEY:
            raise RuntimeError("OPENROUTER_API_KEY manquante dans .env")
        _client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=OPENROUTER_API_KEY,
            default_headers={"HTTP-Referer": "https://jobs.resolvae.ch", "X-Title": "Job Radar"},
            timeout=180,
            max_retries=2,
        )
    return _client


_supported: dict[str, set[str]] = {}


def supported_params(model: str) -> set[str]:
    """Paramètres acceptés par le modèle (liste OpenRouter, mise en cache). Vide si la liste est indisponible."""
    if model not in _supported:
        try:
            import httpx
            data = httpx.get("https://openrouter.ai/api/v1/models", timeout=20).json()["data"]
            for m in data:
                _supported[m["id"]] = set(m.get("supported_parameters") or [])
        except Exception:  # noqa: BLE001
            pass
        _supported.setdefault(model, set())
    return _supported[model]


def chat(model: str, system: str, user: str, temperature: float = 0.2, max_tokens: int = 4000, reasoning: str = "medium") -> str:
    params = supported_params(model)
    kwargs: dict[str, Any] = {}
    # GPT-5.x refuse `temperature` ; Claude / Gemini l'acceptent. Sans info (liste indisponible), on ne l'envoie qu'aux modèles Anthropic.
    if "temperature" in params or (not params and model.startswith("anthropic/")):
        kwargs["temperature"] = temperature
    # Modèles à raisonnement (GPT-5.x, Gemini 3.x) : les tokens de réflexion comptent dans max_tokens → marge + effort borné.
    if "reasoning" in params or (not params and not model.startswith("anthropic/")):
        kwargs["extra_body"] = {"reasoning": {"effort": reasoning}}
        max_tokens += {"low": 3000, "medium": 6000}.get(reasoning, 8000)
    resp = client().chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        max_tokens=max_tokens,
        **kwargs,
    )
    choice = resp.choices[0]
    text = (choice.message.content or "").strip()
    if getattr(choice, "finish_reason", None) == "length":
        raise RuntimeError(f"Réponse tronquée par max_tokens={max_tokens} (modèle {model}) — augmenter la limite")
    if not text:
        raise RuntimeError(f"Réponse vide du modèle {model} (finish_reason={getattr(choice, 'finish_reason', None)})")
    return text


def parse_json(text: str) -> Any:
    """Extrait le premier objet JSON d'une réponse (tolère les ``` et le texte autour)."""
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        chunk = text[start : end + 1]
        try:
            return json.loads(chunk)
        except json.JSONDecodeError:
            # Tolérance : virgule finale avant } ou ] (fréquent avec les petits modèles)
            return json.loads(re.sub(r",\s*([}\]])", r"\1", chunk))
    raise ValueError(f"Réponse non JSON : {text[:200]}")


def chat_json(model: str, system: str, user: str, temperature: float = 0.1, max_tokens: int = 2000) -> Any:
    text = chat(model, system + "\n\nRéponds UNIQUEMENT avec un objet JSON valide, sans commentaire.", user, temperature, max_tokens, reasoning="low")
    return parse_json(text)


def credits_remaining() -> float | None:
    """Crédit OpenRouter restant (USD), ou None si l'information est indisponible."""
    try:
        import httpx
        r = httpx.get("https://openrouter.ai/api/v1/credits", headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}"}, timeout=15)
        d = r.json()["data"]
        return round(float(d["total_credits"]) - float(d["total_usage"]), 3)
    except Exception:  # noqa: BLE001
        return None


def chat_json_web(model: str, system: str, user: str, max_results: int = 5, max_tokens: int = 1500) -> tuple[Any, list[dict[str, str]], float | None]:
    """Appel avec recherche web (plugin OpenRouter, moteur Exa : coût fixe par résultat, ~0,4 ct/résultat).

    Le moteur Exa est imposé : avec le moteur natif (Gemini/OpenAI) le modèle peut enchaîner des dizaines de recherches
    facturées à l'unité. Renvoie (json, citations [{url, title, content}], coût USD si connu).
    """
    params = supported_params(model)
    kwargs: dict[str, Any] = {}
    if "temperature" in params or (not params and model.startswith("anthropic/")):
        kwargs["temperature"] = 0.1
    extra: dict[str, Any] = {"plugins": [{"id": "web", "engine": "exa", "max_results": max(1, min(int(max_results), 10)),
                                          "search_prompt": "Résultats de recherche web (ne cite que ce qui s'y trouve) :"}],
                             "usage": {"include": True}}
    if "reasoning" in params or (not params and not model.startswith("anthropic/")):
        extra["reasoning"] = {"effort": "low"}
        max_tokens += 3000
    kwargs["extra_body"] = extra
    resp = client().chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system + "\n\nRéponds UNIQUEMENT avec un objet JSON valide, sans commentaire."},
                  {"role": "user", "content": user}],
        max_tokens=max_tokens,
        **kwargs,
    )
    choice = resp.choices[0]
    msg = choice.message
    text = (msg.content or "").strip()
    if not text:
        raise RuntimeError(f"Réponse vide du modèle {model} (finish_reason={getattr(choice, 'finish_reason', None)})")
    raw_ann = getattr(msg, "annotations", None) or (getattr(msg, "model_extra", None) or {}).get("annotations") or []
    citations: list[dict[str, str]] = []
    for a in raw_ann:
        d = a.model_dump() if hasattr(a, "model_dump") else dict(a)
        uc = d.get("url_citation") or {}
        if uc.get("url"):
            citations.append({"url": str(uc.get("url")), "title": str(uc.get("title") or ""), "content": str(uc.get("content") or "")[:2000]})
    cost = None
    try:
        cost = float(getattr(resp.usage, "cost", None) or (getattr(resp.usage, "model_extra", None) or {}).get("cost"))
    except (TypeError, ValueError):
        pass
    return parse_json(text), citations, cost
