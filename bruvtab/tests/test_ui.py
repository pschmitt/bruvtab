from io import StringIO
from unittest.mock import patch

import pytest
from rich.console import Console

from bruvtab import ui


@pytest.mark.parametrize('print_message, stream', [
    (ui.print_info, 'stdout'),
    (ui.print_warning, 'stderr'),
    (ui.print_error, 'stderr'),
])
@pytest.mark.parametrize('message', [
    'No tabs match "[/link]"',
    'No tabs match "[bold]notes[/bold]"',
    'No tabs match ":smile:"',
])
def test_messages_are_printed_literally(print_message, stream, message):
    buffer = StringIO()
    console = Console(file=buffer, color_system=None, width=120)
    with patch.object(ui, f'{stream}_console', console), \
            patch.object(ui, f'{stream}_supports_rich', return_value=True):
        print_message(message)

    assert buffer.getvalue() == message + '\n'
