#!/usr/bin/env python3
# PYTHON_ARGCOMPLETE_OK

"""
This is a browser tab client. It allows listing, closing and creating
tabs in browsers from command line. Currently Firefox and Chrome are
supported.

To enable RPC in Chrome, run it as follows:

    chromium-browser --remote-debugging-port=9222 &!

To enable RPC in Firefox, install Mozrepl plugin:

    https://addons.mozilla.org/en-US/firefox/addon/mozrepl/
    https://github.com/bard/mozrepl/wiki

    Change port to 4242, and tick Tools -> MozRepl -> Activate on startup

Todo:
    [_] add rt-browsers support for Chromium (grab tabs from from database)
    [_] add rt-browsers-history to grab rt tickets from browser history

News:

    Starting from Firefox 55 mozrepl is not working anymore. Even worse, they
    guarantee that since Firefox 57 extensions that have not transitioned to
    WebExtensions technology will stop working. I need to find a replacement
    for mozrepl. As I need only a limited set of its potential functionality,
    implementing my own extension sounds like a viable idea. Two things are
    required:

        0. extensions setup basics:

        https://developer.mozilla.org/en-US/Add-ons/WebExtensions/What_are_WebExtensions

        1. tabs api:

        https://developer.mozilla.org/en-US/Add-ons/WebExtensions/API/tabs
        https://developer.mozilla.org/en-US/Add-ons/WebExtensions/API/tabs/query
        https://github.com/mdn/webextensions-examples/blob/master/tabs-tabs-tabs/tabs.js

        2. native messaging:

        https://developer.mozilla.org/en-US/Add-ons/WebExtensions/Native_messaging
        https://developer.mozilla.org/en-US/Add-ons/WebExtensions/manifest.json/permissions
        https://github.com/mdn/webextensions-examples/tree/master/native-messaging

"""

import json
import os
import re
import sys
import time
import argcomplete
from base64 import b64decode
from argparse import ArgumentParser, ArgumentTypeError, SUPPRESS
from importlib import resources
from functools import partial
from itertools import groupby
from json import loads, dumps
from string import ascii_lowercase
from typing import List
from typing import Tuple
from urllib.parse import quote_plus

from rich.json import JSON
from rich import box
from rich.table import Table
from rich.console import Console
from rich.style import Style
from rich.text import Text
from rich_argparse import RichHelpFormatter

from bruvtab.api import MultipleMediatorsAPI
from bruvtab.api import QueryError
from bruvtab.api import SingleMediatorAPI
from bruvtab.const import DEFAULT_GET_HTML_DELIMITER_REGEX
from bruvtab.const import DEFAULT_GET_HTML_REPLACE_WITH
from bruvtab.const import DEFAULT_GET_TEXT_DELIMITER_REGEX
from bruvtab.const import DEFAULT_GET_TEXT_REPLACE_WITH
from bruvtab.const import DEFAULT_GET_WORDS_JOIN_WITH
from bruvtab.const import DEFAULT_GET_WORDS_MATCH_REGEX
from bruvtab.files import in_temp_dir
from bruvtab.inout import get_mediator_ports
from bruvtab.inout import is_port_accepting_connections
from bruvtab.inout import marshal
from bruvtab.inout import read_stdin
from bruvtab.inout import read_stdin_lines
from bruvtab.inout import stdout_buffer_write
from bruvtab.mediator.log import bruvtab_logger
from bruvtab.operations import make_update
from bruvtab.platform import is_windows
from bruvtab.platform import make_windows_path_double_sep
from bruvtab.platform import native_messaging_host_dirs
from bruvtab.platform import register_native_manifest_windows_brave
from bruvtab.platform import register_native_manifest_windows_chrome
from bruvtab.platform import register_native_manifest_windows_firefox
from bruvtab.search.index import index
from bruvtab.search.query import query
from bruvtab.ui import print_error
from bruvtab.ui import print_info
from bruvtab.ui import print_warning
from bruvtab.ui import stdout_console
from bruvtab.ui import stdout_supports_rich
from bruvtab.utils import get_file_size
from bruvtab.utils import split_tab_ids
from bruvtab.utils import which


RichHelpFormatter.styles.update({
    'argparse.args': 'bold cyan',
    'argparse.groups': 'bold dark_orange',
    'argparse.help': 'default',
    'argparse.metavar': 'bold cyan',
    'argparse.prog': 'bold green',
    'argparse.syntax': 'bold yellow',
})


def make_help_formatter(*args, **kwargs):
    rich_enabled = stdout_supports_rich()
    console = Console(
        color_system='standard' if rich_enabled else None,
        force_terminal=rich_enabled,
        highlight=False,
        soft_wrap=True,
    )
    return RichHelpFormatter(*args, console=console, **kwargs)


def parse_target_hosts(target_hosts: str) -> Tuple[List[str], List[int]]:
    """
    Input: localhost:2000,127.0.0.1:3000
    Output: (['localhost', '127.0.0.1'], [2000, 3000])
    """
    hosts, ports = [], []
    for pair in target_hosts.split(','):
        host, port = pair.split(':')
        hosts.append(host)
        ports.append(int(port))
    return hosts, ports


def _normalize_client_selector(selector):
    if selector is None:
        return None
    selector = selector.lower()
    return selector[:-1] if selector.endswith('.') else selector


def _client_matches_selector(client, selector):
    selector = _normalize_client_selector(selector)
    if selector is None:
        return True

    prefix = _normalize_client_selector(client._prefix)
    if selector == prefix:
        return True

    browser = client.browser.lower()
    if selector in ('chrome', 'chromium'):
        return 'chrome' in browser or 'chromium' in browser
    if selector == 'firefox':
        return 'firefox' in browser
    if selector == 'brave':
        return 'brave' in browser
    return selector in browser


def create_clients(target_hosts=None, client_selector=None) -> List[SingleMediatorAPI]:
    if target_hosts is None:
        ports = list(get_mediator_ports())
        hosts = ['localhost'] * len(ports)
    else:
        hosts, ports = parse_target_hosts(target_hosts)

    clients = [SingleMediatorAPI(prefix, host=host, port=port)
               for prefix, host, port in zip(ascii_lowercase, hosts, ports)
               if is_port_accepting_connections(port, host)]
    result = [client for client in clients
              if _client_matches_selector(client, client_selector)]
    bruvtab_logger.info('Created clients: %s', result)
    return result


def create_clients_from_args(args) -> List[SingleMediatorAPI]:
    return create_clients(args.target_hosts, getattr(args, 'client_selector', None))


def parse_prefix_and_window_id(prefix_window_id):
    prefix, window_id = None, None
    try:
        prefix, window_id = prefix_window_id.split('.')
        prefix += '.'
        window_id = window_id or None
    except ValueError:
        prefix = prefix_window_id
        prefix += '' if prefix.endswith('.') else '.'

    return prefix, window_id


def is_prefix_window_id(value):
    return re.fullmatch(r'[A-Za-z](?:\.(?:\d+)?)?', value) is not None


def parse_open_arguments(values):
    prefix_window_id = None
    urls = values
    if values and is_prefix_window_id(values[0]):
        prefix_window_id = values[0]
        urls = values[1:]

    if prefix_window_id is None:
        return None, None, urls

    prefix, window_id = parse_prefix_and_window_id(prefix_window_id)
    return prefix, window_id, urls


def filter_apis_by_tab_id(apis, tab_id):
    prefix, _window_id, _tab_id = tab_id.split('.')
    prefix += '.'
    return [api for api in apis if api._prefix == prefix]


def api_for_tab_id(apis, tab_id):
    prefix, _window_id, _tab_id = tab_id.split('.')
    prefix += '.'
    for api in apis:
        if api._prefix == prefix:
            return api
    return None


def describe_tab_target(apis, tab_id):
    api = api_for_tab_id(apis, tab_id)
    if api is None:
        return tab_id
    browser = api.browser
    return '%s (%s)' % (tab_id, browser)


def is_tab_id(value):
    return re.fullmatch(r'[A-Za-z]\.\d+\.\d+', value) is not None


def tab_id_from_line(line):
    return line.split('\t', 1)[0]


def tab_fields_from_line(line):
    parts = line.split('\t', 2)
    if len(parts) < 3:
        return None
    return parts


def tab_matches_selector(line, selector):
    parts = tab_fields_from_line(line)
    if parts is None:
        return False
    _tab_id, title, url = parts
    selector = selector.lower()
    return selector in title.lower() or selector in url.lower()


def get_query_tab_ids(api, query):
    return {tab_id_from_line(tab) for tab in api.query_tabs(query)}


def get_playing_tab_ids(api):
    return get_query_tab_ids(api, {'audible': True})


def get_muted_tab_ids(api):
    return get_query_tab_ids(api, {'muted': True})


