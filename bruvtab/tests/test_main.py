from argparse import Namespace
from io import StringIO
from string import ascii_letters
from time import sleep
from typing import List
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from urllib.error import HTTPError

from rich.console import Console
from rich.json import JSON

from bruvtab.api import MultipleMediatorsAPI
from bruvtab.api import SingleMediatorAPI
from bruvtab.env import http_iface
from bruvtab.env import min_http_port
from bruvtab.files import in_temp_dir
from bruvtab.files import spit
from bruvtab.inout import get_available_tcp_port
from bruvtab.main import create_clients
from bruvtab.main import build_parser
from bruvtab.main import complete_clients
from bruvtab.main import complete_client_or_window
from bruvtab.main import complete_open_args
from bruvtab.main import complete_playing_tab_ids
from bruvtab.main import complete_tab_ids
from bruvtab.main import completion_validator
from bruvtab.main import parse_args
from bruvtab.main import print_json
from bruvtab.main import run_commands
from bruvtab.mediator.http_server import MediatorHttpServer
from bruvtab.mediator.remote_api import default_remote_api
from bruvtab.mediator.transport import Transport
from bruvtab.tests.utils import assert_file_absent
from bruvtab.tests.utils import assert_file_contents
from bruvtab.tests.utils import assert_file_not_empty
from bruvtab.tests.utils import assert_sqlite3_table_contents
from bruvtab.utils import encode_query


AUDIBLE_QUERY = encode_query('{"audible": true}')
MUTED_QUERY = encode_query('{"muted": true}')


class MockedLoggingTransport(Transport):
    def __init__(self):
        self._sent = []
        self._received = []

    def reset(self):
        self._sent = []
        self._received = []

    @property
    def sent(self):
        return self._sent

    @property
    def received(self):
        return self._received

    def received_extend(self, values) -> None:
        for value in values:
            self._received.append(value)

    def send(self, message) -> None:
        self._sent.append(message)

    def recv(self):
        if self._received:
            return self._received.pop(0)

    def close(self):
        pass


class MockedMediator:
    def __init__(self, prefix='a', port=None, remote_api=None):
        self.transport = MockedLoggingTransport()
        self.remote_api = default_remote_api(self.transport) if remote_api is None else remote_api
        self.port = get_available_tcp_port() if port is None else port
        for _attempt in range(10):
            try:
                self.server = MediatorHttpServer(http_iface(), self.port, self.remote_api, 0.050)
                break
            except OSError:
                self.port = get_available_tcp_port(start=self.port + 1)
        else:
            raise RuntimeError('Could not allocate a port for MockedMediator')
        self.thread = self.server.run.in_thread()
        self.transport.received_extend(['mocked'])
        self.api = SingleMediatorAPI(prefix, port=self.port, startup_timeout=1)
        expected_browser = getattr(remote_api, 'browser', 'mocked')
        assert self.api.browser == expected_browser
        self.transport.reset()

    def join(self):
        self.server.shutdown()
        self.thread.join()

    def __enter__(self):
        return self

    def __exit__(self, type_, value, tb):
        self.join()


class DummyBrowserRemoteAPI:
    """
    Dummy version of browser API for integration smoke tests.
    """
    def __init__(self, browser='mocked'):
        self.browser = browser

    def list_tabs(self):
        return ['1.1\ttitle\turl']

    def query_tabs(self, query_info: str):
        raise NotImplementedError()

    def move_tabs(self, move_triplets: str):
        raise NotImplementedError()

    def open_urls(self, urls: List[str], window_id=None):
        raise NotImplementedError()

    def close_tabs(self, tab_ids: str):
        raise NotImplementedError()

    def new_tab(self, query):
        raise NotImplementedError()

    def activate_tab(self, tab_id: int, focused: bool):
        raise NotImplementedError()

    def get_active_tabs(self) -> str:
        return '1.1'

    def media_control(self, window_id: int, tab_id: int, action: str):
        return ['%s.%s\t%s\t0\t0' % (window_id, tab_id, action)]

    def get_words(self, tab_id, match_regex, join_with):
        return ['a', 'b']

    def get_text(self, delimiter_regex, replace_with, tab_id=None):
        return ['1.1\ttitle\turl\tbody']

    def get_html(self, delimiter_regex, replace_with, tab_id=None):
        return ['1.1\ttitle\turl\t<body>some body</body>']

    def get_screenshot(self, tab_id=None):
        return {'tab': 1, 'window': 1, 'data': 'data:image/png;base64,'}

    def get_browser(self):
        return self.browser


def run_mocked_mediators(count, default_port_offset, delay):
    """
    How to run:

    python -c 'from bruvtab.tests.test_main import run_mocked_mediators as run; run(3, 0, 0)'
    python -c 'from bruvtab.tests.test_main import run_mocked_mediators as run; run(count=3, default_port_offset=10, delay=0)'
    """
    assert count > 0
    print('Creating %d mediators' % count)
    start_port = min_http_port() + default_port_offset
    ports = range(start_port, start_port + count)
    mediators = [MockedMediator(letter, port, DummyBrowserRemoteAPI())
                 for i, letter, port in zip(range(count), ascii_letters, ports)]
    sleep(delay)
    print('Ready')
    for mediator in mediators:
        print(mediator.port)
    mediators[0].thread.join()


def run_mocked_mediator_current_thread(port):
    """
    How to run:

    python -c 'from bruvtab.tests.test_main import run_mocked_mediator_current_thread as run; run(4635)'
    """
    remote_api = DummyBrowserRemoteAPI()
    port = get_available_tcp_port() if port is None else port
    server = MediatorHttpServer(http_iface(), port, remote_api, 0.050)
    server.run.here()


