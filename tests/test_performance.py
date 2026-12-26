import ctypes
import re
import threading
from types import SimpleNamespace

import pytest

GB = 1024


def test_heavy_game_profile(core, machine):
    profile = core.PROFILES['Game nặng']
    assert (profile.cores, profile.memory, profile.width, profile.max_refresh_rate) == (6, 6144, 720, 60)
    assert profile.audio and not profile.quick_boot
    assert machine.allocated_memory(profile) == 6144
    assert machine.display_settings(profile).width == 720


def test_existing_profiles_unchanged(core):
    assert tuple(core.PROFILES['Mượt'])[:6] == (4, 3072, 480, 214, 45, True)
    assert tuple(core.PROFILES['Chơi game'])[:6] == (6, 4096, 720, 320, 60, True)
    assert tuple(core.PROFILES['Siêu nhẹ'])[:6] == (2, 2048, 360, 160, 30, False)
    assert core.PROFILES['Tối đa'].unlimited
    assert core.recommended_profile() in ('Mượt', 'Siêu nhẹ')


def test_every_profile_is_offered_in_both_lists(core, ui):
    for name in core.PROFILES:
        assert ui.HTML_TEMPLATE.count(f'<option value="{name}"') == 2
        assert f"'{name}': '" in ui.HTML_TEMPLATE


# --- free RAM ---

def test_memory_shortage(core, machine, monkeypatch):
    profile = core.PROFILES['Game nặng']
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 2500)
    assert machine.memory_shortage(profile) == (2500, 6144 + 1536)
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 6144 + 1536)
    assert machine.memory_shortage(profile) is None


def test_unknown_free_memory_never_warns(core, machine, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 0)
    assert machine.memory_shortage(core.PROFILES['Tối đa']) is None


def test_restart_counts_memory_the_machine_gives_back(core, machine, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 3000)
    monkeypatch.setattr(type(machine), 'memory_usage_mb', lambda self: 5000)
    assert machine.memory_shortage(core.PROFILES['Game nặng']) is None


@pytest.fixture
def bridge(core, ui, machine, monkeypatch):
    """A bridge with one machine whose engine start is recorded, not run."""
    monkeypatch.setattr(core, 'find_sdk', lambda: machine.sdk)
    monkeypatch.setattr(core, 'load_machines', lambda sdk: ([machine], 2, []))
    monkeypatch.setattr(type(machine), 'installed', property(lambda self: True))
    made = ui.LiquidGlassBridge(core)
    made.started = []
    monkeypatch.setattr(made, '_save_machines', lambda *a, **k: None)
    monkeypatch.setattr(made.analytics, 'track', lambda *a, **k: None)
    monkeypatch.setattr(made.keymapper, 'get_summary', lambda m: None)
    monkeypatch.setattr(machine, 'start', lambda *a, **k: made.started.append(k))
    monkeypatch.setattr(machine, 'reap', lambda: None)
    made.work = SimpleNamespace(submit=lambda job, *a: job(*a))
    return made


def test_low_memory_asks_before_starting(core, bridge, machine, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 1000)
    assert bridge.start_machine(1)['ok'] is False
    assert bridge.started == [] and not machine.busy
    prompt = bridge.get_state()['pending_ram_prompt']
    assert prompt['index'] == 1 and prompt['cold_boot'] is False
    assert prompt['free_gb'] == '1.0'

    assert bridge.start_machine(1, prompt['cold_boot'], True)['ok'] is True
    assert len(bridge.started) == 1
    assert bridge.get_state()['pending_ram_prompt'] is None


def test_low_memory_can_be_declined(core, bridge, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 1000)
    bridge.start_machine(1)
    bridge.ack_ram_prompt()
    assert bridge.get_state()['pending_ram_prompt'] is None
    assert bridge.started == []


def test_enough_memory_starts_directly(core, bridge, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 60000)
    assert bridge.start_machine(1)['ok'] is True
    assert len(bridge.started) == 1


def test_start_from_shortcut_also_asks(core, ui, bridge, monkeypatch):
    monkeypatch.setattr(core, 'host_free_memory_mb', lambda: 1000)
    monkeypatch.setattr(ui.time, 'sleep', lambda _s: None)
    bridge._open_requested(1)
    assert bridge.started == []
    assert bridge.get_state()['pending_ram_prompt']['index'] == 1


def test_prompt_methods_are_exposed_to_the_page(ui):
    assert 'ack_ram_prompt' in ui._JS_API_METHODS


# --- GPU ---

GLES = ('GLES: Google (NVIDIA Corporation), Android Emulator OpenGL ES Translator '
        '(NVIDIA GeForce RTX 3050 Laptop GPU/PCIe/SSE2), OpenGL ES 3.0 (4.5.0 NVIDIA 551.86)')