def resolve_muted_tab_id(api):
    tabs = api.query_tabs({'muted': True})
    if not tabs:
        print_error('No muted tabs found')
        return None

    if len(tabs) > 1:
        print_error('Multiple tabs are muted; using %s' % tab_id_from_line(tabs[0]))

    return tab_id_from_line(tabs[0])


def resolve_playing_tab_id(api):
    tabs = api.query_tabs({'audible': True})
    if not tabs:
        print_error('No currently playing tabs found')
        return None

    if len(tabs) > 1:
        print_error('Multiple tabs are currently playing; using %s' % tab_id_from_line(tabs[0]))

    return tab_id_from_line(tabs[0])


def resolve_tab_selector(apis, selector):
    if is_tab_id(selector):
        return selector

    tabs = MultipleMediatorsAPI(apis).list_tabs([])
    matches = [tab for tab in tabs if tab_matches_selector(tab, selector)]
    if not matches:
        print_error('No tabs match "%s"' % selector)
        return None

    if len(matches) > 1:
        print_error('Multiple tabs match "%s"; using %s' % (selector, tab_id_from_line(matches[0])))

    return tab_id_from_line(matches[0])


def resolve_tab_selectors(apis, selectors):
    tab_ids = []
    for selector in selectors:
        tab_id = resolve_tab_selector(apis, selector)
        if tab_id is None:
            return None
        tab_ids.append(tab_id)
    return tab_ids


def get_active_tab_ids(apis):
    tab_ids = []
    for api in apis:
        tab_ids.extend(api.get_active_tabs([]))
    return tab_ids


def resolve_control_tab_ids(apis, args, default_target):
    if args.tab is not None:
        tab_id = resolve_tab_selector(apis, args.tab)
        return [] if tab_id is None else [tab_id]

    api = MultipleMediatorsAPI(apis)
    if args.playing or default_target == 'playing':
        tab_id = resolve_playing_tab_id(api)
        return [] if tab_id is None else [tab_id]

    if args.target_muted or default_target == 'muted':
        tab_id = resolve_muted_tab_id(api)
        return [] if tab_id is None else [tab_id]

    tab_ids = get_active_tab_ids(apis)
    if not tab_ids:
        print_error('No active tabs found')
    return tab_ids


def _compact_completion_token(value):
    return ''.join(char for char in value.lower() if char.isalnum())


def _completion_matches(candidate, prefix):
    if not prefix:
        return True
    candidate = candidate.lower()
    prefix = prefix.lower()
    if candidate.startswith(prefix):
        return True
    compact_prefix = _compact_completion_token(prefix)
    if not compact_prefix:
        return False
    return _compact_completion_token(candidate).startswith(compact_prefix)


def _completion_description(*parts, limit=120):
    text = ' | '.join(part.strip() for part in parts if part and part.strip())
    if len(text) <= limit:
        return text
    return text[:limit - 3] + '...'


def _list_tabs_for_completion(parsed_args):
    apis = create_clients(
        getattr(parsed_args, 'target_hosts', None),
        getattr(parsed_args, 'client_selector', None),
    )
    if not apis:
        return []
    return MultipleMediatorsAPI(apis).list_tabs([])


def _query_tabs_for_completion(parsed_args, query):
    apis = create_clients(
        getattr(parsed_args, 'target_hosts', None),
        getattr(parsed_args, 'client_selector', None),
    )
    if not apis:
        return []
    return MultipleMediatorsAPI(apis).query_tabs(query)


def _tab_completion_matches(tab_id, prefix):
    return _completion_matches(tab_id, prefix)


def _complete_tab_lines(prefix, tab_lines):
    matches = {}
    for line in tab_lines:
        parts = line.split('\t', 2)
        if len(parts) < 3:
            continue
        tab_id, title, url = parts
        if not _tab_completion_matches(tab_id, prefix):
            continue
        matches[tab_id] = _completion_description(title, url)
    return matches


def complete_tab_ids(prefix, parsed_args, **_kwargs):
    return _complete_tab_lines(prefix, _list_tabs_for_completion(parsed_args))


def complete_playing_tab_ids(prefix, parsed_args, **_kwargs):
    return _complete_tab_lines(prefix, _query_tabs_for_completion(parsed_args, {'audible': True}))


def complete_clients(prefix, parsed_args, **_kwargs):
    matches = {}
    seen_browsers = set()
    for client in create_clients(getattr(parsed_args, 'target_hosts', None), None):
        client_prefix = client._prefix[:-1]
        if _completion_matches(client_prefix, prefix) or _completion_matches(client._prefix, prefix):
            matches[client_prefix] = _completion_description(client.browser, '%s:%s' % (client._host, client._port))
        browser = client.browser.lower()
        if browser not in seen_browsers and _completion_matches(browser, prefix):
            seen_browsers.add(browser)
            matches[browser] = 'browser selector'
    for browser in ('chrome', 'chromium', 'firefox', 'brave'):
        if browser not in matches and _completion_matches(browser, prefix):
            matches[browser] = 'browser selector'
    return matches


def complete_windows(prefix, parsed_args, **_kwargs):
    windows = {}
    for line in _list_tabs_for_completion(parsed_args):
        tab_id, _title, _url = line.split('\t', 2)
        client_id, window_id, _tab_id = tab_id.split('.')
        key = '%s.%s' % (client_id, window_id)
        windows[key] = windows.get(key, 0) + 1
    return {
        window_id: '%s tab%s' % (count, '' if count == 1 else 's')
        for window_id, count in windows.items()
        if _completion_matches(window_id, prefix)
    }


def complete_client_or_window(prefix, parsed_args, **_kwargs):
    if prefix.startswith(('http://', 'https://', 'file://')):
        return {}
    completions = complete_windows(prefix, parsed_args)
    completions.update({
        key: value
        for key, value in complete_clients(prefix, parsed_args).items()
        if '.' not in key
    })
    return completions


def complete_open_args(prefix, parsed_args, **_kwargs):
    open_args = getattr(parsed_args, 'open_args', []) or []
    if open_args and is_prefix_window_id(open_args[0]):
        return {}
    return complete_client_or_window(prefix, parsed_args)


def completion_validator(candidate, current_input):
    if current_input.startswith('-'):
        return candidate.startswith(current_input)
    return _completion_matches(candidate, current_input)


def print_json(data):
    if stdout_supports_rich():
        stdout_console.print(JSON.from_data(data))
    else:
        print(json.dumps(data, indent=2))


def print_table(columns, rows, right_aligned_columns=None, no_wrap=False):
    right_aligned_columns = set() if right_aligned_columns is None else set(right_aligned_columns)
    table = Table(box=None, padding=(0, 1, 0, 0), show_header=True, show_edge=False, show_lines=False)
    styles = ["cyan", "green", "blue", "magenta", "yellow", "red"]
    for i, column in enumerate(columns):
        justify = 'right' if column in right_aligned_columns else 'left'
        table.add_column(column.upper(), justify=justify, style=styles[i % len(styles)], no_wrap=no_wrap)
    for row in rows:
        formatted_row = []
        for i, value in enumerate(row):
            if columns[i] in ('Playing', 'Muted') and isinstance(value, bool):
                formatted_row.append(Text('TRUE', style='bold green') if value else Text('false', style='dim red'))
            elif columns[i] == 'URL' and str(value).startswith(('http://', 'https://')):
                formatted_row.append(Text.styled(value, Style(link=value)))
            else:
                formatted_row.append(Text(str(value)))
        table.add_row(*formatted_row)
    stdout_console.print(table)


def move_tabs(args):
    bruvtab_logger.info('Moving tabs')
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    api.move_tabs([])


def list_tabs(args):
    """
    Use this to show duplicates:
        bruvtab list | sort -k3 | uniq -f2 -D | cut -f1 | bruvtab close
    """
    bruvtab_logger.info('Listing tabs')
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    tabs = api.list_tabs([])
    for selector in args.selectors:
        tabs = [tab for tab in tabs if tab_matches_selector(tab, selector)]
    rich_output = stdout_supports_rich()
    include_status = args.playing or args.muted or args.json or rich_output
    playing_ids = get_playing_tab_ids(api) if include_status else set()
    muted_ids = get_muted_tab_ids(api) if include_status else set()
    if args.playing:
        tabs = [tab for tab in tabs if tab_id_from_line(tab) in playing_ids]
    if args.muted:
        tabs = [tab for tab in tabs if tab_id_from_line(tab) in muted_ids]
    if args.json:
        tabs_json = [
            {
                "id": tab_id,
                "title": title,
                "url": url,
                "playing": tab_id in playing_ids,
                "muted": tab_id in muted_ids,
            }
            for tab_id, title, url in [tab_fields_from_line(y) for y in tabs]
        ]
        print_json(tabs_json)
    elif rich_output:
        rows = [
            [
                tab_id,
                tab_id in playing_ids,
                tab_id in muted_ids,
                title,
                url,
            ]
            for tab_id, title, url in [tab_fields_from_line(tab) for tab in tabs]
        ]
        print_table(['ID', 'Playing', 'Muted', 'Title', 'URL'], rows, no_wrap=args.no_wrap)
    else:
        message = "\n".join(tabs) + "\n"
        sys.stdout.buffer.write(message.encode("utf8"))


