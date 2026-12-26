"""Load VietDroid without a display, WebView or a running Android machine."""
import importlib.machinery
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Keep test data away from the real VietDroid folder.
_HOME = tempfile.mkdtemp(prefix='vietdroid-test-')
os.environ['HOME'] = _HOME
os.environ['LOCALAPPDATA'] = _HOME
sys.path.insert(0, str(ROOT))

for _name in ('tkinter', 'webview'):
    try:
        __import__(_name)
    except ImportError:
        sys.modules[_name] = mock.MagicMock()


def _load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


@pytest.fixture(scope='session')
def core():
    return _load('vietdroid_core', ROOT / 'VietDroid.pyw')


@pytest.fixture(scope='session')
def ui():
    import liquid_glass_ui
    return liquid_glass_ui


@pytest.fixture(scope='session')
def perf():
    return _load('measure_perf', ROOT / 'tools' / 'measure_perf.py')


@pytest.fixture
def machine(core, tmp_path):
    return core.Android(tmp_path / 'sdk')