class WithMediator(TestCase):
    def setUp(self):
        self.mediator = MockedMediator('a')

    def tearDown(self):
        self.mediator.join()

    def _run_commands(self, commands):
        with patch('bruvtab.main.get_mediator_ports') as mocked:
            mocked.side_effect = [range(self.mediator.port, self.mediator.port + 1)]
            return run_commands(commands)

    def _assert_init(self):
        """Pop get_browser commands from the beginning until we have none."""
        expected = {'name': 'get_browser'}
        popped = 0
        while self.mediator.transport.sent:
            if expected != self.mediator.transport.sent[0]:
                break
            self.mediator.transport.sent.pop(0)
            popped += 1
        assert popped > 0, 'Expected to pop at least one get_browser command'


class TestCreateClients(WithMediator):
    def test_default_target_hosts(self):
        with patch('bruvtab.main.get_mediator_ports') as mocked:
            mocked.side_effect = [range(self.mediator.port, self.mediator.port + 1)]
            clients = create_clients()
        assert 1 == len(clients)
        assert self.mediator.port == clients[0]._port

    def test_one_custom_target_hosts(self):
        clients = create_clients('127.0.0.1:%d' % self.mediator.port)
        assert 1 == len(clients)
        assert self.mediator.port == clients[0]._port

    def test_two_custom_target_hosts(self):
        clients = create_clients('127.0.0.1:%d,localhost:%d' %
                                 (self.mediator.port, self.mediator.port))
        assert 2 == len(clients)
        assert self.mediator.port == clients[0]._port
        assert self.mediator.port == clients[1]._port

    def test_custom_target_hosts_can_be_filtered_by_prefix(self):
        clients = create_clients(
            '127.0.0.1:%d,localhost:%d' % (self.mediator.port, self.mediator.port),
            'b',
        )
        assert 1 == len(clients)
        assert clients[0]._prefix == 'b.'

    def test_custom_target_hosts_can_be_filtered_by_browser(self):
        other = MockedMediator('b', remote_api=DummyBrowserRemoteAPI('chrome/chromium'))
        self.addCleanup(other.join)
        clients = create_clients(
            '127.0.0.1:%d,localhost:%d' % (self.mediator.port, other.port),
            'chromium',
        )
        assert 1 == len(clients)
        assert clients[0]._prefix == 'b.'


class TestActivate(WithMediator):
    def test_activate_ok(self):
        self._run_commands(['activate', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'activate_tab', 'tab_id': 2, 'focused': False}
        ]

    def test_activate_focused_ok(self):
        self._run_commands(['activate', '--focused', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'activate_tab', 'tab_id': 2, 'focused': True}
        ]

    def test_activate_playing_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tPlaying\thttps://example.com'],
        ])

        self._run_commands(['activate', '--playing'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'activate_tab', 'tab_id': 2, 'focused': False},
        ]

    def test_activate_playing_reports_no_match(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['activate', '--playing'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
        ]
        print_error.assert_called_once_with('No currently playing tabs found')
        assert result == 1


class TestQueryUpdate(WithMediator):
    def test_query_sends_only_query_keys(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tTicket\thttps://ticket.example.com/'],
        ])

        with patch('sys.stdout', new_callable=StringIO) as stdout:
            self._run_commands(['--no-wrap', 'query', '--debug', '-url', 'https://ticket.example.com/*', '+pinned'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs',
             'query_info': encode_query('{"pinned": true, "url": ["https://ticket.example.com/*"]}')},
        ]
        assert stdout.getvalue() == 'a.1.2\tTicket\thttps://ticket.example.com/\n'

    def test_update_sends_only_update_keys(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.read_stdin', return_value=''), \
                patch('bruvtab.main.stdout_buffer_write'):
            self._run_commands(['--no-wrap', 'update', '--debug', '-tabId', 'a.1.2', '+pinned'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'pinned': True}}]},
        ]

    def test_update_info_accepts_single_object(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.read_stdin', return_value=''), \
                patch('bruvtab.main.stdout_buffer_write'):
            self._run_commands(['update', '-info', '{"tab_id": "a.1.2", "properties": {"pinned": true}}'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'pinned': True}}]},
        ]

    def test_close_with_query_filters_closes_matching_tabs(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tTicket\thttps://ticket.example.com/'],
            'OK',
        ])

        self._run_commands(['close', '-url', 'https://ticket.example.com/*', '+pinned', '--debug'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs',
             'query_info': encode_query('{"pinned": true, "url": ["https://ticket.example.com/*"]}')},
            {'name': 'close_tabs', 'tab_ids': [2]},
        ]

    def test_close_with_query_filters_reports_no_match(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '-title', 'nothing'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': encode_query('{"title": "nothing"}')},
        ]
        print_error.assert_called_once_with('No matching tabs found')
        assert result == 1

    def test_close_rejects_tab_ids_with_query_filters(self):
        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '+pinned', 'a.1.2'])

        print_error.assert_called_once_with('Specify either tab IDs or query filters, not both')
        assert result == 1

    def test_close_muted_flag_still_queries_muted_tabs(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tTicket\thttps://ticket.example.com/'],
            'OK',
        ])

        self._run_commands(['close', '--muted'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
            {'name': 'close_tabs', 'tab_ids': [2]},
        ]

    def test_close_playing_flag_combines_with_query_filters(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tVideo\thttps://video.example.com/watch'],
            'OK',
        ])

        self._run_commands(['close', '--playing', '-url', 'https://video.example.com/*'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs',
             'query_info': encode_query('{"url": ["https://video.example.com/*"], "audible": true}')},
            {'name': 'close_tabs', 'tab_ids': [2]},
        ]

    def test_close_muted_flag_combines_with_query_filters(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '--muted', '-title', 'nothing'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': encode_query('{"title": "nothing", "muted": true}')},
        ]
        print_error.assert_called_once_with('No matching tabs found')
        assert result == 1

    def test_close_rejects_tab_ids_with_playing_flag(self):
        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '--playing', 'a.1.2'])

        print_error.assert_called_once_with('Specify either tab IDs or query filters, not both')
        assert result == 1

    def test_close_rejects_tab_ids_with_muted_flag(self):
        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '--muted', 'a.1.2'])

        print_error.assert_called_once_with('Specify either tab IDs or query filters, not both')
        assert result == 1

    def test_close_playing_and_muted_flags_close_tabs_that_are_both(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tVideo\thttps://video.example.com/watch'],
            'OK',
        ])

        self._run_commands(['close', '--playing', '--muted'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': encode_query('{"audible": true, "muted": true}')},
            {'name': 'close_tabs', 'tab_ids': [2]},
        ]

    def test_close_playing_flag_combines_with_info(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tVideo\thttps://video.example.com/watch'],
            'OK',
        ])

        self._run_commands(['close', '--playing', '-info', '{"pinned": false}'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': encode_query('{"pinned": false, "audible": true}')},
            {'name': 'close_tabs', 'tab_ids': [2]},
        ]

    def test_close_flag_with_non_object_info_reports_error(self):
        for info in ('[]', 'null', '"x"', '{bad'):
            with patch('bruvtab.main.print_error') as print_error:
                result = self._run_commands(['close', '--playing', '-info', info])

            print_error.assert_called_once_with('-info must be a JSON object')
            assert result == 1

    def test_close_playing_flag_reports_no_playing_tabs(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '--playing'])

        print_error.assert_called_once_with('No currently playing tabs found')
        assert result == 1

    def test_close_audible_filter_reports_no_matching_tabs(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.print_error') as print_error:
            result = self._run_commands(['close', '+audible'])

        print_error.assert_called_once_with('No matching tabs found')
        assert result == 1

    def test_update_info_sends_parsed_json(self):
        self.mediator.transport.received_extend([
            'mocked',
            [],
        ])

        with patch('bruvtab.main.read_stdin', return_value=''), \
                patch('bruvtab.main.stdout_buffer_write'):
            self._run_commands(['update', '-info',
                                '[{"tab_id": "a.1.2", "properties": {"pinned": true}}]'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'pinned': True}}]},
        ]


