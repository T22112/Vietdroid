PENDING = 9223372036854775807
MS = 1_000_000


def rows(*presents):
    return '16666666\n' + ''.join(f'{p - 5}\t{p}\t{p - 2}\n' for p in presents)


def test_parse_latency_drops_empty_and_pending_rows(perf):
    text = '16666666\n0\t0\t0\n10\t20\t15\n30\t9223372036854775807\t35\n40\t50\t45\n'
    assert perf.parse_latency(text) == (16666666, [20, 50])


def test_parse_latency_handles_unknown_layer_and_errors(perf):
    assert perf.parse_latency('16666666\n') == (16666666, [])
    assert perf.parse_latency('') == (0, [])
    assert perf.parse_latency('error: device offline') == (0, [])


def test_pick_layer_plain_and_wrapped(perf):
    plain = 'StatusBar#70\nSurfaceView[com.game/com.unity3d.Main]#160\nSurfaceView[com.game/com.unity3d.Main](BLAST)#163\ncom.game/com.unity3d.Main#150\n'
    assert perf.pick_layer(plain, 'com.game') == 'SurfaceView[com.game/com.unity3d.Main](BLAST)#163'
    wrapped = 'RequestedLayerState{SurfaceView[com.game/.Main](BLAST)#169 parentId=168}\n'
    assert perf.pick_layer(wrapped, 'com.game') == 'SurfaceView[com.game/.Main](BLAST)#169'


def test_pick_layer_falls_back_to_window_and_ignores_other_apps(perf):
    assert perf.pick_layer('com.game/.Main#150\n', 'com.game') == 'com.game/.Main#150'
    assert perf.pick_layer('SurfaceView[com.game.two/.Main](BLAST)#1\n', 'com.game') is None


def test_steady_60_fps(perf):
    log = perf.FrameLog()
    times = [1000 + i * 16_666_667 for i in range(200)]
    log.add(times[:127], full=True)
    log.add(times[73:200], full=True)
    stats = log.stats()
    assert round(stats['fps'], 1) == 60.0
    assert stats['frames'] == 200
    assert stats['slow'] == 0 and stats['stalls'] == 0


def test_steady_30_fps_is_not_counted_as_slow(perf):
    log = perf.FrameLog()
    log.add([1000 + i * 33_333_333 for i in range(100)], full=False)
    assert round(log.stats()['fps'], 1) == 30.0
    assert log.stats()['slow'] == 0


def test_stall_is_counted(perf):
    log = perf.FrameLog()
    log.add([0 + 1, 16 * MS, 32 * MS, 48 * MS, 248 * MS, 264 * MS], full=False)
    assert log.stats()['slow'] == 1
    assert log.stats()['stalls'] == 1


def test_lost_samples_are_not_a_stall(perf):
    log = perf.FrameLog()
    first = [1 + i * 16 * MS for i in range(127)]
    second = [first[-1] + 500 * MS + i * 16 * MS for i in range(127)]
    log.add(first, full=True)
    log.add(second, full=True)
    stats = log.stats()
    assert stats['stalls'] == 0
    assert stats['gaps'] == 1
    assert round(stats['fps'], 1) == 62.5


def test_no_frames_is_reported_as_missing_not_zero(perf):
    assert perf.FrameLog().stats() is None
    text = perf.summary('Thu', 'com.game', 'GPU', None, [])
    assert 'không có' in text
    assert 'FPS trung bình | 0' not in text


def test_find_vm_process_matches_port(perf):
    listing = [
        {'ProcessId': 1, 'Name': 'VietDroid_1.exe', 'CommandLine': 'qemu @VietDroid_Android14_1 -port 5554 -accel on'},
        {'ProcessId': 2, 'Name': 'VietDroid_2.exe', 'CommandLine': 'qemu @VietDroid_Android14_2 -ports 20000,20001'},
        {'ProcessId': 3, 'Name': 'emulator.exe', 'CommandLine': 'emulator -port 5554'},
    ]
    assert perf.find_vm_pid(listing, 'emulator-5554') == 1
    assert perf.find_vm_pid(listing, 'emulator-20000') == 2
    assert perf.find_vm_pid(listing, 'emulator-5556') is None


def test_gpu_load_groups_by_adapter(perf):
    entries = [
        {'Name': 'pid_10_luid_0x00000000_0x0000AAAA_phys_0_eng_0_engtype_3D', 'UtilizationPercentage': 30},
        {'Name': 'pid_11_luid_0x00000000_0x0000AAAA_phys_0_eng_0_engtype_3D', 'UtilizationPercentage': 10},
        {'Name': 'pid_10_luid_0x00000000_0x0000BBBB_phys_0_eng_0_engtype_3D', 'UtilizationPercentage': 5},
        {'Name': 'pid_10_luid_0x00000000_0x0000BBBB_phys_0_eng_1_engtype_Copy', 'UtilizationPercentage': 99},
    ]
    assert perf.gpu_load(entries) == {'0x0000AAAA': 40, '0x0000BBBB': 5}


def test_json_output_of_one_or_no_item(perf):
    assert perf.json_list('') == []
    assert perf.json_list('{"a": 1}') == [{'a': 1}]
    assert perf.json_list('not json') == []


def test_recent_fps_ignores_older_history_and_reports_a_freeze(perf):
    log = perf.FrameLog()
    assert log.recent_fps() is None
    slow = [1 + i * 100 * MS for i in range(30)]
    fast = [slow[-1] + (i + 1) * 20 * MS for i in range(120)]
    log.add(slow + fast, full=False)
    assert round(log.recent_fps(), 1) == 50.0
    assert log.recent_fps(since=log.last()) == 0.0
