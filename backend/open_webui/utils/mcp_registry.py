"""MCP connections synced from an external registry API.

An admin configures a URL that returns a JSON array of MCP servers::

    [{"key": "Asio", "name": "Asio", "url": "https://asio.example.com/mcp", "auth": "X-Api-Key header"}]

Each entry becomes an MCP tool server connection with auth type "none" whose
headers use ``{{MCP_KEY}}``, so the MCP key database supplies the key: ``key`` is
both the connection ID and its Access Variable, and an ``"<Header-Name> header"``
auth value sends the user's key as ``<Header-Name>: {{MCP_KEY}}`` (any other auth
value sends ``Authorization: Bearer {{MCP_KEY}}``).

Synced connections are marked with ``config.source == 'mcp_registry'``. A sync
adds and updates them and removes ones the API no longer lists, while
connections added by hand are left alone. ``enable``, access grants and the
function filter set by an admin on a synced connection are kept across syncs.

A background loop syncs every ``REFRESH_INTERVAL`` minutes (0 turns it off).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from open_webui.env import AIOHTTP_CLIENT_SESSION_SSL
from open_webui.models.config import Config

log = logging.getLogger(__name__)

SOURCE = 'mcp_registry'

CONFIG_KEYS = {
    'ENABLE': 'mcp_registry.enable',
    'URL': 'mcp_registry.url',
    'HEADER_NAME': 'mcp_registry.header_name',
    'HEADER_VALUE': 'mcp_registry.header_value',
    'REFRESH_INTERVAL': 'mcp_registry.refresh_interval',
    'TIMEOUT': 'mcp_registry.timeout',
}

STATUS_KEYS = {
    'LAST_SYNC_AT': 'mcp_registry.last_sync_at',
    'LAST_SYNC_ERROR': 'mcp_registry.last_sync_error',
    'LAST_SYNC_COUNT': 'mcp_registry.last_sync_count',
}

DEFAULTS = {
    'ENABLE': False,
    'URL': '',
    'HEADER_NAME': 'X-Api-Key',
    'HEADER_VALUE': '',
    'REFRESH_INTERVAL': 60,  # minutes
    'TIMEOUT': 15,  # seconds
    'LAST_SYNC_AT': None,
    'LAST_SYNC_ERROR': None,
    'LAST_SYNC_COUNT': None,
}

# Config fields an admin may change on a synced connection that a sync keeps.
PRESERVED_CONFIG_FIELDS = ('enable', 'access_grants', 'function_name_filter_list')

# "X-Api-Key header" -> X-Api-Key
HEADER_AUTH_RE = re.compile(r'^\s*([A-Za-z0-9!#$%&\'*+.^_`|~-]+)\s+header\s*$', re.IGNORECASE)

# Synced connection names become "Hy<name> MCP".
NAME_PREFIX = 'Hy'
NAME_SUFFIX = ' MCP'

# How often the loop wakes to check whether a sync is due.
LOOP_TICK_SECONDS = 60

_sync_lock = asyncio.Lock()


class McpRegistryError(Exception):
    pass


async def get_settings() -> dict[str, Any]:
    keys = {**CONFIG_KEYS, **STATUS_KEYS}
    values = await Config.get_many(*keys.values())
    return {
        field: values[storage_key] if values.get(storage_key) is not None else DEFAULTS[field]
        for field, storage_key in keys.items()
    }


async def fetch_servers(settings: dict[str, Any]) -> list[dict[str, Any]]:
    url = str(settings.get('URL') or '').strip()
    if not url:
        raise McpRegistryError('No registry URL is set')

    headers = {'Accept': 'application/json'}
    header_name = str(settings.get('HEADER_NAME') or '').strip()
    header_value = str(settings.get('HEADER_VALUE') or '')
    if header_name and header_value:
        headers[header_name] = header_value

    timeout = aiohttp.ClientTimeout(total=min(max(int(settings.get('TIMEOUT') or 15), 1), 120))
    async with aiohttp.ClientSession(trust_env=True, timeout=timeout) as session:
        async with session.get(url, headers=headers, ssl=AIOHTTP_CLIENT_SESSION_SSL) as resp:
            if not resp.ok:
                body = (await resp.text())[:200]
                raise McpRegistryError(f'Registry returned HTTP {resp.status}: {body}')
            try:
                data = await resp.json(content_type=None)
            except Exception as e:
                raise McpRegistryError(f'Registry did not return JSON: {e}')

    # Accept a bare array, or an object wrapping it.
    if isinstance(data, dict):
        for wrapper in ('servers', 'items', 'data', 'value'):
            if isinstance(data.get(wrapper), list):
                data = data[wrapper]
                break
    if not isinstance(data, list):
        raise McpRegistryError('Registry response must be a JSON array of servers')
    return data


def display_name(name: str) -> str:
    """"Asio" -> "HyAsio MCP". Leaves a "Hy" prefix or " MCP" suffix the API already has."""
    name = name.strip()
    if not name.startswith(NAME_PREFIX):
        name = NAME_PREFIX + name
    if not name.endswith(NAME_SUFFIX):
        name = name + NAME_SUFFIX
    return name


def normalize_url(url: str) -> str:
    """Compare URLs ignoring case of scheme and host, default ports and a trailing slash."""
    try:
        parts = urlsplit(str(url or '').strip())
    except ValueError:
        return str(url or '').strip().rstrip('/').lower()
    scheme = parts.scheme.lower()
    host = (parts.hostname or '').lower()
    port = parts.port
    if port and (scheme, port) not in (('http', 80), ('https', 443)):
        host = f'{host}:{port}'
    path = parts.path.rstrip('/')
    query = f'?{parts.query}' if parts.query else ''
    return f'{scheme}://{host}{path}{query}'


def connection_url(connection: dict) -> str:
    """The full URL a connection talks to (MCP connections keep it all in ``url``)."""
    url = str(connection.get('url') or '')
    path = str(connection.get('path') or '')
    if connection.get('type', 'openapi') != 'mcp' and path and not path.startswith(('http://', 'https://')):
        url = url.rstrip('/') + '/' + path.lstrip('/')
    return url


def build_connection(entry: Any) -> dict[str, Any] | None:
    """Turn one registry entry into an MCP connection, or None if it is unusable."""
    if not isinstance(entry, dict):
        return None
    key = str(entry.get('key') or '').strip()
    url = str(entry.get('url') or '').strip()
    if not key or not url:
        return None

    # Auth is "None": the {{MCP_KEY}} header alone makes the key database
    # supply the key and decide access.
    match = HEADER_AUTH_RE.match(str(entry.get('auth') or ''))
    headers = {match.group(1): '{{MCP_KEY}}'} if match else {'Authorization': 'Bearer {{MCP_KEY}}'}

    return {
        'type': 'mcp',
        'url': url,
        'path': '',
        'auth_type': 'none',
        'forward_cookies': False,
        'headers': headers,
        'key': '',
        'config': {
            'enable': True,
            'access_grants': [],
            'access_variable': key,
            'source': SOURCE,
        },
        'info': {
            'id': key,
            'name': display_name(str(entry.get('name') or key)),
            'description': str(entry.get('description') or '').strip(),
        },
    }


def is_synced(connection: dict) -> bool:
    return (connection.get('config') or {}).get('source') == SOURCE


def merge_connections(existing: list[dict], entries: list[Any]) -> tuple[list[dict], dict[str, Any]]:
    """Replace the synced connections in ``existing`` with ones built from ``entries``.

    Hand-added connections keep their place; synced ones follow them in API order.
    """
    previous = {(c.get('info') or {}).get('id'): c for c in existing if is_synced(c)}
    manual = [c for c in existing if not is_synced(c)]
    manual_ids = {(c.get('info') or {}).get('id') for c in manual if c.get('type') == 'mcp'}
    # URL -> name of the connection already using it.
    used_urls = {
        normalize_url(connection_url(c)): (c.get('info') or {}).get('name') or (c.get('info') or {}).get('id') or ''
        for c in manual
    }

    synced, seen, skipped, duplicate_urls = [], set(), [], []
    for entry in entries:
        connection = build_connection(entry)
        if connection is None:
            skipped.append(entry.get('key') if isinstance(entry, dict) else None)
            continue
        server_id = connection['info']['id']
        if server_id in seen or server_id in manual_ids:
            # A hand-added connection with the same ID wins.
            skipped.append(server_id)
            continue
        url = normalize_url(connection['url'])
        if url in used_urls:
            # Same server already connected, by hand or earlier in the API list.
            duplicate_urls.append({'id': server_id, 'url': connection['url'], 'existing': used_urls[url]})
            continue
        seen.add(server_id)
        used_urls[url] = connection['info']['name']

        old_config = (previous.get(server_id) or {}).get('config') or {}
        for field in PRESERVED_CONFIG_FIELDS:
            if field in old_config:
                connection['config'][field] = old_config[field]
        synced.append(connection)

    summary = {
        'count': len(synced),
        'added': sorted(seen - previous.keys()),
        'removed': sorted(k for k in previous.keys() - seen if k),
        'skipped': [s for s in skipped if s],
        'duplicate_urls': duplicate_urls,
    }
    return manual + synced, summary


async def sync(request, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fetch the registry and save the merged connection list. Raises McpRegistryError."""
    from open_webui.utils.tools import set_tool_servers

    settings = settings or await get_settings()
    async with _sync_lock:
        try:
            entries = await fetch_servers(settings)
            existing = await Config.get('tool_server.connections', []) or []
            connections, summary = merge_connections(existing, entries)
            if connections != existing:
                await Config.upsert({'tool_server.connections': connections})
                await set_tool_servers(request)
        except Exception as e:
            error = str(e) if isinstance(e, McpRegistryError) else f'{type(e).__name__}: {e}'
            await Config.upsert(
                {STATUS_KEYS['LAST_SYNC_AT']: int(time.time()), STATUS_KEYS['LAST_SYNC_ERROR']: error}
            )
            raise McpRegistryError(error) from e

        await Config.upsert(
            {
                STATUS_KEYS['LAST_SYNC_AT']: int(time.time()),
                STATUS_KEYS['LAST_SYNC_ERROR']: None,
                STATUS_KEYS['LAST_SYNC_COUNT']: summary['count'],
            }
        )
    log.info(
        'MCP registry sync: %s server(s), added %s, removed %s, skipped %s, duplicate URLs %s',
        summary['count'],
        summary['added'],
        summary['removed'],
        summary['skipped'],
        [f"{d['id']} ({d['url']}, already used by {d['existing']})" for d in summary['duplicate_urls']],
    )
    return summary


async def sync_loop(request) -> None:
    """Sync whenever the refresh interval has passed since the last attempt."""
    while True:
        try:
            settings = await get_settings()
            # 0 turns automatic refresh off; Sync Now still works.
            interval = int(settings['REFRESH_INTERVAL'] or 0) * 60
            last = settings['LAST_SYNC_AT'] or 0
            if settings['ENABLE'] and settings['URL'] and interval > 0 and time.time() - last >= interval:
                await sync(request, settings)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning('MCP registry sync failed: %s', e)
        await asyncio.sleep(LOOP_TICK_SECONDS)