class TestTabGroups(WithMediator):
    group = {'id': 7, 'windowId': 1, 'title': 'Reading', 'color': 'blue',
             'collapsed': False, 'tabCount': 2}

    def test_create_group_from_stdin_and_prints_prefixed_group_id(self):
        self.mediator.transport.received_extend(['mocked', {'ok': True, 'group': self.group}])
        with patch('bruvtab.main.read_stdin', return_value='a.1.2\na.1.3\n'), \
                patch('bruvtab.main.print_json') as output:
            result = self._run_commands(['group', 'create', '--title', 'Reading', '--color', 'blue', '--json'])

        assert result == 0
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'tab_group_command', 'action': 'create', 'window_id': 1, 'tab_ids': [2, 3],
             'properties': {'title': 'Reading', 'color': 'blue'}},
        ]
        output.assert_called_once_with([{**self.group, 'id': 'a.1.7'}])

    def test_mixed_windows_require_explicit_opt_in(self):
        self.mediator.transport.received_extend(['mocked'])
        with patch('bruvtab.main.print_error') as error:
            result = self._run_commands(['group', 'create', '--title', 'Reading', 'a.1.2', 'a.4.5'])

        assert result == 1
        assert '--per-window' in error.call_args.args[0]
        self._assert_init()
        assert self.mediator.transport.sent == []

    def test_per_window_dry_run_reads_live_tabs_without_grouping(self):
        self.mediator.transport.received_extend(['mocked', ['1.2\ttitle\turl'], ['4.5\ttitle\turl']])
        with patch('bruvtab.main.print_json') as output:
            result = self._run_commands(['group', 'create', '--title', 'Reading', '--per-window',
                                         '--dry-run', 'a.1.2', 'a.4.5', '--json'])

        assert result == 0
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': encode_query(
                '{"windowId": 1, "groupId": -1, "pinned": false}')},
            {'name': 'query_tabs', 'query_info': encode_query(
                '{"windowId": 4, "groupId": -1, "pinned": false}')},
        ]
        output.assert_called_once_with([
            {'window': 'a.1', 'tabs': ['a.1.2'], 'title': 'Reading'},
            {'window': 'a.4', 'tabs': ['a.4.5'], 'title': 'Reading'},
        ])

    def test_partial_create_reports_group_id_and_stops_per_window_operation(self):
        self.mediator.transport.received_extend(['mocked', {'ok': False, 'error': 'Could not name group', 'groupId': 7}])
        with patch('bruvtab.main.print_error') as error:
            result = self._run_commands(['group', 'create', '--title', 'Reading', '--per-window', 'a.1.2', 'a.4.5'])

        assert result == 1
        error.assert_called_once_with('a.1: Could not name group (created group a.1.7)')
        self._assert_init()
        assert len(self.mediator.transport.sent) == 1

    def test_list_update_and_ungroup_use_scoped_ids(self):
        command_cases = [
            (['list'], {'action': 'list'},
             {'groups': [self.group]}, [{**self.group, 'id': 'a.1.7'}]),
            (['list', '--window', 'a.1'], {'action': 'list', 'window_id': 1},
             {'groups': [self.group]}, [{**self.group, 'id': 'a.1.7'}]),
            (['update', 'a.1.7', '--expanded'],
             {'action': 'update', 'window_id': 1, 'group_id': 7, 'properties': {'collapsed': False}},
             {'group': self.group}, [{**self.group, 'id': 'a.1.7'}]),
            (['ungroup', 'a.1.2'], {'action': 'ungroup', 'window_id': 1, 'tab_ids': [2]},
             {'tabIds': [2]}, ['a.1.2']),
        ]
        for args, request, response, expected in command_cases:
            self.mediator.transport.reset()
            self.mediator.transport.received_extend(['mocked', {'ok': True, **response}])
            with patch('bruvtab.main.print_json') as output:
                result = self._run_commands(['group', *args, '--json'])

            assert result == 0
            self._assert_init()
            assert self.mediator.transport.sent == [{'name': 'tab_group_command', **request}]
            output.assert_called_once_with(expected)