def close_query_info(args):
    """Return the tabs.query filters given to the close command, if any."""
    # --playing and --muted narrow the other filters rather than replace them
    flags = {}
    if getattr(args, 'playing', False):
        flags['audible'] = True
    if getattr(args, 'close_muted', False):
        flags['muted'] = True
    if args.info is not None:
        if not flags:
            return loads(args.info)
        try:
            filters = loads(args.info)
        except ValueError:
            filters = None
        if not isinstance(filters, dict):
            raise ValueError('-info must be a JSON object')
    else:
        filters = command_specific_args(args)
        for key in ('tab_ids', 'playing', 'close_muted'):
            filters.pop(key, None)
    return {**filters, **flags}


def close_tabs(args):
    api = MultipleMediatorsAPI(create_clients_from_args(args))

    try:
        query_info = close_query_info(args)
    except ValueError as e:
        print_error(str(e))
        return 1
    if query_info:
        if args.tab_ids:
            print_error('Specify either tab IDs or query filters, not both')
            return 1
        tab_ids = list(get_query_tab_ids(api, query_info))
        if not tab_ids:
            only_flag = args.info is None and len(query_info) == 1
            patterns = query_info.get('url') if isinstance(query_info, dict) else None
            if isinstance(patterns, str):
                patterns = [patterns]
            if only_flag and getattr(args, 'playing', False):
                print_error('No currently playing tabs found')
            elif only_flag and getattr(args, 'close_muted', False):
                print_error('No muted tabs found')
            elif patterns:
                print_error('No matching tabs found for -url %s' % ' '.join(patterns))
            else:
                print_error('No matching tabs found')
            return 1
    else:
        tab_ids = args.tab_ids
        if len(tab_ids) == 0:
            tab_ids = split_tab_ids(read_stdin().strip())

    bruvtab_logger.info('Closing tabs: %s', tab_ids)
    unconfirmed = api.close_tabs(tab_ids)
    if unconfirmed:
        print_error('Warning: could not confirm that these tabs closed: %s. '
                    'Check for a browser confirmation dialog.' % ', '.join(unconfirmed))
        return 1


def activate_tab(args):
    bruvtab_logger.info('Activating tab: %s', args.tab_id)
    apis = create_clients_from_args(args)
    api = MultipleMediatorsAPI(apis)
    if args.playing:
        tab_id = resolve_playing_tab_id(api)
        if tab_id is None:
            return 1
        args.tab_id = [tab_id]
    elif args.tab_id is None:
        print_error('Please specify a tab ID or use --playing')
        return 1
    else:
        args.tab_id = [args.tab_id]
    api.activate_tab(args.tab_id, args.focused)


def show_active_tabs(args):
    bruvtab_logger.info('Showing active tabs: %s', args)
    apis = create_clients_from_args(args)
    active_tabs = []
    for api in apis:
        tabs = api.get_active_tabs(args)
        for tab in tabs:
            active_tabs.append({"id": tab, "client": str(api)})

    if args.json:
        print_json(active_tabs)
    elif stdout_supports_rich():
        print_table(['ID', 'Client'], [[tab['id'], tab['client']] for tab in active_tabs],
                    no_wrap=args.no_wrap)
    else:
        for tab in active_tabs:
            print('%s\t%s' % (tab['id'], tab['client']))


def screenshot(args):
    bruvtab_logger.info('Getting screenshot: %s', args)
    apis = create_clients_from_args(args)
    if getattr(args, 'full_page', False) and args.tab is None:
        print_error('A tab is required for a full-page screenshot')
        return 1
    if args.tab is not None:
        tab_id = resolve_tab_selector(apis, args.tab)
        if tab_id is None:
            return 1
        args.tab_id = tab_id
        apis = filter_apis_by_tab_id(apis, tab_id)
        if not apis:
            print_error('No client available for tab ID %s' % tab_id)
            return 1
    captured = False
    for api in apis:
        try:
            if getattr(args, 'full_page', False):
                if args.wait > 0:
                    time.sleep(args.wait)
                result = api.debug_command(args.tab_id, 'screenshot')
                result['data'] = 'data:image/png;base64,' + result['data']
                _prefix, window_id, tab_id = args.tab_id.split('.')
                result.update({'tab': int(tab_id), 'window': int(window_id)})
            else:
                result = loads(api.get_screenshot(args))
        except Exception as e:
            print("Cannot get screenshot from API %s: %s" % (api, e), file=sys.stderr)
            continue
        if isinstance(result, dict) and result.get('error'):
            print("Cannot get screenshot from API %s: %s" % (api, result['error']), file=sys.stderr)
            continue
        if args.raw:
            data = result.get('data', '')
            _header, _separator, data = data.partition(',')
            sys.stdout.buffer.write(b64decode(data))
            return 0
        result['api'] = api._prefix[:1]
        result = dumps(result)
        print(result)
        captured = True
    if args.raw:
        return 1
    if getattr(args, 'full_page', False) and not captured:
        return 1


def debug_pdf(args):
    api, tab_id = resolve_debugger_target(args)
    if not api:
        return 1
    try:
        data = b64decode(api.debug_command(tab_id, 'pdf')['data'])
        if args.output:
            with open(args.output, 'wb') as output:
                output.write(data)
        else:
            sys.stdout.buffer.write(data)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print_error('Could not save PDF: %s' % error)
        return 1
    return 0


def resolve_debugger_target(args):
    apis = create_clients_from_args(args)
    tab_id = resolve_tab_selector(apis, args.tab)
    if tab_id is None:
        return None, None
    matches = filter_apis_by_tab_id(apis, tab_id)
    if not matches:
        print_error('No client available for tab ID %s' % tab_id)
        return None, None
    return matches[0], tab_id


def debug_watch(args):
    if args.duration < 0:
        print_error('Duration must be non-negative')
        return 1
    api, tab_id = resolve_debugger_target(args)
    if not api:
        return 1
    started = False
    try:
        api.debug_command(tab_id, 'start', {'mode': args.debug_mode})
        started = True
        deadline = time.monotonic() + args.duration if args.duration else None
        while True:
            result = api.debug_command(tab_id, 'poll')
            if result.get('dropped'):
                print_warning('Dropped %s debugger events' % result['dropped'])
            for event in result.get('events', []):
                print(dumps(event), flush=True)
            if deadline is not None and time.monotonic() >= deadline:
                break
            time.sleep(min(0.5, max(0, deadline - time.monotonic())) if deadline else 0.5)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print_error('Debugger session failed: %s' % error)
        return 1
    finally:
        if started:
            try:
                api.debug_command(tab_id, 'stop')
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                print_warning('Could not stop debugger session: %s' % error)
    return 0


def search_tabs(args):
    for result in query(args.sqlite, args.query):
        print('\t'.join([result.tab_id, result.title, result.snippet]))


def query_tabs(args):
    bruvtab_logger.info('Querying tabs: %s', args)
    d = vars(args)
    if d['info'] is not None:
        queryInfo = d['info']
    else:
        queryInfo = command_specific_args(args)
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    for tab in api.query_tabs(queryInfo):
        print(tab)


def tab_group_requests(args, clients):
    action = args.group_action
    properties = {key: value for key in ('title', 'color', 'collapsed')
                  if (value := getattr(args, key, None)) is not None}
    if not clients:
        raise ValueError('No browser clients available')

    if action == 'list':
        if args.window is None:
            return [(client, {'action': action}) for client in clients.values()]
        if not re.fullmatch(r'[A-Za-z]\.\d+', args.window):
            raise ValueError('Expected a window ID in <client>.<window> format')
        prefix, window = args.window.split('.')
        return [(clients[prefix], {'action': action, 'window_id': int(window)})]

    if action == 'update':
        if not is_tab_id(args.group_id):
            raise ValueError('Expected a group ID in <client>.<window>.<group> format')
        if not properties:
            raise ValueError('Specify a title, color, or collapsed state to update')
        prefix, window, group = args.group_id.split('.')
        return [(clients[prefix], {'action': action, 'window_id': int(window),
                                   'group_id': int(group), 'properties': properties})]

    ids = args.tab_ids or split_tab_ids(read_stdin())
    if not ids or any(not is_tab_id(tab) for tab in ids):
        raise ValueError('Provide tab IDs in <client>.<window>.<tab> format')
    if action == 'create' and not args.title.strip():
        raise ValueError('Group title must not be empty')
    batches = {}
    for tab in ids:
        prefix, window, tab_id = tab.split('.')
        batches.setdefault((prefix, int(window)), {})[int(tab_id)] = None
    if len(batches) > 1 and not args.per_window:
        raise ValueError('Tabs belong to multiple browser windows. Use --per-window to process them separately.')
    requests = []
    for (prefix, window), tab_ids in batches.items():
        request = {'action': action, 'window_id': window, 'tab_ids': list(tab_ids)}
        if action == 'create':
            request['properties'] = properties
        requests.append((clients[prefix], request))
    return requests


