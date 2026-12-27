import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
from cancel_utils import is_cancelled, clear_cancel, orphan_flags


def test_flag_lifecycle():
    with tempfile.TemporaryDirectory() as d:
        assert not is_cancelled(d, 'a')
        open(os.path.join(d, 'a.cancel'), 'w').close()
        assert is_cancelled(d, 'a')
        clear_cancel(d, 'a')
        assert not is_cancelled(d, 'a')
        clear_cancel(d, 'a')  # 不存在也不報錯


def test_orphan_flags():
    with tempfile.TemporaryDirectory() as d:
        for n in ('a.cancel', 'b.cancel', 'a.json'):
            open(os.path.join(d, n), 'w').close()
        assert orphan_flags(d) == ['b']