class RecordingHttpClient:
    def __init__(self):
        self.paths = []

    def get(self, path, data=None):
        self.paths.append(path)
        return '1' if path == '/get_pid' else ''


class TestCloseTabsPerClient(TestCase):
    def test_close_reports_only_unconfirmed_tabs(self):
        client = RecordingHttpClient()
        api = SingleMediatorAPI('a', client=client)
        with patch.object(api, 'close_tabs', return_value='{"unconfirmed":[3]}'):
            result = MultipleMediatorsAPI([api]).close_tabs(['a.1.2', 'a.1.3'])
        assert result == ['a.1.3']

    def test_close_treats_legacy_success_as_unconfirmed(self):
        client = RecordingHttpClient()
        api = SingleMediatorAPI('a', client=client)
        with patch.object(api, 'close_tabs', return_value='OK'):
            result = MultipleMediatorsAPI([api]).close_tabs(['a.1.2'])
        assert result == ['a.1.2']

    def test_close_reports_confirmed_success(self):
        client = RecordingHttpClient()
        api = SingleMediatorAPI('a', client=client)
        with patch.object(api, 'close_tabs', return_value='{"unconfirmed":[]}'):
            result = MultipleMediatorsAPI([api]).close_tabs(['a.1.2'])
        assert result == []

    def test_close_sends_each_tab_only_to_its_client(self):
        clients = {prefix: RecordingHttpClient() for prefix in 'ab'}
        api = MultipleMediatorsAPI([SingleMediatorAPI(prefix, client=client)
                                    for prefix, client in clients.items()])
        for client in clients.values():
            client.paths.clear()

        api.close_tabs(['a.1.2', 'b.5.7', 'a.1.3'])

        assert clients['a'].paths == ['/close_tabs/2,3']
        assert clients['b'].paths == ['/close_tabs/7']

    def test_close_skips_clients_without_matching_tabs(self):
        clients = {prefix: RecordingHttpClient() for prefix in 'ab'}
        api = MultipleMediatorsAPI([SingleMediatorAPI(prefix, client=client)
                                    for prefix, client in clients.items()])
        for client in clients.values():
            client.paths.clear()

        api.close_tabs(['a.1.2'])

        assert clients['a'].paths == ['/close_tabs/2']
        assert clients['b'].paths == []


class TestDebuggerCommands(TestCase):
    def test_debugger_request_reaches_browser(self):
        transport = MockedLoggingTransport()
        transport.received_extend([{'debugResult': {'data': 'abc'}}])
        remote = default_remote_api(transport)
        assert remote.debug_command(123, 'pdf', {}) == {'debugResult': {'data': 'abc'}}
        assert transport.sent[-1] == {'name': 'debug_command', 'tabId': 123,
                                      'action': 'pdf', 'options': {}}

    def test_debugger_rejects_unsupported_browser_response(self):
        api = SingleMediatorAPI('a', client=RecordingHttpClient())
        with patch.object(api, '_post', return_value='{"error": "unknown command"}'):
            with self.assertRaisesRegex(RuntimeError, 'unknown command'):
                api.debug_command('a.1.2', 'pdf')

    def test_debugger_reports_outdated_extension(self):
        api = SingleMediatorAPI('a', client=RecordingHttpClient())
        with patch.object(api, '_post', return_value='{"error": "Unknown command: debug_command"}'):
            with self.assertRaisesRegex(RuntimeError, 'current BruvTab Chromium extension'):
                api.debug_command('a.1.2', 'pdf')

    def test_debugger_reports_outdated_mediator(self):
        api = SingleMediatorAPI('a', client=RecordingHttpClient())
        with patch.object(api, '_post', side_effect=HTTPError('', 404, 'Not Found', {}, None)):
            with self.assertRaisesRegex(RuntimeError, 'current BruvTab mediator'):
                api.debug_command('a.1.2', 'pdf')