def preview_tab_groups(requests, as_json):
    plans = []
    for api, request in requests:
        window_id = request['window_id']
        requested = [api.prefix_tab(f'{window_id}.{tab}') for tab in request['tab_ids']]
        available = get_query_tab_ids(api, {'windowId': window_id, 'groupId': -1, 'pinned': False})
        blocked = [tab for tab in requested if tab not in available]
        if blocked:
            raise ValueError('Unavailable, pinned, or already grouped tabs: ' + ', '.join(blocked))
        if request['properties'].get('collapsed'):
            active = get_query_tab_ids(api, {'windowId': window_id, 'active': True})
            if active.intersection(requested):
                raise ValueError('Select a tab outside the group before collapsing it')
        plans.append({'window': api.prefix_tab(str(window_id)), 'tabs': requested,
                      **request['properties']})
    if as_json:
        print_json(plans)
    else:
        for plan in plans:
            title = ' '.join(plan['title'].split())
            state = 'collapsed' if plan.get('collapsed') else 'expanded'
            print('\t'.join((plan['window'], title, plan.get('color', 'default'),
                             state, ' '.join(plan['tabs']))))


def manage_tab_groups(args):
    clients = {api._prefix[:-1]: api for api in create_clients_from_args(args)}
    try:
        requests = tab_group_requests(args, clients)
        if getattr(args, 'dry_run', False):
            preview_tab_groups(requests, args.json)
            return 0
    except KeyError as error:
        print_error(f'No browser client available for {error.args[0]}')
        return 1
    except (OSError, ValueError, RuntimeError) as error:
        print_error(str(error))
        return 1

    results = []
    failed = False
    for api, request in requests:
        response = api.tab_group_command(request)
        if not response['ok']:
            failed = True
            window = request.get('window_id')
            target = api.prefix_tab(str(window)) if window is not None else api._prefix[:-1]
            detail = f'{target}: {response["error"]}'
            if 'groupId' in response:
                group_id = api.prefix_tab(f'{window}.{response["groupId"]}')
                detail += f' (created group {group_id})'
            print_error(detail)
            if args.group_action != 'list':
                break
            continue
        if args.group_action == 'ungroup':
            results.extend(api.prefix_tab(f'{request["window_id"]}.{tab}') for tab in response['tabIds'])
            continue
        groups = response['groups'] if args.group_action == 'list' else [response['group']]
        results.extend({**group, 'id': api.prefix_tab(f'{group["windowId"]}.{group["id"]}')}
                       for group in groups)
    if args.json:
        print_json(results)
    elif args.group_action == 'ungroup':
        for tab in results:
            print(tab)
    else:
        for group in results:
            title = ' '.join(group['title'].split())
            state = 'collapsed' if group['collapsed'] else 'expanded'
            print('\t'.join((group['id'], title, group['color'], state, str(group['tabCount']))))
    return int(failed)


def index_tabs(args):
    if args.tsv is None:
        args.tsv = in_temp_dir('tabs.tsv')
        args.cleanup = True
        bruvtab_logger.info(
            'index_tabs: retrieving tabs from browser into file %s', args.tsv)
        start = time.time()
        get_text(args)
        delta = time.time() - start
        bruvtab_logger.info('getting text took %s', delta)

    start = time.time()
    index(args.sqlite, args.tsv)
    delta = time.time() - start
    bruvtab_logger.info('sqlite create took %s, size %s',
                       delta, get_file_size(args.sqlite))


def new_tab(args):
    prefix, window_id = parse_prefix_and_window_id(args.prefix_window_id)
    search_query = ' '.join(args.query)
    bruvtab_logger.info('Opening search for "%s", prefix "%s", window_id "%s"',
                       search_query, prefix, window_id)
    url = "https://www.google.com/search?q=%s" % quote_plus(search_query)
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    ids = api.open_urls([url], prefix, window_id)
    stdout_buffer_write(marshal(ids))


def open_urls(args):
    """
    curl -X POST 'http://localhost:4626/open_urls' -F 'urls=@urls.txt'
    curl -X POST 'http://localhost:4627/open_urls' -F 'urls=@urls.txt' -F 'window_id=749'

    where urls.txt contains one url per line (not JSON)
    """
    prefix, window_id, urls = parse_open_arguments(args.open_args)
    if not urls:
        urls = read_stdin_lines()
    bruvtab_logger.info('Opening URLs, prefix "%s", window_id "%s": %s',
                       prefix, window_id, urls)
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    ids = api.open_urls(urls, prefix, window_id)
    stdout_buffer_write(marshal(ids))


def navigate_urls(args):
    """
    curl -X POST 'http://localhost:4626/update_tabs' --data '{"tab_id": 20, "properties": { "url": "https://www.google.com" }}'
    """
    raw = read_stdin(timeout=0.05)
    if raw:
        pairs = [x.strip().split('\t') for x in raw.splitlines()]
        updates = [make_update(tabId=tab_id, url=url) for tab_id, url in pairs]
    else:
        updates = [make_update(tabId=args.tab_id, url=args.url)]
    bruvtab_logger.info('Navigating: %s', updates)
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    results = api.update_tabs(updates)
    stdout_buffer_write(marshal(results))


def update_tabs(args):
    """
    curl -X POST 'http://localhost:4626/update_tabs' --data '{"tab_id": 20, "properties": { "url": "https://www.google.com" }}'
    """
    raw = read_stdin(timeout=0.01).strip()
    if raw:
        updates = loads(raw)
    else:
        d = vars(args)
        if d['info'] is not None:
            updates = loads(d['info'])
            if isinstance(updates, dict):
                updates = [updates]
        else:
            updates = command_specific_args(args)
            if 'tabId' not in updates: raise ValueError('tabId is required')
            updates = [make_update(**updates)]
    bruvtab_logger.info('Updating tabs: %s', updates)
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    results = api.update_tabs(updates)
    stdout_buffer_write(marshal(results))


def split_error_results(results):
    ok_results = []
    errors = []
    for result in results:
        if result.startswith('ERROR\t'):
            parts = result.split('\t', 2)
            if len(parts) == 3:
                errors.append((parts[1], parts[2]))
            else:
                errors.append(('', result))
            continue
        ok_results.append(result)
    return ok_results, errors


def log_tab_action(action, apis, tab_ids, debug=False):
    for tab_id in tab_ids:
        print_warning('%s %s' % (action, describe_tab_target(apis, tab_id)))
    if debug:
        clients = ', '.join(str(api) for api in apis)
        print_warning('Clients: %s' % clients)


def control_media(args):
    apis = create_clients_from_args(args)
    default_target = 'playing' if args.media_action == 'pause' else 'active'
    tab_ids = resolve_control_tab_ids(apis, args, default_target)
    if not tab_ids:
        return 1

    action = 'Pausing' if args.media_action == 'pause' else 'Playing'
    log_tab_action('%s media in' % action, apis, tab_ids, args.debug)
    api = MultipleMediatorsAPI(apis)
    results = api.media_control(tab_ids, args.media_action)
    results, errors = split_error_results(results)
    if args.debug:
        for result in results:
            print_warning('Result: %s' % result)
    for tab_id, error in errors:
        if args.debug:
            print_error('%s: %s' % (tab_id, error))
        else:
            print_error('Could not %s media in %s; rerun with --debug for details' % (args.media_action, tab_id))
    if results:
        stdout_buffer_write(marshal(results))
    if errors:
        return 1


def set_tabs_muted(args):
    apis = create_clients_from_args(args)
    default_target = 'playing' if args.mute_value else 'active'
    tab_ids = resolve_control_tab_ids(apis, args, default_target)
    if not tab_ids:
        return 1

    action = 'Muting' if args.mute_value else 'Unmuting'
    log_tab_action(action, apis, tab_ids, args.debug)
    api = MultipleMediatorsAPI(apis)
    updates = [make_update(tabId=tab_id, muted=args.mute_value) for tab_id in tab_ids]
    results = api.update_tabs(updates)
    if args.debug:
        for result in results:
            print_warning('Result: %s' % result)
    stdout_buffer_write(marshal(results))


