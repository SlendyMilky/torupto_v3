import json
import logging
import os
import re
from urllib.parse import parse_qs
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote_plus, unquote, urlparse, urlunparse

import requests

from modules.download_runtime import DEFAULT_HTTP_TIMEOUT


logger = logging.getLogger("bot.fallback_providers")


@dataclass
class ProviderResolution:
    provider_name: str
    kind: str  # "source_url" or "media_url"
    url: str


def get_provider_chain():
    providers = []
    if os.getenv("ENABLE_DDINSTAGRAM_PROVIDER", "0").strip() not in {"0", "false", "False"}:
        providers.append(DdInstagramProvider())
    if os.getenv("ENABLE_SSSINSTAGRAM_PROVIDER", "1").strip() not in {"0", "false", "False"}:
        providers.append(SssInstagramProvider())
    providers.extend(_build_api_providers())
    return providers


def resolve_with_fallback_providers(original_url: str) -> list[ProviderResolution]:
    resolutions = []
    for provider in get_provider_chain():
        try:
            result = provider.resolve(original_url)
        except Exception as error:
            logger.warning("Fallback provider %s failed: %s", provider.name, error)
            continue
        if result and _is_http_url(result.url):
            resolutions.append(result)
    return resolutions


def _build_api_providers():
    raw = os.getenv("FALLBACK_PROVIDER_ENDPOINTS", "").strip()
    if not raw:
        return []
    endpoints = [item.strip() for item in raw.split(",") if item.strip()]
    providers = []
    for index, endpoint in enumerate(endpoints, start=1):
        providers.append(GenericApiProvider(name=f"api_provider_{index}", endpoint_template=endpoint))
    return providers


def _is_http_url(value: Optional[str]) -> bool:
    if not value:
        return False
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _extract_url_from_json(payload):
    candidate_paths = [
        ("url",),
        ("download_url",),
        ("media_url",),
        ("result", "url"),
        ("data", "url"),
        ("data", "download_url"),
        ("data", "media_url"),
    ]
    for path in candidate_paths:
        value = payload
        for key in path:
            if not isinstance(value, dict) or key not in value:
                value = None
                break
            value = value[key]
        if isinstance(value, str) and _is_http_url(value):
            return value
    return None


class DdInstagramProvider:
    name = "ddinstagram"

    def resolve(self, original_url: str) -> Optional[ProviderResolution]:
        parsed = urlparse(original_url)
        if parsed.hostname not in {"instagram.com", "www.instagram.com"}:
            return None
        transformed = parsed._replace(netloc="ddinstagram.com")
        return ProviderResolution(provider_name=self.name, kind="source_url", url=urlunparse(transformed))


class GenericApiProvider:
    def __init__(self, name: str, endpoint_template: str):
        self.name = name
        self.endpoint_template = endpoint_template

    def resolve(self, original_url: str) -> Optional[ProviderResolution]:
        target_url = self.endpoint_template.replace("{url}", quote_plus(original_url))
        headers = {}
        api_token = os.getenv("FALLBACK_PROVIDER_AUTH_TOKEN", "").strip()
        if api_token:
            headers["Authorization"] = f"Bearer {api_token}"
        response = requests.get(target_url, timeout=DEFAULT_HTTP_TIMEOUT, headers=headers)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        if "application/json" in content_type:
            media_url = _extract_url_from_json(response.json())
            if media_url:
                return ProviderResolution(provider_name=self.name, kind="media_url", url=media_url)
            return None
        body = response.text.strip()
        if _is_http_url(body):
            return ProviderResolution(provider_name=self.name, kind="media_url", url=body)
        return None


class SssInstagramProvider:
    name = "sssinstagram"

    def __init__(self):
        self.base_url = os.getenv("SSSINSTAGRAM_BASE_URL", "https://sssinstagram.com/fr").strip()

    def resolve(self, original_url: str) -> Optional[ProviderResolution]:
        parsed = urlparse(original_url)
        if parsed.hostname not in {"instagram.com", "www.instagram.com"}:
            return None

        session = requests.Session()
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
            ),
            "Referer": self.base_url,
        }

        # Best-effort attempts: some mirrors accept GET query, others require POST.
        candidates = []
        for method in ("GET", "POST"):
            response = self._request(session, method, original_url, headers)
            if not response:
                continue
            candidates.extend(self._extract_media_urls(response.text))

        for candidate in candidates:
            if _is_http_url(candidate):
                return ProviderResolution(provider_name=self.name, kind="media_url", url=candidate)
        return None

    def _request(self, session: requests.Session, method: str, original_url: str, headers: dict):
        try:
            if method == "GET":
                response = session.get(self.base_url, params={"url": original_url}, headers=headers, timeout=DEFAULT_HTTP_TIMEOUT)
            else:
                payload = {"url": original_url}
                response = session.post(self.base_url, data=payload, headers=headers, timeout=DEFAULT_HTTP_TIMEOUT)
            if response.status_code >= 400:
                return None
            return response
        except Exception:
            return None

    def _extract_media_urls(self, html: str) -> list[str]:
        href_urls = re.findall(r'href=["\'](https?://[^"\']+)["\']', html, flags=re.IGNORECASE)
        direct_urls = re.findall(r'https?://[^\s"\'<>]+', html, flags=re.IGNORECASE)
        escaped_urls = re.findall(r'https?:\\?/\\?/[^"\']+', html, flags=re.IGNORECASE)
        normalized_escaped_urls = [item.replace("\\/", "/") for item in escaped_urls]
        all_urls = href_urls + direct_urls + normalized_escaped_urls
        filtered = []
        for url in all_urls:
            candidate = self._unwrap_nested_url(url)
            if self._is_provider_page_url(candidate):
                continue
            lower = candidate.lower()
            if any(ext in lower for ext in (".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png")):
                filtered.append(candidate)
            elif any(token in lower for token in ("cdninstagram", "fbcdn")):
                filtered.append(candidate)
            elif "download" in lower and "http" in lower and "sssinstagram.com" not in lower:
                filtered.append(candidate)
        # Preserve order, remove duplicates.
        return list(dict.fromkeys(filtered))

    def _unwrap_nested_url(self, url: str) -> str:
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        for key in ("url", "u", "target", "src", "media"):
            value = query.get(key)
            if value and value[0]:
                decoded = unquote(value[0])
                if _is_http_url(decoded):
                    return decoded
        return url

    def _is_provider_page_url(self, url: str) -> bool:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        path = (parsed.path or "").rstrip("/").lower()
        if host not in {"sssinstagram.com", "www.sssinstagram.com"}:
            return False
        return path in {"", "/fr", "/en", "/es", "/de", "/it", "/pt", "/ru"}