class TestDebuggerCLI(WithMediator):
    def test_full_page_screenshot_reaches_extension(self):
        self.mediator.transport.received_extend(['mocked', {'debugResult': {'data': 'cG5n'}}])
        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            result = self._run_commands(['screenshot', 'a.1.2', '--full-page', '--raw'])
        self._assert_init()
        assert result == 0
        assert b''.join(output) == b'png'
        assert self.mediator.transport.sent == [
            {'name': 'debug_command', 'tabId': 2, 'action': 'screenshot', 'options': {}}]

    def test_pdf_reaches_extension(self):
        self.mediator.transport.received_extend(['mocked', {'debugResult': {'data': 'cGRm'}}])
        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            result = self._run_commands(['pdf', 'a.1.2'])
        self._assert_init()
        assert result == 0
        assert b''.join(output) == b'pdf'
        assert self.mediator.transport.sent[-1]['action'] == 'pdf'

    def test_console_poll_and_cleanup(self):
        self.mediator.transport.received_extend([
            'mocked', {'debugResult': {}},
            {'debugResult': {'events': [{'type': 'error', 'args': ['oops']}], 'dropped': 0}},
            {'debugResult': {}},
        ])
        with patch('builtins.print') as output:
            result = self._run_commands(['console', 'a.1.2', '--duration', '0.000000001'])
        self._assert_init()
        assert result == 0
        assert [c['action'] for c in self.mediator.transport.sent] == ['start', 'poll', 'stop']
        assert 'oops' in output.call_args.args[0]


class TestMediaControls(WithMediator):
    def test_pause_targets_explicit_tab(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tpause\t1\t1'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_warning') as print_warning:
                self._run_commands(['pause', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'media_control', 'window_id': 1, 'tab_id': 2, 'action': 'pause'},
        ]
        print_warning.assert_called_once_with('Pausing media in a.1.2 (mocked)')
        assert output == [b'a.1.2\tpause\t1\t1\n']

    def test_pause_reports_media_control_error(self):
        self.mediator.transport.received_extend([
            'mocked',
            {'error': 'Unknown command: media_control'},
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_error') as print_error:
                result = self._run_commands(['pause', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'media_control', 'window_id': 1, 'tab_id': 2, 'action': 'pause'},
        ]
        print_error.assert_called_once_with('Could not pause media in a.1.2; rerun with --debug for details')
        assert output == []
        assert result == 1

    def test_pause_debug_reports_raw_media_control_error(self):
        self.mediator.transport.received_extend([
            'mocked',
            {'error': 'Unknown command: media_control'},
        ])

        with patch('bruvtab.main.print_error') as print_error:
            with patch('bruvtab.main.print_warning') as print_warning:
                result = self._run_commands(['pause', 'a.1.2', '--debug'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'media_control', 'window_id': 1, 'tab_id': 2, 'action': 'pause'},
        ]
        print_warning.assert_any_call('Pausing media in a.1.2 (mocked)')
        assert any(call.args[0].startswith('Clients: a.') for call in print_warning.call_args_list)
        print_error.assert_called_once_with('a.1.2: Unknown command: media_control')
        assert result == 1

    def test_play_defaults_to_active_tabs(self):
        self.mediator.transport.received_extend([
            'mocked',
            '1.2',
            ['1.2\tplay\t1\t1'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_warning') as print_warning:
                self._run_commands(['play'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'get_active_tabs'},
            {'name': 'media_control', 'window_id': 1, 'tab_id': 2, 'action': 'play'},
        ]
        print_warning.assert_called_once_with('Playing media in a.1.2 (mocked)')
        assert output == [b'a.1.2\tplay\t1\t1\n']

    def test_mute_defaults_to_playing_tab(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\tPlaying\thttps://example.com'],
            ['1.2'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_warning') as print_warning:
                self._run_commands(['mute'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'muted': True}}]},
        ]
        print_warning.assert_called_once_with('Muting a.1.2 (mocked)')
        assert output == [b'a.1.2\n']

    def test_unmute_targets_explicit_tab(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_warning') as print_warning:
                self._run_commands(['unmute', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'muted': False}}]},
        ]
        print_warning.assert_called_once_with('Unmuting a.1.2 (mocked)')
        assert output == [b'a.1.2\n']

    def test_unmute_debug_reports_client_and_result(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.print_warning') as print_warning:
                self._run_commands(['unmute', 'a.1.2', '--debug'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'update_tabs', 'updates': [{'tab_id': 2, 'properties': {'muted': False}}]},
        ]
        print_warning.assert_any_call('Unmuting a.1.2 (mocked)')
        print_warning.assert_any_call('Result: a.1.2')
        assert any(call.args[0].startswith('Clients: a.') for call in print_warning.call_args_list)
        assert output == [b'a.1.2\n']


class TestText(WithMediator):
    def test_text_no_arguments_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl\tbody'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['text'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'delimiter_regex': '/\\n|\\r|\\t/g', 'name': 'get_text', 'replace_with': '" "'},
        ]
        assert output == [b'a.1.1\ttitle\turl\tbody\n']

    def test_text_with_tab_id_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\ttitle\turl\tbody'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['text', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {
                'delimiter_regex': '/\\n|\\r|\\t/g',
                'name': 'get_text',
                'replace_with': '" "',
                'tab_id': 2,
            },
        ]
        assert output == [b'a.1.2\ttitle\turl\tbody\n']

    def test_text_with_multiple_tab_ids_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\ttitle\turl\tbody',
                '1.2\ttitle\turl\tbody',
                '1.3\ttitle\turl\tbody',
            ],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['text', 'a.1.2', 'a.1.3'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'delimiter_regex': '/\\n|\\r|\\t/g', 'name': 'get_text', 'replace_with': '" "'},
        ]
        assert output == [b'a.1.2\ttitle\turl\tbody\na.1.3\ttitle\turl\tbody\n']