@pytest.mark.parametrize('line, name, kind', [
    (GLES, 'NVIDIA GeForce RTX 3050 Laptop GPU', 'discrete'),
    ('GLES: Google (ATI Technologies Inc.), Android Emulator OpenGL ES Translator (AMD Radeon(TM) Graphics), OpenGL ES 3.0',
     'AMD Radeon(TM) Graphics', 'integrated'),
    ('GLES: Google (Intel), Android Emulator OpenGL ES Translator (Intel(R) UHD Graphics 630), OpenGL ES 3.0',
     'Intel(R) UHD Graphics 630', 'integrated'),
    ('GLES: Google (Google Inc.), Android Emulator OpenGL ES Translator (Google SwiftShader), OpenGL ES 3.0',
     'Google SwiftShader', 'software'),
    ('GLES: Google (AMD), Android Emulator OpenGL ES Translator (AMD Radeon RX 6600), OpenGL ES 3.0',
     'AMD Radeon RX 6600', 'discrete'),
    ('', '', ''),
    ('error: device offline', '', ''),
])
def test_gpu_name_and_kind(core, line, name, kind):
    assert core.gpu_from_gles(line) == name
    assert core.gpu_kind(name) == kind


def test_gpu_hint_only_when_not_a_discrete_gpu(core):
    assert core.gpu_hint('NVIDIA GeForce RTX 3050 Laptop GPU') == ''
    assert core.gpu_hint('') == ''
    assert 'NVIDIA Control Panel' in core.gpu_hint('AMD Radeon(TM) Graphics')
    assert 'CPU' in core.gpu_hint('Google SwiftShader')


def test_nothing_recommends_angle(core, ui):
    from pathlib import Path
    root = Path(ui.__file__).parent
    for name in ('VietDroid.pyw', 'liquid_glass_ui.py', 'README.md'):
        text = (root / name).read_text(encoding='utf-8')
        assert not re.search(r'(Thử đổi|đổi \*\*Đồ họa\*\*)[^\n]*ANGLE', text), name
    assert core.GRAPHICS['DirectX (ANGLE)'] == 'angle_indirect'  # saved machines keep working


# --- key mapper polling ---

class FakeMachine:
    is_tv = False
    running = booted = True
    port = None

    def __init__(self):
        self.queries = 0
        self.answer = ('com.game', 1, 1280, 720)

    def get_foreground_info(self):
        self.queries += 1
        return self.answer

    def window_handle(self):
        return ctypes.c_void_p(7)  # what VietDroid returns on Windows


@pytest.fixture
def session(tmp_path, monkeypatch):
    import keymapper
    monkeypatch.setattr(threading.Thread, 'start', lambda self: None)
    monkeypatch.setattr(keymapper, 'IS_WINDOWS', True)
    monkeypatch.setattr(keymapper, 'tk', object())
    user32 = SimpleNamespace(foreground=7, IsIconic=lambda h: False, SetForegroundWindow=lambda h: True)
    user32.GetForegroundWindow = lambda: user32.foreground
    monkeypatch.setattr(keymapper, 'USER32', user32, raising=False)
    made = keymapper.MachineKeymapSession(FakeMachine(), keymapper.KeymapStore(tmp_path))
    made.user32 = user32
    return made


def test_no_polling_without_saved_keys(session):
    assert session._needs_foreground() is False


def test_polls_only_while_window_is_in_front(session):
    session.store.save('com.game', {'keys': []})
    assert session._needs_foreground() is True
    session.user32.foreground = 99
    assert session._needs_foreground() is False


def test_polls_while_editing(session):
    session.user32.foreground = 99
    session.editing = True
    assert session._needs_foreground() is True


def test_editor_asks_android_for_the_current_app(session):
    session.active_package = 'com.old'
    session.profile = {'keys': [{'id': 'old'}]}
    session.store.save('com.game', {'keys': [{'id': 'new'}]})
    ok, _message = session.open_editor()
    assert ok and session.active_package == 'com.game'
    assert session.profile['keys'] == [{'id': 'new'}]
    assert session.touch.rotation == 1


def test_editor_keeps_known_app_when_android_does_not_answer(session):
    session.active_package = 'com.game'
    session.machine.answer = ('', 0, 0, 0)
    assert session.open_editor()[0]
    assert session.active_package == 'com.game'


def test_editor_query_does_not_hold_the_lock(session):
    free = []

    def query():
        worker = threading.Timer(0, lambda: None)  # noqa: F841 - Thread.start is stubbed
        free.append(not session.lock._is_owned())
        return 'com.game', 0, 720, 1280

    session.machine.get_foreground_info = query
    session.open_editor()
    assert free == [True]


def test_window_handles_compare_by_value():
    import keymapper
    assert keymapper._same_window(ctypes.c_void_p(7), 7)
    assert keymapper._same_window(ctypes.c_void_p(0xFFFFFFFF80000001), -0x7FFFFFFF)
    assert not keymapper._same_window(ctypes.c_void_p(7), 8)
    assert not keymapper._same_window(None, 0)
