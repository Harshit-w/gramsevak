"""Mandatory, bounded Tavily evidence retrieval for Web Based Assistant only."""

import ipaddress
import re
from threading import local
from urllib.parse import quote, urlsplit

import requests
from tavily import TavilyClient
from tavily.errors import ForbiddenError, InvalidAPIKeyError, UsageLimitExceededError
from tavily.errors import TimeoutError as TavilyTimeoutError

from app.config import TAVILY_API_KEY, TAVILY_MAX_RESULTS, TAVILY_SEARCH_DEPTH, TAVILY_TIMEOUT_SECONDS


class WebVerificationError(RuntimeError):
    def __init__(self, reason, status_code=503):
        super().__init__(f"Web verification failed: {reason} No answer was generated. Please try again.")
        self.status_code = status_code


class _SearchSession(requests.Session):
    def request(self, *args, **kwargs):
        # Never forward a credential to a redirected endpoint or disable TLS.
        kwargs.update(allow_redirects=False, verify=True)
        return super().request(*args, **kwargs)


_clients = local()


def _get_search_client():
    # requests sessions are reused within a worker thread, never across threads.
    if getattr(_clients, "key", None) != TAVILY_API_KEY:
        previous = getattr(_clients, "client", None)
        if previous is not None:
            previous.session.close()
        _clients.client = TavilyClient(api_key=TAVILY_API_KEY, api_base_url="https://api.tavily.com",
                                       session=_SearchSession())
        _clients.key = TAVILY_API_KEY
    return _clients.client


def safe_source_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\x00-\x20\x7f\\]", value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme not in {"https", "http"} or not host or parts.username or parts.password:
            return None
        if host == "localhost" or "." not in host or host.endswith((".local", ".localhost", ".internal")):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            pass
        if parts.port not in {None, 80, 443}:
            return None
    except ValueError:
        return None
    # Parentheses/brackets/quotes must not break Markdown citation destinations.
    return quote(value, safe="/:?&=%#+,;@~!$*-._")


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]", " ", value).strip()[:limit]


def search_query(messages):
    question = " ".join(messages[-1]["content"].split())
    # Resolve short references without another LLM round trip. Only user text,
    # never earlier assistant claims or old sources, is used for query context.
    if len(messages) > 1 and (len(question) < 100 or re.search(r"\b(it|that|those|they|more|latest|current)\b", question, re.I)):
        previous = next((m["content"] for m in reversed(messages[:-1]) if m["role"] == "user"), "")
        return (" ".join(previous.split())[:120] + " " + question[:270]).strip()
    return question[:390]


def _requested_domains(query):
    # Honor explicit site: constraints and official-source requests for named
    # authorities. This is a conservative retrieval constraint, not a claim that
    # arbitrary .org domains or search rankings are authoritative.
    domains = re.findall(r"\bsite:([a-z0-9.-]+\.[a-z]{2,})(?:\b|/)", query, re.I)
    if domains:
        return list(dict.fromkeys(domain.lower() for domain in domains))[:5]
    if re.search(r"\bofficial\b|आधिकारिक", query, re.I):
        authorities = {"nasa": "nasa.gov", "isro": "isro.gov.in", "rbi": "rbi.org.in", "irs": "irs.gov"}
        domains = [domain for name, domain in authorities.items() if re.search(r"\b" + name + r"\b", query, re.I)]
        if re.search(r"\bWHO\b", query) or re.search(r"\bworld health organization\b", query, re.I):
            domains.append("who.int")
        return domains
    return []


def search_web(messages):
    if not TAVILY_API_KEY:
        raise WebVerificationError("the search service is not configured. Ask the administrator to set TAVILY_API_KEY.")
    try:
        query = search_query(messages)
        domains = _requested_domains(query)
        payload = _get_search_client().search(
            query=query, search_depth=TAVILY_SEARCH_DEPTH,
            topic="general", max_results=TAVILY_MAX_RESULTS, chunks_per_source=2,
            include_answer=False, include_raw_content=False, include_images=False,
            include_published_date=True, auto_parameters=False, timeout=TAVILY_TIMEOUT_SECONDS,
            **({"include_domains": domains} if domains else {}),
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise WebVerificationError("the search service returned an invalid response.")
        sources, seen = [], set()
        for result in payload["results"][:20]:
            if not isinstance(result, dict):
                continue
            url = safe_source_url(result.get("url"))
            content = _text(result.get("content"), 1200)
            if not url or url in seen or not content:
                continue
            host = urlsplit(url).hostname.lower()
            if domains and not any(host == domain or host.endswith("." + domain) for domain in domains):
                continue
            seen.add(url)
            sources.append({"id": len(sources) + 1, "url": url,
                            "title": _text(result.get("title"), 180) or urlsplit(url).hostname,
                            "date": _text(result.get("published_date") or result.get("published_at") or result.get("date"), 80) or None,
                            "content": content})
            if len(sources) == TAVILY_MAX_RESULTS:
                break
        if not sources:
            raise WebVerificationError("no usable search evidence was found.", 502)
        return sources
    except WebVerificationError:
        raise
    except (InvalidAPIKeyError, ForbiddenError):
        raise WebVerificationError("search credentials or permissions are invalid. Contact the administrator.") from None
    except UsageLimitExceededError:
        raise WebVerificationError("the search rate or usage limit was reached.", 429) from None
    except (TimeoutError, TavilyTimeoutError, requests.exceptions.Timeout):
        raise WebVerificationError("the search service timed out.", 504) from None
    except Exception:
        # Do not send raw exceptions, response bodies, or keys to clients/logs.
        raise WebVerificationError("the search service is temporarily unavailable.") from None