def get_words(args):
    # return tab.execute({javascript: "
    # [...new Set(document.body.innerText.match(/\w+/g))].sort().join('\n');
    # "})
    start = time.time()
    bruvtab_logger.info('Get words from tabs: %s, match_regex=%s, join_with=%s',
                       args.tab_ids, args.match_regex, args.join_with)
    apis = create_clients_from_args(args)
    tab_ids = resolve_tab_selectors(apis, args.tab_ids) if args.tab_ids else []
    if tab_ids is None:
        return 1
    api = MultipleMediatorsAPI(apis)
    words = api.get_words(tab_ids, args.match_regex, args.join_with)
    print('\n'.join(words))
    delta = time.time() - start
    # print('DELTA TOTAL', delta, file=sys.stderr)


def get_text_or_html(getter, args):
    tabs = getter(args.resolved_tab_ids, args.delimiter_regex, args.replace_with)

    if args.cleanup:
        pattern = re.compile(r'\s+')
        old_tabs = tabs
        tabs = []
        for line in old_tabs:
            tab_id, title, url, text = line.split('\t')
            text = re.sub(pattern, ' ', text)
            tabs.append('\t'.join([tab_id, title, url, text]))

    message = '\n'.join(tabs) + '\n'
    if args.tsv is None:
        stdout_buffer_write(message.encode('utf8'))
    else:
        with open(args.tsv, 'w', encoding='utf-8') as file_:
            file_.write(message)


def get_text(args):
    bruvtab_logger.info('Get text from tabs')
    apis = create_clients_from_args(args)
    args.resolved_tab_ids = resolve_tab_selectors(apis, args.tab_ids) if args.tab_ids else []
    if args.resolved_tab_ids is None:
        return 1
    api = MultipleMediatorsAPI(apis)
    return get_text_or_html(api.get_text, args)


def get_html(args):
    bruvtab_logger.info('Get html from tabs')
    apis = create_clients_from_args(args)
    args.resolved_tab_ids = resolve_tab_selectors(apis, args.tab_ids) if args.tab_ids else []
    if args.resolved_tab_ids is None:
        return 1
    api = MultipleMediatorsAPI(apis)
    return get_text_or_html(api.get_html, args)


def show_duplicates(args):
    # I'm not using uniq here because it's not easy to get duplicates
    # only by a single column. awk is much easier in this regard.
    # print('bruvtab list | sort -k3 | uniq -f2 -D | cut -f1 | bruvtab close')
    title_command = "bruvtab list | sort -k2 | awk -F$'\\t' '{ if (a[$2]++ > 0) print }' | cut -f1 | bruvtab close"
    url_command = "bruvtab list | sort -k3 | awk -F$'\\t' '{ if (a[$3]++ > 0) print }' | cut -f1 | bruvtab close"

    if stdout_supports_rich():
        stdout_console.print('Close duplicates by Title:', style='bold cyan')
        stdout_console.print(title_command, style='green')
        stdout_console.print()
        stdout_console.print('Close duplicates by URL:', style='bold cyan')
        stdout_console.print(url_command, style='green')
        return

    print("Close duplicates by Title:")
    print(title_command)
    print("")
    print("Close duplicates by URL:")
    print(url_command)


def _get_window_id(tab):
    ids, _title, _url = tab.split('\t')
    client_id, window_id, tab_id = ids.split('.')
    return '%s.%s' % (client_id, window_id)


def _print_available_windows(tabs, as_json=False, no_wrap=False):
    windows = []
    for key, group in groupby(sorted(tabs), _get_window_id):
        group = list(group)
        windows.append((key, len(group)))

    if as_json:
        print_json([{"window": key, "tabs": count} for key, count in windows])
        return

    if stdout_supports_rich():
        print_table(['Window', 'Tabs'], windows, right_aligned_columns={'Tabs'},
                    no_wrap=no_wrap)
        return

    for window_id, tab_count in windows:
        print('%s\t%s' % (window_id, tab_count))


def show_windows(args):
    bruvtab_logger.info('Showing windows')
    api = MultipleMediatorsAPI(create_clients_from_args(args))
    tabs = api.list_tabs([])
    _print_available_windows(tabs, args.json, args.no_wrap)


def show_clients(args):
    bruvtab_logger.info('Showing clients')
    clients = create_clients_from_args(args)

    if args.json:
        clients_json = [
            {
                "prefix": client._prefix,
                "host": client._host,
                "port": client._port,
                "pid": client._pid,
                "browser": client._browser,
            }
            for client in clients
        ]
        print_json(clients_json)
        return

    if stdout_supports_rich():
        print_table(
            ['Prefix', 'Host', 'Port', 'PID', 'Browser'],
            [
                [client._prefix, client._host, client._port, client._pid, client._browser]
                for client in clients
            ],
            right_aligned_columns={'Port', 'PID'},
            no_wrap=args.no_wrap,
        )
        return

    for client in clients:
        print(client)


def install_mediator(args):
    bruvtab_logger.info('Installing mediators')
    mediator_path = which('bruvtab_mediator')
    windows = is_windows()
    if windows:
        mediator_path = make_windows_path_double_sep(mediator_path)

    host_dirs = native_messaging_host_dirs()
    selected_browsers = host_dirs if args.browser == 'all' else (args.browser,)
    browsers_by_dir = {}
    for browser in selected_browsers:
        browsers_by_dir.setdefault(host_dirs[browser], browser)

    windows_registrations = {
        'firefox': register_native_manifest_windows_firefox,
        'chrome': register_native_manifest_windows_chrome,
        'brave': register_native_manifest_windows_brave,
    }

    for directory, browser in browsers_by_dir.items():
        if browser == 'firefox':
            filename = 'mediator/firefox_mediator.json'
        elif args.tests and browser in ('chromium', 'chrome'):
            filename = 'mediator/chromium_mediator_tests.json'
        else:
            filename = 'mediator/chromium_mediator.json'
        directory = os.path.expanduser(os.path.expandvars(directory))
        destination = os.path.join(directory, 'bruvtab_mediator.json')
        template = resources.files('bruvtab').joinpath(filename).read_text(encoding='utf8')
        manifest = template.replace(r'$PWD/bruvtab_mediator.py', mediator_path)
        bruvtab_logger.info('Installing template %s into %s', filename, destination)
        print_info('Installing mediator manifest %s' % destination)

        os.makedirs(directory, exist_ok=True)
        with open(destination, 'w', encoding='utf8') as file_:
            file_.write(manifest)

        if windows and browser in windows_registrations:
            windows_registrations[browser](destination)

    print_info('Firefox extension is bundled in the BruvTab package output.')
    print_info('Chrome extension is bundled in the BruvTab package output.')


def executejs(args):
    pass


def no_command(parser, args):
    print_error('No command has been specified')
    parser.print_help()
    return 1


def normalize_global_args(args):
    install_args = 'install' in args
    global_args = []
    remaining_args = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in ('--json', '-j'):
            global_args.append('--json')
            index += 1
            continue
        if arg == '--debug':
            global_args.append(arg)
            index += 1
            continue
        if arg == '--target':
            if index + 1 >= len(args):
                remaining_args.append(arg)
                index += 1
                continue
            global_args.extend([arg, args[index + 1]])
            index += 2
            continue
        if arg.startswith('--target='):
            global_args.append(arg)
            index += 1
            continue
        if arg in ('--client', '--browser') and not install_args:
            if index + 1 >= len(args):
                remaining_args.append(arg)
                index += 1
                continue
            global_args.extend(['--client', args[index + 1]])
            index += 2
            continue
        if (arg.startswith('--client=') or arg.startswith('--browser=')) and not install_args:
            _name, value = arg.split('=', 1)
            global_args.append('--client=%s' % value)
            index += 1
            continue
        if arg in ('--firefox', '--chrome', '--chromium', '--brave'):
            global_args.extend(['--client', arg[2:]])
            index += 1
            continue
        remaining_args.append(arg)
        index += 1
    return global_args + remaining_args


def add_global_arguments(parser, default=None):
    parser.add_argument('--target', dest='target_hosts', default=default,
                        help='Target hosts IP:Port')
    parser_client = parser.add_argument('--client', '--browser', dest='client_selector', default=default,
                                        help='Target client prefix or browser name')
    parser.add_argument('--firefox', dest='client_selector', action='store_const', const='firefox',
                        default=default, help='Target Firefox clients')
    parser.add_argument('--chrome', dest='client_selector', action='store_const', const='chrome',
                        default=default, help='Target Chrome clients')
    parser.add_argument('--chromium', dest='client_selector', action='store_const', const='chromium',
                        default=default, help='Target Chromium clients')
    parser.add_argument('--brave', dest='client_selector', action='store_const', const='brave',
                        default=default, help='Target Brave clients')
    parser.add_argument('-j', '--json', action='store_true', default=False if default is None else default,
                        help='Pretty JSON output (colored on terminals)')
    parser.add_argument('--debug', action='store_true', default=False if default is None else default,
                        help='Print debug details for command failures')
    parser.add_argument('--no-wrap', action='store_true', default=False if default is None else default,
                        help='Disable wrapping of table columns')
    return parser_client