class TestHtml(WithMediator):
    def test_html_no_arguments_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl\tbody'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['html'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'delimiter_regex': '/\\n|\\r|\\t/g', 'name': 'get_html', 'replace_with': '" "'},
        ]
        assert output == [b'a.1.1\ttitle\turl\tbody\n']

    def test_html_with_tab_id_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.2\ttitle\turl\tbody'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['html', 'a.1.2'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {
                'delimiter_regex': '/\\n|\\r|\\t/g',
                'name': 'get_html',
                'replace_with': '" "',
                'tab_id': 2,
            },
        ]
        assert output == [b'a.1.2\ttitle\turl\tbody\n']

    def test_html_with_multiple_tab_ids_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\ttitle\turl\tbody',
                '1.2\ttitle\turl\tbody',
                '1.3\ttitle\turl\tbody',
            ],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['html', 'a.1.2', 'a.1.3'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'delimiter_regex': '/\\n|\\r|\\t/g', 'name': 'get_html', 'replace_with': '" "'},
        ]
        assert output == [b'a.1.2\ttitle\turl\tbody\na.1.3\ttitle\turl\tbody\n']

    def test_html_with_url_match_targets_first_match(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.2\tGoogle Search\thttps://google.com/search',
                '1.3\tOther\thttps://example.com',
            ],
            ['1.2\tGoogle Search\thttps://google.com/search\t<body>google</body>'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['html', 'google.com'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {
                'delimiter_regex': '/\\n|\\r|\\t/g',
                'name': 'get_html',
                'replace_with': '" "',
                'tab_id': 2,
            },
        ]
        assert output == [b'a.1.2\tGoogle Search\thttps://google.com/search\t<body>google</body>\n']


class TestWords(WithMediator):
    def test_words_with_tab_id_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['word-a', 'word-b'],
        ])

        with patch('builtins.print') as mocked:
            self._run_commands(['words', 'a.1.2'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {
                'join_with': '"\\n"',
                'match_regex': '/\\w+/g',
                'name': 'get_words',
                'tab_id': 2,
            },
        ]
        mocked.assert_called_once_with('word-a\nword-b')


class TestIndex(WithMediator):
    def test_index_no_arguments_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl\tbody'],
        ])

        sqlite_filename = in_temp_dir('tabs.sqlite')
        tsv_filename = in_temp_dir('tabs.tsv')
        assert_file_absent(sqlite_filename)
        assert_file_absent(tsv_filename)
        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['index'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'delimiter_regex': '/\\n|\\r|\\t/g',
             'name': 'get_text', 'replace_with': '" "'},
        ]
        assert_file_not_empty(sqlite_filename)
        assert_file_not_empty(tsv_filename)
        assert_file_contents(tsv_filename, 'a.1.1\ttitle\turl\tbody\n')
        assert_sqlite3_table_contents(
            sqlite_filename, 'tabs', 'a.1.1\ttitle\turl\tbody')

    def test_index_custom_filename(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl\tbody'],
        ])

        sqlite_filename = in_temp_dir(uuid4().hex + '.sqlite')
        tsv_filename = in_temp_dir(uuid4().hex + '.tsv')
        assert_file_absent(sqlite_filename)
        assert_file_absent(tsv_filename)
        spit(tsv_filename, 'a.1.1\ttitle\turl\tbody\n')

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(
                ['index', '--sqlite', sqlite_filename, '--tsv', tsv_filename])
        assert self.mediator.transport.sent == []
        assert_file_not_empty(sqlite_filename)
        assert_file_not_empty(tsv_filename)
        assert_file_contents(tsv_filename, 'a.1.1\ttitle\turl\tbody\n')
        assert_sqlite3_table_contents(
            sqlite_filename, 'tabs', 'a.1.1\ttitle\turl\tbody')
        assert_file_absent(sqlite_filename)
        assert_file_absent(tsv_filename)


class TestOpen(WithMediator):
    def test_one_url_without_client_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['open', 'url1'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'open_urls', 'urls': ['url1']},
        ]
        assert output == [b'a.1.1\n']

    def test_one_url_with_client_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['open', 'a.', 'url1'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'open_urls', 'urls': ['url1']},
        ]
        assert output == [b'a.1.1\n']

    def test_one_url_with_global_client_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1'],
        ])

        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            self._run_commands(['open', '--browser', 'a', 'url1'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'open_urls', 'urls': ['url1']},
        ]
        assert output == [b'a.1.1\n']

    def test_three_urls_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1', '1.2', '1.3'],
        ])

        urls = ['url1', 'url2', 'url3']
        output = []
        with patch('bruvtab.main.stdout_buffer_write', output.append):
            with patch('bruvtab.main.read_stdin_lines', return_value=urls):
                self._run_commands(['open', 'a.1'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'open_urls', 'urls': ['url1', 'url2', 'url3'], 'window_id': 1},
        ]
        assert output == [b'a.1.1\na.1.2\na.1.3\n']