def command_specific_args(args):
    """Return the non-None arguments of args that belong to the subcommand itself."""
    parser = ArgumentParser(add_help=False)
    add_global_arguments(parser)
    excluded = {'func', 'info', 'command'} | set(vars(parser.parse_args([])))
    return {k: v for k, v in vars(args).items() if v is not None and k not in excluded}


URL_PATTERN_EXAMPLE = "e.g. 'https://example.com/*', '*.example.com' or 'example.com/path/*'"
# Schemes written without '//', such as about:blank; 'localhost:8080' is a host with a port
OPAQUE_URL_SCHEMES = ('about', 'blob', 'data', 'javascript', 'mailto', 'urn', 'view-source')


def url_pattern(pattern: str) -> str:
    """Turn a -url argument into a valid browser match pattern.

    A missing scheme matches any scheme and a missing path matches any path,
    so 'example.com' becomes '*://example.com/*'.  A misplaced '*' in the
    host, which the browser would reject, is refused with an explanation.
    Anything else is left for the browser to judge.
    """
    if pattern == '<all_urls>':
        return pattern
    match = re.match(r'(\*|[A-Za-z][A-Za-z0-9+.-]*)://', pattern)
    if match:
        scheme, rest = match.group(1).lower(), pattern[match.end():]
    elif pattern.split(':', 1)[0].lower() in OPAQUE_URL_SCHEMES:
        return pattern
    else:
        scheme, rest = '*', pattern
    host, slash, path = rest.partition('/')
    if not host and scheme != 'file':
        raise ArgumentTypeError('invalid URL pattern %r: no host; %s' % (pattern, URL_PATTERN_EXAMPLE))
    name = host if host.startswith('[') else host.rsplit(':', 1)[0]  # without the port
    if '*' in name and name != '*' and ('*' in name[2:] or not name.startswith('*.')):
        raise ArgumentTypeError("invalid URL pattern %r: '*' in the host must be the whole host or its "
                                "start, as in '*.example.org' (which also matches example.org)" % pattern)
    return '%s://%s/%s' % (scheme, host, path if slash else '*')


def add_tab_query_arguments(parser):
    """Add the chrome.tabs.query filters (+/-flag, -url, ...) to a parser using prefix_chars='-+'."""
    parser.add_argument('+active', action='store_const', const=True, default=None,
                                   help='tabs are active in their windows')
    parser.add_argument('-active', action='store_const', const=False, default=None,
                                   help='tabs are not active in their windows')
    parser.add_argument('+pinned', action='store_const', const=True, default=None,
                                   help='tabs are pinned')
    parser.add_argument('-pinned', action='store_const', const=False, default=None,
                                   help='tabs are not pinned')
    parser.add_argument('+audible', action='store_const', const=True, default=None,
                                   help='tabs are audible')
    parser.add_argument('-audible', action='store_const', const=False, default=None,
                                   help='tabs are not audible')
    parser.add_argument('+muted', action='store_const', const=True, default=None,
                                   help='tabs are muted')
    parser.add_argument('-muted', action='store_const', const=False, default=None,
                                   help='tabs not are muted')
    parser.add_argument('+highlighted', action='store_const', const=True, default=None,
                                   help='tabs are highlighted')
    parser.add_argument('-highlighted', action='store_const', const=False, default=None,
                                   help='tabs not are highlighted')
    parser.add_argument('+discarded', action='store_const', const=True, default=None,
                                   help='tabs are discarded i.e. unloaded from memory but still visible in the tab strip.')
    parser.add_argument('-discarded', action='store_const', const=False, default=None,
                                   help='tabs are not discarded i.e. unloaded from memory but still visible in the tab strip.')
    parser.add_argument('+autoDiscardable', action='store_const', const=True, default=None,
                                   help='tabs can be discarded automatically by the browser when resources are low.')
    parser.add_argument('-autoDiscardable', action='store_const', const=False, default=None,
                                   help='tabs cannot be discarded automatically by the browser when resources are low.')
    parser.add_argument('+currentWindow', action='store_const', const=True, default=None,
                                   help='tabs are in the current window.')
    parser.add_argument('-currentWindow', action='store_const', const=False, default=None,
                                   help='tabs are not in the current window.')
    parser.add_argument('+lastFocusedWindow', action='store_const', const=True, default=None,
                                   help='tabs are in the last focused window.')
    parser.add_argument('-lastFocusedWindow', action='store_const', const=False, default=None,
                                   help='tabs are not in the last focused window.')
    parser.add_argument('+windowFocused', action='store_const', const=True, default=None,
                                   help='tabs are in the focused window.')
    parser.add_argument('-windowFocused', action='store_const', const=False, default=None,
                                   help='tabs are not in the focused window.')
    parser.add_argument('-status', type=str, choices=['loading', 'complete'],
                                   help='whether the tabs have completed loading i.e. loading or complete.')
    parser.add_argument('-title', type=str,
                                   help='match page titles against a pattern.')
    parser.add_argument('-url', type=url_pattern, action='append',
                                   help='match tabs against one or more URL patterns, e.g. "example.com" '
                                        '(any scheme, any path), "*.example.com" (also subdomains) or '
                                        '"https://example.com/docs/*". Fragment identifiers are not matched. '
                                        'See https://developer.chrome.com/docs/extensions/develop/concepts/match-patterns')
    parser.add_argument('-windowId', type=int,
                                   help='the ID of the parent window, or windows.WINDOW_ID_CURRENT for the current window.')
    parser.add_argument('-windowType', type=str, choices=['normal', 'popup', 'panel', 'app', 'devtools'],
                                   help='the type of window the tabs are in.')
    parser.add_argument('-index', type=int,
                                   help='the position of the tabs within their windows.')
    parser.add_argument('-info', type=str,
                                   help='the queryInfo parameter as outlined here: https://developer.chrome.com/extensions/tabs#method-query. '
                                        'All other query arguments are ignored if this argument is present, '
                                        'except --playing and --muted of the "close" command.')


def add_tab_group_properties(parser, *, require_title=False):
    parser.add_argument('--title', required=require_title, help='Visible name of the tab group')
    parser.add_argument('--color', choices=('grey', 'blue', 'red', 'yellow', 'green',
                                           'pink', 'purple', 'cyan', 'orange'))
    state = parser.add_mutually_exclusive_group()
    state.add_argument('--collapsed', dest='collapsed', action='store_const', const=True)
    state.add_argument('--expanded', dest='collapsed', action='store_const', const=False)


def build_parser():
    parser = ArgumentParser(
        formatter_class=make_help_formatter,
        description='bruvtab (bruvtab = Browser Tabs) is a command-line tool that helps you manage '
                    'browser tabs. It can help you list, close, reorder, open and activate '
                    'your tabs.')

    parser_client = add_global_arguments(parser)

    subparsers = parser.add_subparsers(dest='command')
    parser.set_defaults(func=partial(no_command, parser))

    parser_move_tabs = subparsers.add_parser(
        'move',
        help='Move tabs around. This command lists available tabs and runs '
             'the editor. In the editor you can 1) reorder tabs -- tabs will '
             'be moved in the browser 2) delete tabs -- tabs will be closed '
             '3) change window ID of the tabs -- tabs will be moved to '
             'specified windows')
    parser_move_tabs.set_defaults(func=move_tabs)

    parser_list_tabs = subparsers.add_parser(
        'list',
        aliases=['tabs'],
        help='List available tabs. The command will request all available clients '
             '(browser plugins, mediators), and will display browser tabs in the '
             'following format: '
             '"<prefix>.<window_id>.<tab_id><Tab>Page title<Tab>URL"')
    parser_list_tabs.set_defaults(func=list_tabs)
    parser_list_tabs.add_argument('selectors', type=str, nargs='*',
                                  help='Optional title or URL fragments to match')
    parser_list_tabs.add_argument('--playing', action='store_true', default=False,
                                  help='Only list tabs that are currently audible')
    parser_list_tabs.add_argument('--muted', action='store_true', default=False,
                                  help='Only list tabs that are muted')

    parser_tab_groups = subparsers.add_parser('group', help='Manage native browser tab groups')
    group_actions = parser_tab_groups.add_subparsers(dest='group_action', required=True)
    parser_tab_groups.set_defaults(func=manage_tab_groups)
    group_create = group_actions.add_parser('create', help='Create a named group from tab IDs')
    group_ungroup = group_actions.add_parser('ungroup', help='Remove tabs from groups')
    for group_action in (group_create, group_ungroup):
        group_action.add_argument('tab_ids', nargs='*', help='Tab IDs from arguments or stdin').completer = complete_tab_ids
        group_action.add_argument('--per-window', action='store_true',
                                  help='Process tabs from each window separately')
    add_tab_group_properties(group_create, require_title=True)
    group_create.add_argument('--dry-run', action='store_true',
                              help='Show selected tabs and proposed groups without changing them')
    group_list = group_actions.add_parser('list', help='List native tab groups')
    group_list.add_argument('--window', help='Restrict listing to <client>.<window>')
    group_update = group_actions.add_parser('update', help='Rename, color, expand or collapse a group')
    group_update.add_argument('group_id', help='Group ID from group list')
    add_tab_group_properties(group_update)

    parser_close_tabs = subparsers.add_parser(
        'close',
        help='Close specified tab IDs. Tab IDs should be in the following format: '
             '"<prefix>.<window_id>.<tab_id>". You can use "list" command to obtain '
             'tab IDs (first column). Alternatively select tabs with the same filters '
             'as "query" (-url, -title, +pinned, ...); use "query" to preview the match',
        prefix_chars='-+')
    parser_close_tabs.set_defaults(func=close_tabs)
    parser_close_tabs_ids = parser_close_tabs.add_argument('tab_ids', type=str, nargs='*',
                                                           help='Tab IDs to close')
    parser_close_tabs.add_argument('--playing', action='store_true', default=False,
                                   help='Close the currently audible tabs (that match the other filters, if any)')
    parser_close_tabs.add_argument('--muted', dest='close_muted', action='store_true', default=False,
                                   help='Close the muted tabs (that match the other filters, if any)')
    add_tab_query_arguments(parser_close_tabs)

    parser_activate_tab = subparsers.add_parser(
        'activate',
        help='Activate given tab ID. Tab ID should be in the following format: '
             '"<prefix>.<window_id>.<tab_id>"')
    parser_activate_tab.set_defaults(func=activate_tab)
    parser_activate_tab_id = parser_activate_tab.add_argument('tab_id', type=str, nargs='?',
                                                              help='Tab ID to activate')
    parser_activate_tab.add_argument('--focused', action='store_const', const=True, default=None,
                                     help='make browser focused after tab activation (default: False)')
    parser_activate_tab.add_argument('--playing', action='store_true', default=False,
                                     help='Activate the first currently audible tab')

    parser_active_tab = subparsers.add_parser(
        'active',
        help='Display active tab for each client/window in the following format: '
             '"<prefix>.<window_id>.<tab_id>"')
    parser_active_tab.set_defaults(func=show_active_tabs)

    def add_media_target_arguments(command_parser):
        tab_arg = command_parser.add_argument('tab', type=str, nargs='?',
                                              help='Optional tab ID, title, or URL fragment to target')
        command_parser.add_argument('--playing', action='store_true', default=False,
                                    help='Target the first currently audible tab')
        command_parser.add_argument('--muted', dest='target_muted', action='store_true', default=False,
                                    help='Target the first muted tab')
        return tab_arg

    parser_play = subparsers.add_parser(
        'play',
        help='Play audio/video elements in a tab. Defaults to active tabs.')
    parser_play.set_defaults(func=control_media, media_action='play')
    parser_play_tab = add_media_target_arguments(parser_play)

    parser_pause = subparsers.add_parser(
        'pause',
        help='Pause audio/video elements in a tab. Defaults to the first currently audible tab.')
    parser_pause.set_defaults(func=control_media, media_action='pause')
    parser_pause_tab = add_media_target_arguments(parser_pause)

    parser_mute = subparsers.add_parser(
        'mute',
        help='Mute a browser tab. Defaults to the first currently audible tab.')
    parser_mute.set_defaults(func=set_tabs_muted, mute_value=True)
    parser_mute_tab = add_media_target_arguments(parser_mute)

    parser_unmute = subparsers.add_parser(
        'unmute',
        help='Unmute a browser tab. Defaults to active tabs.')
    parser_unmute.set_defaults(func=set_tabs_muted, mute_value=False)
    parser_unmute_tab = add_media_target_arguments(parser_unmute)

    parser_screenshot = subparsers.add_parser(
        'screenshot',
        help="Return base64 screenshot in json object with keys: 'data' (base64 png), "
             "'tab' (tab id of visible tab), 'window' (window id of visible tab), "
             "'api' (prefix of client api). Optionally target a specific tab ID.")
    parser_screenshot.set_defaults(func=screenshot)
    parser_screenshot_tab = parser_screenshot.add_argument('tab', type=str, nargs='?',
                                                           help='Optional tab ID, title, or URL fragment to capture')
    parser_screenshot.add_argument('--raw', action='store_true', default=False,
                                   help='Output raw image bytes to stdout')
    parser_screenshot.add_argument('--wait', type=float, default=0,
                                   help='Wait time in seconds before taking the screenshot')
    parser_screenshot.add_argument('--full-page', action='store_true',
                                   help='Capture the full page (Chromium only; requires a tab)')

    parser_pdf = subparsers.add_parser('pdf', help='Save a Chromium tab as PDF')
    parser_pdf_tab = parser_pdf.add_argument('tab', help='Tab ID, title, or URL fragment')
    parser_pdf.add_argument('-o', '--output', help='Output file (defaults to stdout)')
    parser_pdf.set_defaults(func=debug_pdf)

    parser_debug_tabs = []
    for command in ('console', 'network'):
        parser_debug = subparsers.add_parser(command, help='Watch tab %s events (Chromium)' % command)
        parser_debug_tabs.append(parser_debug.add_argument('tab', help='Tab ID, title, or URL fragment'))
        parser_debug.add_argument('--duration', type=float, default=0,
                                  help='Stop after this many seconds (default: until Ctrl-C)')
        parser_debug.set_defaults(func=debug_watch, debug_mode=command)

    parser_search_tabs = subparsers.add_parser(
        'search',
        help='Search across your indexed tabs using sqlite fts5 plugin.')
    parser_search_tabs.set_defaults(func=search_tabs)
    parser_search_tabs.add_argument('--sqlite', type=str, default=in_temp_dir('tabs.sqlite'),
                                    help='sqlite DB filename')
    parser_search_tabs.add_argument('query', type=str, help='Search query')

    parser_query_tabs = subparsers.add_parser(
        'query',
        help='Filter tabs using chrome.tabs api.',
        prefix_chars='-+')
    parser_query_tabs.set_defaults(func=query_tabs)
    add_tab_query_arguments(parser_query_tabs)

    parser_index_tabs = subparsers.add_parser(
        'index',
        help="Index the text from browser's tabs. Text is put into sqlite fts5 table.")
    parser_index_tabs.set_defaults(func=index_tabs)
    parser_index_tabs_ids = parser_index_tabs.add_argument('tab_ids', type=str, nargs='*',
                                                           help='Tab IDs to get text from')
    parser_index_tabs.add_argument('--sqlite', type=str, default=in_temp_dir('tabs.sqlite'),
                                   help='sqlite DB filename')
    parser_index_tabs.add_argument('--tsv', type=str, default=None,
                                   help='get text from tabs and index the results')
    parser_index_tabs.add_argument(
        '--delimiter-regex', type=str, default=DEFAULT_GET_TEXT_DELIMITER_REGEX,
        help='Regex that is used to match delimiters in the page text')
    parser_index_tabs.add_argument(
        '--replace-with', type=str, default=DEFAULT_GET_TEXT_REPLACE_WITH,
        help='String that is used to replaced matched delimiters')

    parser_new_tab = subparsers.add_parser(
        'new',
        help='Open new tab with the Google search results of the arguments that follow. '
             'One positional argument is required: <prefix>.<window_id> OR <client>. '
             'If window_id is not specified, URL will be opened in the active window of the specifed client')
    parser_new_tab.set_defaults(func=new_tab)
    parser_new_tab_target = parser_new_tab.add_argument(
        'prefix_window_id', type=str,
        help='Client prefix and (optionally) window id, e.g. b.20')
    parser_new_tab.add_argument('query', type=str, nargs='*',
                                help='Query to search for in Google')

    parser_open_urls = subparsers.add_parser(
        'open',
        help='Open URLs from arguments or stdin (one URL per line). The optional '
             'first argument is <prefix>.<window_id> OR <client>. If window_id is '
             'not specified, URLs will be opened in the active window of the '
             'specified client. If no client is specified, the first ready client is '
             'used. If window_id is 0, URLs will be opened in new window.')
    parser_open_urls.set_defaults(func=open_urls)
    parser_open_urls_args = parser_open_urls.add_argument('open_args', type=str, nargs='*',
                                                          help='Optional client/window followed by URLs')

    parser_navigate_urls = subparsers.add_parser(
        'navigate',
        help='Navigate to URLs. There are two ways to specify tab ids and URLs: '
             '1. stdin: lines with pairs of "tab_id<tab>url" '
             '2. arguments: bruvtab navigate <tab_id> "<url>", e.g. bruvtab navigate b.20.1 "https://google.com". '
             'Stdin has the priority.')
    parser_navigate_urls.set_defaults(func=navigate_urls)
    parser_navigate_urls_tab = parser_navigate_urls.add_argument('tab_id', type=str, help='Tab id e.g. b.20.130')
    parser_navigate_urls.add_argument('url', type=str, help='URL to navigate to')

    parser_update_tabs = subparsers.add_parser(
        'update',
        help='Update tabs state, e.g. URL. There are two ways to specify updates: '
             '1. stdin, pass JSON of the form: '
             '[{"tab_id": "b.20.130", "properties": {"url": "http://www.google.com"}}] '
             'Where "properties" can be anything defined here: '
             'https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/API/tabs/update. '
             '2. arguments, e.g.: bruvtab update -tabId b.1.862 -url="http://www.google.com" +muted',
        prefix_chars='-+')
    parser_update_tabs.set_defaults(func=update_tabs)
    parser_update_tabs_tab = parser_update_tabs.add_argument('-tabId', type=str,
                                                             help='tab id to apply updates to')
    parser_update_tabs.add_argument('-url', type=str,
                                    help='a URL to navigate the tab to. JavaScript URLs are not supported')
    parser_update_tabs.add_argument('-openerTabId', type=str,
                                    help='the ID of the tab that opened this tab. If specified, the opener tab must be in the same window as this tab')
    parser_update_tabs.add_argument('+active', action='store_const', const=True, default=None,
                                    help='make tab active')
    parser_update_tabs.add_argument('-active', action='store_const', const=False, default=None,
                                    help='does nothing')
    parser_update_tabs.add_argument('+autoDiscardable', action='store_const', const=True, default=None,
                                    help='whether the tab should be discarded automatically by the browser when resources are low')
    parser_update_tabs.add_argument('-autoDiscardable', action='store_const', const=False, default=None,
                                    help='whether the tab should be discarded automatically by the browser when resources are low')
    parser_update_tabs.add_argument('+highlighted', action='store_const', const=True, default=None,
                                    help='adds the tab to the current selection')
    parser_update_tabs.add_argument('-highlighted', action='store_const', const=False, default=None,
                                    help='removes the tab from the current selection')
    parser_update_tabs.add_argument('+muted', action='store_const', const=True, default=None,
                                    help='mute tab')
    parser_update_tabs.add_argument('-muted', action='store_const', const=False, default=None,
                                    help='unmute tab')
    parser_update_tabs.add_argument('+pinned', action='store_const', const=True, default=None,
                                    help='pin tab')
    parser_update_tabs.add_argument('-pinned', action='store_const', const=False, default=None,
                                    help='unpin tab')
    parser_update_tabs.add_argument('-info', type=str,
                                    help='JSON in the following format: '
                                         'bruvtab update -info \'[{"tab_id": "b.20.130", "properties": {"url": "http://www.google.com"}}]\'. '
                                         'All other update arguments are ignored if this argument is present.')

    parser_get_words = subparsers.add_parser(
        'words',
        help='Show sorted unique words from all active tabs of all clients or from '
             'specified tabs. This is a helper for webcomplete plugin that helps complete '
             'words from the browser')
    parser_get_words.set_defaults(func=get_words)
    parser_get_words_ids = parser_get_words.add_argument('tab_ids', type=str, nargs='*',
                                                         help='Tab IDs to get words from')
    parser_get_words.add_argument(
        '--match-regex', type=str, default=DEFAULT_GET_WORDS_MATCH_REGEX,
        help='Regex that is used to match words in the page text')
    parser_get_words.add_argument(
        '--join-with', type=str, default=DEFAULT_GET_WORDS_JOIN_WITH,
        help='String that is used to join matched words')

    parser_get_text = subparsers.add_parser(
        'text',
        help='Show text from all tabs or from specified tabs')
    parser_get_text.set_defaults(func=get_text)
    parser_get_text_ids = parser_get_text.add_argument('tab_ids', type=str, nargs='*',
                                                       help='Tab IDs to get text from')
    parser_get_text.add_argument('--tsv', type=str, default=None,
                                 help='tsv file to save results to')
    parser_get_text.add_argument('--cleanup', action='store_true',
                                 default=False,
                                 help='force removal of extra whitespace')
    parser_get_text.add_argument(
        '--delimiter-regex', type=str, default=DEFAULT_GET_TEXT_DELIMITER_REGEX,
        help='Regex that is used to match delimiters in the page text')
    parser_get_text.add_argument(
        '--replace-with', type=str, default=DEFAULT_GET_TEXT_REPLACE_WITH,
        help='String that is used to replaced matched delimiters')

    parser_get_html = subparsers.add_parser(
        'html',
        help='Show html from all tabs or from specified tabs')
    parser_get_html.set_defaults(func=get_html)
    parser_get_html_ids = parser_get_html.add_argument('tab_ids', type=str, nargs='*',
                                                       help='Tab IDs to get text from')
    parser_get_html.add_argument('--tsv', type=str, default=None,
                                 help='tsv file to save results to')
    parser_get_html.add_argument('--cleanup', action='store_true',
                                 default=False,
                                 help='force removal of extra whitespace')
    parser_get_html.add_argument(
        '--delimiter-regex', type=str, default=DEFAULT_GET_HTML_DELIMITER_REGEX,
        help='Regex that is used to match delimiters in the page text')
    parser_get_html.add_argument(
        '--replace-with', type=str, default=DEFAULT_GET_HTML_REPLACE_WITH,
        help='String that is used to replaced matched delimiters')

    parser_show_duplicates = subparsers.add_parser(
        'dup',
        help='Display reminder on how to show duplicate tabs using command-line tools')
    parser_show_duplicates.set_defaults(func=show_duplicates)

    parser_show_windows = subparsers.add_parser(
        'windows',
        help='Display available prefixes and window IDs, along with the number of tabs in every window')
    parser_show_windows.set_defaults(func=show_windows)

    parser_show_clients = subparsers.add_parser(
        'clients',
        help='Display available browser clients (mediators), their prefixes and address (host:port), '
             'native app PIDs, and browser names')
    parser_show_clients.set_defaults(func=show_clients)

    parser_install_mediator = subparsers.add_parser(
        'install',
        help='Configure browser settings to use bruvtab mediator (native messaging app)')
    parser_install_mediator.add_argument(
        '--browser', choices=['all', 'chrome', 'chromium', 'firefox', 'brave'],
        default='chrome',
        help='Install mediator only for the specified browser (default: chrome)'
    )
    parser_install_mediator.add_argument('--tests', action='store_true',
                                         default=False,
                                         help='install testing version of '
                                              'manifest for chromium')
    parser_install_mediator.set_defaults(func=install_mediator)

    subparser_clients = []
    seen_subparsers = set()
    for subparser_name, subparser in subparsers.choices.items():
        if subparser_name == 'install' or id(subparser) in seen_subparsers:
            continue
        seen_subparsers.add(id(subparser))
        subparser_clients.append(add_global_arguments(subparser, default=SUPPRESS))

    for client_action in [parser_client] + subparser_clients:
        client_action.completer = complete_clients
    parser_close_tabs_ids.completer = complete_tab_ids
    parser_activate_tab_id.completer = complete_tab_ids
    parser_play_tab.completer = complete_tab_ids
    parser_pause_tab.completer = complete_playing_tab_ids
    parser_mute_tab.completer = complete_playing_tab_ids
    parser_unmute_tab.completer = complete_tab_ids
    parser_screenshot_tab.completer = complete_tab_ids
    parser_pdf_tab.completer = complete_tab_ids
    for debug_tab in parser_debug_tabs:
        debug_tab.completer = complete_tab_ids
    parser_index_tabs_ids.completer = complete_tab_ids
    parser_new_tab_target.completer = complete_client_or_window
    parser_open_urls_args.completer = complete_open_args
    parser_navigate_urls_tab.completer = complete_tab_ids
    parser_update_tabs_tab.completer = complete_tab_ids
    parser_get_words_ids.completer = complete_tab_ids
    parser_get_text_ids.completer = complete_tab_ids
    parser_get_html_ids.completer = complete_tab_ids

    return parser


def parse_args(args):
    parser = build_parser()
    argcomplete.autocomplete(parser, validator=completion_validator)
    args = normalize_global_args(args)
    return parser.parse_args(args)


def run_commands(args):
    args = parse_args(args)
    result = 0
    try:
        result = args.func(args)
    except BrokenPipeError:
        pass
    except QueryError as e:
        print_error(str(e))
        result = 1
    return result


def main():
    exit(run_commands(sys.argv[1:]))


if __name__ == '__main__':
    main()