class TestList(WithMediator):
    def test_tabs_alias_ok(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl'],
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            self._run_commands(['tabs'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
        ]
        assert output[-1:] == [b'a.1.1\ttitle\turl\n']

    def test_tabs_filters_by_title_or_url(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\tGoogle Search\thttps://google.com/search',
                '1.2\tExample\thttps://example.com',
                '1.3\tMail\thttps://mail.google.com',
            ],
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            self._run_commands(['tabs', 'google.com'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
        ]
        assert output[-1:] == [
            b'a.1.1\tGoogle Search\thttps://google.com/search\n'
            b'a.1.3\tMail\thttps://mail.google.com\n'
        ]

    def test_tabs_json_filters_by_title_or_url(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\tGoogle Search\thttps://google.com/search',
                '1.2\tExample\thttps://example.com',
            ],
            ['1.1\tGoogle Search\thttps://google.com/search'],
            ['1.1\tGoogle Search\thttps://google.com/search'],
        ])

        with patch('bruvtab.main.stdout_supports_rich', return_value=False):
            with patch('builtins.print') as mocked:
                self._run_commands(['tabs', 'google', '--json'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
        ]
        mocked.assert_called_once_with(
            '[\n'
            '  {\n'
            '    "id": "a.1.1",\n'
            '    "title": "Google Search",\n'
            '    "url": "https://google.com/search",\n'
            '    "playing": true,\n'
            '    "muted": true\n'
            '  }\n'
            ']'
        )

    def test_tabs_playing_filters_plain_tsv(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\tGoogle Search\thttps://google.com/search',
                '1.2\tExample\thttps://example.com',
            ],
            ['1.2\tExample\thttps://example.com'],
            [],
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            self._run_commands(['tabs', '--playing'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
        ]
        assert output[-1:] == [b'a.1.2\tExample\thttps://example.com\n']

    def test_tabs_muted_filters_plain_tsv(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.1\tGoogle Search\thttps://google.com/search',
                '1.2\tExample\thttps://example.com',
            ],
            [],
            ['1.1\tGoogle Search\thttps://google.com/search'],
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            self._run_commands(['tabs', '--muted'])
        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
        ]
        assert output[-1:] == [b'a.1.1\tGoogle Search\thttps://google.com/search\n']


class TestScreenshot(WithMediator):
    def test_raw_outputs_image_bytes(self):
        self.mediator.transport.received_extend([
            'mocked',
            {'tab': 1, 'window': 1, 'data': 'data:image/png;base64,cG5n'},
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            result = self._run_commands(['screenshot', '--raw'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'get_screenshot'},
        ]
        assert result == 0
        assert output[-1:] == [b'png']

    def test_tab_id_targets_specific_tab(self):
        self.mediator.transport.received_extend([
            'mocked',
            {'tab': 2, 'window': 1, 'data': 'data:image/png;base64,cG5n'},
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            result = self._run_commands(['screenshot', 'a.1.2', '--raw'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'get_screenshot', 'tab_id': 2},
        ]
        assert result == 0
        assert output[-1:] == [b'png']

    def test_selector_targets_first_matching_tab_and_warns_on_multiple_matches(self):
        self.mediator.transport.received_extend([
            'mocked',
            [
                '1.2\tGoogle Search\thttps://google.com/search',
                '1.3\tGoogle Mail\thttps://mail.google.com',
            ],
            {'tab': 2, 'window': 1, 'data': 'data:image/png;base64,cG5n'},
        ])

        output = []
        with patch('bruvtab.main.sys.stdout.buffer.write', output.append):
            with patch('bruvtab.main.print_error') as print_error:
                result = self._run_commands(['screenshot', 'google', '--raw'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'get_screenshot', 'tab_id': 2},
        ]
        print_error.assert_called_once_with('Multiple tabs match "google"; using a.1.2')
        assert result == 0
        assert output[-1:] == [b'png']


class TestJsonOutput(TestCase):
    def test_print_json_plain_pretty(self):
        with patch('bruvtab.main.stdout_supports_rich', return_value=False):
            with patch('builtins.print') as mocked:
                print_json([{'id': 'a.1.1'}])

        mocked.assert_called_once_with('[\n  {\n    "id": "a.1.1"\n  }\n]')

    def test_print_json_rich_pretty(self):
        with patch('bruvtab.main.stdout_supports_rich', return_value=True):
            with patch('bruvtab.main.stdout_console.print') as mocked:
                print_json([{'id': 'a.1.1'}])

        renderable = mocked.call_args.args[0]
        assert isinstance(renderable, JSON)
        assert renderable.text.plain == '[\n  {\n    "id": "a.1.1"\n  }\n]'

    def test_parse_args_accepts_json_after_subcommand(self):
        args = parse_args(['tabs', '--json'])

        assert args.json is True

    def test_parse_args_accepts_json_shorthand_after_subcommand(self):
        args = parse_args(['tabs', '-j'])

        assert args.json is True

    def test_parse_args_accepts_json_shorthand_before_subcommand(self):
        args = parse_args(['-j', 'tabs'])

        assert args.json is True

    def test_parse_args_accepts_debug_after_subcommand(self):
        args = parse_args(['tabs', '--debug'])

        assert args.debug is True

    def test_parse_args_accepts_target_after_subcommand(self):
        args = parse_args(['tabs', '--target', '127.0.0.1:4625'])

        assert args.target_hosts == '127.0.0.1:4625'

    def test_parse_args_accepts_browser_after_subcommand(self):
        args = parse_args(['tabs', '--browser', 'a'])

        assert args.client_selector == 'a'

    def test_parse_args_accepts_firefox_after_subcommand(self):
        args = parse_args(['open', '--firefox', 'url1'])

        assert args.client_selector == 'firefox'
        assert args.open_args == ['url1']

    def test_parse_args_accepts_raw_screenshot(self):
        args = parse_args(['screenshot', '--raw'])

        assert args.raw is True

    def test_parse_args_accepts_screenshot_tab_id(self):
        args = parse_args(['screenshot', 'a.1.2'])

        assert args.tab == 'a.1.2'

    def test_completion_validator_accepts_compact_tab_prefixes(self):
        assert completion_validator('a.1.2', 'a1.')
        assert not completion_validator('b.1.2', 'a1.')

    @patch('bruvtab.main._list_tabs_for_completion')
    def test_complete_tab_ids_matches_compact_prefixes(self, mocked_tabs):
        mocked_tabs.return_value = [
            'a.1.2\tAlpha One\thttps://example.com/a1',
            'a.1.3\tAlpha Two\thttps://example.com/a2',
            'b.2.1\tBeta\thttps://example.com/b1',
        ]

        matches = complete_tab_ids('a1.', Namespace(target_hosts=None, client_selector=None))

        assert matches == {
            'a.1.2': 'Alpha One | https://example.com/a1',
            'a.1.3': 'Alpha Two | https://example.com/a2',
        }

    @patch('bruvtab.main._query_tabs_for_completion')
    def test_complete_playing_tab_ids_uses_audible_query(self, mocked_tabs):
        mocked_tabs.return_value = [
            'a.1.2\tPlaying One\thttps://example.com/a1',
            'b.2.1\tPlaying Two\thttps://example.com/b1',
        ]

        matches = complete_playing_tab_ids('a', Namespace(target_hosts=None, client_selector=None))

        mocked_tabs.assert_called_once_with(Namespace(target_hosts=None, client_selector=None), {'audible': True})
        assert matches == {
            'a.1.2': 'Playing One | https://example.com/a1',
        }

    @patch('bruvtab.main.complete_clients')
    @patch('bruvtab.main.complete_windows')
    def test_complete_open_args_only_suggests_targets_for_first_argument(self, mocked_windows, mocked_clients):
        mocked_windows.return_value = {'a.1': '2 tabs'}
        mocked_clients.return_value = {'a': 'firefox | localhost:4625'}

        first_arg_matches = complete_open_args('', Namespace(open_args=[]))
        second_arg_matches = complete_open_args('https', Namespace(open_args=['a.1']))

        assert first_arg_matches == {
            'a.1': '2 tabs',
            'a': 'firefox | localhost:4625',
        }
        assert second_arg_matches == {}

    def test_parser_attaches_dynamic_completers(self):
        parser = build_parser()
        subparsers = next(action for action in parser._actions if getattr(action, 'choices', None))

        assert next(action for action in parser._actions if action.dest == 'client_selector').completer == complete_clients
        assert next(action for action in subparsers.choices['close']._actions if action.dest == 'tab_ids').completer == complete_tab_ids
        assert next(action for action in subparsers.choices['pause']._actions if action.dest == 'tab').completer == complete_playing_tab_ids
        assert next(action for action in subparsers.choices['mute']._actions if action.dest == 'tab').completer == complete_playing_tab_ids
        assert next(action for action in subparsers.choices['new']._actions if action.dest == 'prefix_window_id').completer == complete_client_or_window

    def test_parser_exposes_global_options_on_subcommands_for_completion(self):
        parser = build_parser()
        subparsers = next(action for action in parser._actions if getattr(action, 'choices', None))
        list_parser = subparsers.choices['list']

        option_strings = {
            option
            for action in list_parser._actions
            for option in action.option_strings
        }

        assert '--json' in option_strings
        assert '-j' in option_strings
        assert '--firefox' in option_strings
        assert '--chrome' in option_strings
        assert next(action for action in list_parser._actions if action.dest == 'client_selector').completer == complete_clients


class TestRichTableOutput(WithMediator):
    def _render_output(self, commands):
        buffer = StringIO()
        console = Console(file=buffer, force_terminal=False, color_system=None, width=120)
        with patch('bruvtab.main.stdout_supports_rich', return_value=True):
            with patch('bruvtab.main.stdout_console', console):
                self._run_commands(commands)
        return buffer.getvalue()

    def test_tabs_are_rendered_as_ascii_table(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl'],
            ['1.1\ttitle\turl'],
            ['1.1\ttitle\turl'],
        ])

        output = self._render_output(['tabs'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
        ]
        assert 'ID' in output.splitlines()[0]
        assert 'PLAYING' in output.splitlines()[0]
        assert 'MUTED' in output.splitlines()[0]
        assert 'TITLE' in output.splitlines()[0]
        assert 'URL' in output.splitlines()[0]
        assert 'a.1.1' in output
        assert 'TRUE' in output
        assert 'title' in output
        assert 'url' in output

    def test_list_preserves_literal_markup_in_titles_and_urls(self):
        title = '[bold]Release notes[/bold]'
        url = 'https://example.org/?q=[/link]'
        self.mediator.transport.received_extend([
            'mocked',
            [f'1.1\t{title}\t{url}'],
            [],
            [],
        ])

        output = self._render_output(['list'])

        assert title in output
        assert url in output

    def test_tabs_render_false_status_in_table(self):
        self.mediator.transport.received_extend([
            'mocked',
            ['1.1\ttitle\turl'],
            [],
            [],
        ])

        output = self._render_output(['tabs'])

        self._assert_init()
        assert self.mediator.transport.sent == [
            {'name': 'list_tabs'},
            {'name': 'query_tabs', 'query_info': AUDIBLE_QUERY},
            {'name': 'query_tabs', 'query_info': MUTED_QUERY},
        ]
        assert 'false' in output

    def test_clients_rich_output_has_no_title(self):
        self.mediator.transport.received_extend(['mocked'])

        output = self._render_output(['clients'])

        assert 'Clients\n' not in output
        assert 'PREFIX' in output.splitlines()[0]
        assert 'BROWSER' in output.splitlines()[0]
        assert 'a.' in output
