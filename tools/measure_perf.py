"""Measure how smoothly a game runs in a VietDroid machine.

Start the machine and open the game first, then run:

    python tools/measure_perf.py --label game-nang

Results go to perf-results/ as a CSV (one row per sample) and a Markdown summary.
Console output is plain ASCII so that Windows terminals cannot garble it.
"""
import argparse
import csv
import json
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

IS_WINDOWS = sys.platform == 'win32'
PENDING = 2 ** 63 - 1
RING_ROWS = 126  # SurfaceFlinger keeps 128 frames; this many rows means older ones may be lost
STALL_NS = 100_000_000
FRAME_POLL = 0.8
MISSING = 'không có'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


# --- Android frames -------------------------------------------------------------------------------

def parse_latency(text):
    """Return (refresh period, present times) in nanoseconds from `dumpsys SurfaceFlinger --latency`."""
    lines = text.strip().splitlines()
    if not lines or not lines[0].strip().isdigit():
        return 0, []
    presents = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) == 3 and all(field.lstrip('-').isdigit() for field in fields):
            present = int(fields[1])
            if 0 < present < PENDING:
                presents.append(present)
    return int(lines[0]), presents


def pick_layer(listing, package):
    """Choose the layer that a game draws to. The name must keep its #id for --latency to accept it."""
    owner = re.compile(rf'(?<![\w.]){re.escape(package)}/')
    best, best_rank = None, 0
    for line in listing.splitlines():
        name = line.strip()
        wrapped = re.match(r'RequestedLayerState\{(.*#\d+)', name)
        if wrapped:
            name = wrapped.group(1)
        if not owner.search(name):
            continue
        rank = 3 if 'SurfaceView' in name and '(BLAST)' in name else 2 if 'SurfaceView' in name else 1
        if rank >= best_rank:  # the last match is the newest surface
            best, best_rank = name, rank
    return best


class FrameLog:
    """Joins overlapping reads of SurfaceFlinger's short frame history."""

    def __init__(self):
        self.segments = []
        self.gaps = 0

    def add(self, times, full):
        """Add one read. `full` means the history was full, so frames before it may be lost."""
        times = sorted(set(times))
        if not times:
            return 0
        if not self.segments:
            self.segments.append(times)
            return len(times)
        last = self.segments[-1][-1]
        new = [t for t in times if t > last]
        if not new:
            return 0
        if full and times[0] > last:
            self.gaps += 1
            self.segments.append(new)
        else:
            self.segments[-1].extend(new)
        return len(new)

    def recent_fps(self, since=0):
        """FPS over the newest 2 seconds of frames, or 0 when none came after `since`."""
        if not self.segments:
            return None
        newest = self.segments[-1]
        if newest[-1] <= since:
            return 0.0
        recent = [t for t in newest if t > newest[-1] - 2_000_000_000]
        return (len(recent) - 1) * 1e9 / (recent[-1] - recent[0]) if len(recent) > 1 else None

    def last(self):
        return self.segments[-1][-1] if self.segments else 0

    def stats(self):
        intervals = [b - a for segment in self.segments for a, b in zip(segment, segment[1:])]
        if not intervals:
            return None
        typical = statistics.median(intervals)
        slowest = sorted(intervals, reverse=True)[:max(1, len(intervals) // 100)]
        return {
            'fps': len(intervals) * 1e9 / sum(intervals),
            'low_fps': 1e9 / statistics.mean(slowest),
            'frames': sum(len(segment) for segment in self.segments),
            'slow': sum(interval > 2 * typical for interval in intervals),
            'stalls': sum(interval > STALL_NS for interval in intervals),
            'gaps': self.gaps,
        }


# --- Windows load ---------------------------------------------------------------------------------

def json_list(text):
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return data if isinstance(data, list) else [data] if isinstance(data, dict) else []


def powershell(command, timeout=20):
    """Run an ASCII-only query and return its JSON result as a list."""
    if not IS_WINDOWS:
        return []
    try:
        result = subprocess.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-Command', command + ' | ConvertTo-Json -Compress'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding='utf-8', errors='replace', timeout=timeout, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return json_list(result.stdout)


def find_vm_pid(processes, serial):
    """Find the QEMU process that owns this adb serial; the `emulator` launcher itself does no work."""
    port = serial.rpartition('-')[2]
    for process in processes:
        name = str(process.get('Name') or '')
        if not re.match(r'(VietDroid_|qemu-system)', name, re.I):
            continue
        if re.search(rf'-ports?"?\s+"?{re.escape(port)}\b', str(process.get('CommandLine') or '')):
            return process.get('ProcessId')
    return None


def gpu_load(entries):
    """Sum 3D engine load by adapter. The CIM names are the same in every Windows language."""
    load = {}
    for entry in entries:
        match = re.search(r'_luid_0x[0-9A-F]+_(0x[0-9A-F]+)_.*engtype_3D$', str(entry.get('Name') or ''), re.I)
        if match:
            load[match.group(1)] = load.get(match.group(1), 0) + int(entry.get('UtilizationPercentage') or 0)
    return load


class HostSampler:
    def __init__(self, pid):
        self.pid = pid

    def sample(self):
        row = {}
        memory = powershell('Get-CimInstance Win32_OperatingSystem | Select-Object FreePhysicalMemory')
        if memory:
            row['free_ram_mb'] = int(memory[0]['FreePhysicalMemory']) // 1024
        if self.pid:
            process = powershell('Get-CimInstance Win32_PerfFormattedData_PerfProc_Process '
                                 f'-Filter "IDProcess={int(self.pid)}" | Select-Object PercentProcessorTime,WorkingSet')
            if process:
                # 100 means one logical processor is fully used.
                row['vm_cpu'] = round(int(process[0]['PercentProcessorTime']) / (os.cpu_count() or 1), 1)
                row['vm_ram_mb'] = int(process[0]['WorkingSet']) // (1024 * 1024)
        gpus = gpu_load(powershell('Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine '
                                   '-Filter "Name LIKE \'%engtype_3D\'" | Select-Object Name,UtilizationPercentage'))
        row.update({f'gpu_{luid}': min(100, load) for luid, load in gpus.items()})
        nvidia = nvidia_load()
        if nvidia is not None:
            row['nvidia_gpu'] = nvidia
        return row


def nvidia_load():
    tool = shutil.which('nvidia-smi')
    if not tool:
        return None
    try:
        result = subprocess.run([tool, '--query-gpu=utilization.gpu', '--format=csv,noheader,nounits'],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, timeout=10, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = result.stdout.strip().splitlines()
    return int(value[0]) if value and value[0].strip().isdigit() else None


# --- Report ---------------------------------------------------------------------------------------

def summary(label, package, gpu, frames, samples):
    def shown(value, digits=1, unit=''):
        return MISSING if value is None else f'{value:.{digits}f}{unit}'

    def average(key):
        values = [row[key] for row in samples if key in row]
        return statistics.mean(values) if values else None

    free = [row['free_ram_mb'] for row in samples if 'free_ram_mb' in row]
    frames = frames or {}
    lines = [
        f'# Kết quả đo: {label}', '',
        f'- Ứng dụng: `{package}`',
        f'- GPU mà Android dùng: {gpu or MISSING}', '',
        '| Chỉ số | Giá trị |', '|---|---|',
        f'| FPS trung bình | {shown(frames.get("fps"))} |',
        f'| FPS của 1% khung hình chậm nhất | {shown(frames.get("low_fps"))} |',
        f'| Số khung hình | {shown(frames.get("frames"), 0)} |',
        f'| Khung hình chậm (hơn 2 lần mức thường) | {shown(frames.get("slow"), 0)} |',
        f'| Lần khựng trên 100 ms | {shown(frames.get("stalls"), 0)} |',
        f'| Lần mất dữ liệu đo | {shown(frames.get("gaps"), 0)} |',
        f'| CPU của máy ảo (% toàn máy) | {shown(average("vm_cpu"))} |',
        f'| RAM của máy ảo | {shown(average("vm_ram_mb"), 0, " MB")} |',
        f'| RAM Windows còn trống, thấp nhất | {shown(min(free) if free else None, 0, " MB")} |',
        f'| Tải GPU NVIDIA | {shown(average("nvidia_gpu"), 1, "%")} |',
    ]
    for key in sorted({key for row in samples for key in row if key.startswith('gpu_')}):
        lines.append(f'| Tải 3D của GPU {key[4:]} | {shown(average(key), 1, "%")} |')
    return '\n'.join(lines) + '\n'


def write_csv(path, samples):
    base = ['time_s', 'fps', 'vm_cpu', 'vm_ram_mb', 'free_ram_mb', 'nvidia_gpu']
    extra = sorted({key for row in samples for key in row} - set(base))
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, base + extra)
        writer.writeheader()
        writer.writerows(samples)


# --- Measuring ------------------------------------------------------------------------------------

class Adb:
    def __init__(self, path, serial=None):
        self.path, self.serial = str(path), serial

    def run(self, *arguments, timeout=10):
        command = [self.path, *(['-s', self.serial] if self.serial else []), *arguments]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    encoding='utf-8', errors='replace', timeout=timeout, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return ''
        return result.stdout if result.returncode == 0 else ''

    def devices(self):
        lines = self.run('devices').splitlines()
        return [line.split()[0] for line in lines if line.startswith('emulator-') and line.split()[-1] == 'device']


def find_adb(sdk):
    name = 'adb.exe' if IS_WINDOWS else 'adb'
    folders = [Path(sdk)] if sdk else []
    if not sdk and os.environ.get('LOCALAPPDATA'):
        saved = Path(os.environ['LOCALAPPDATA']) / 'VietDroid' / 'sdk-path.txt'
        if saved.is_file():
            folders.append(Path(saved.read_text(encoding='utf-8-sig').strip()))
    if not sdk:
        folders += [Path('D:/VietDroid-SDK')]
    for folder in folders:
        if (folder / 'platform-tools' / name).is_file():
            return folder / 'platform-tools' / name
    return None if sdk else shutil.which('adb')


def foreground_package(adb):
    match = re.search(r'mCurrentFocus=Window\{\S+ \S+ ([\w.]+)/', adb.run('shell', 'dumpsys window | grep mCurrentFocus'))
    return match.group(1) if match else None


def measure(adb, package, seconds, sampler):
    log, samples, stop = FrameLog(), [], threading.Event()
    started = time.monotonic()
    lock = threading.Lock()

    def sample_host():
        while not stop.is_set():
            at = time.monotonic()
            with lock:
                before = log.last()
            row = sampler.sample()
            if stop.wait(max(0.0, 2 - (time.monotonic() - at))):
                break  # too short to judge
            row['time_s'] = round(time.monotonic() - started, 1)
            with lock:
                fps = log.recent_fps(since=before)
            if fps is not None:
                row['fps'] = round(fps, 1)
            samples.append(row)

    worker = threading.Thread(target=sample_host, daemon=True)
    worker.start()
    layer, idle = None, 0
    try:
        while time.monotonic() - started < seconds:
            if layer is None or idle >= 5:
                layer, idle = pick_layer(adb.run('shell', 'dumpsys SurfaceFlinger --list'), package), 0
            if layer:
                _, times = parse_latency(adb.run('shell', f'dumpsys SurfaceFlinger --latency {shlex.quote(layer)}'))
                with lock:
                    added = log.add(times, full=len(times) >= RING_ROWS)
                idle = 0 if added else idle + 1
            time.sleep(FRAME_POLL)
    except KeyboardInterrupt:
        print('Dung som, van ghi ket qua.')
    stop.set()
    worker.join(30)
    return log.stats(), samples


def main():
    parser = argparse.ArgumentParser(description='Do FPS va tai cua may ao VietDroid.')
    parser.add_argument('--label', default='lan-do', help='ten lan do, dung ky tu ASCII')
    parser.add_argument('--seconds', type=int, default=300)
    parser.add_argument('--package', help='ten goi; mac dinh la ung dung dang mo')
    parser.add_argument('--serial', help='vi du emulator-5554')
    parser.add_argument('--sdk', help='thu muc Android SDK')
    parser.add_argument('--out', type=Path, default=ROOT / 'perf-results')
    options = parser.parse_args()

    path = find_adb(options.sdk)
    if not path:
        parser.exit(1, 'Khong tim thay adb. Hay truyen --sdk.\n')
    adb = Adb(path)
    devices = adb.devices()
    serial = options.serial or (devices[0] if len(devices) == 1 else None)
    if serial not in devices:
        parser.exit(1, f'Can dung mot may ao dang chay. Dang thay: {", ".join(devices) or "khong co"}. Dung --serial de chon.\n')
    adb.serial = serial
    package = options.package or foreground_package(adb)
    if not package:
        parser.exit(1, 'Khong biet ung dung nao dang mo. Dung --package.\n')

    from gpu_info import gpu_from_gles
    gpu = gpu_from_gles(adb.run('shell', 'dumpsys SurfaceFlinger | grep GLES:'))
    pid = find_vm_pid(powershell('Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*-port*" } | '
                                 'Select-Object ProcessId,Name,CommandLine'), serial)
    print(f'Dang do {ascii(package)} tren {serial} trong {options.seconds} giay...')
    frames, samples = measure(adb, package, options.seconds, HostSampler(pid))

    options.out.mkdir(parents=True, exist_ok=True)
    label = re.sub(r'[^A-Za-z0-9_-]+', '-', options.label).strip('-') or 'lan-do'
    target = options.out / f'{time.strftime("%Y%m%d-%H%M%S")}-{label}'
    write_csv(target.with_suffix('.csv'), samples)
    target.with_suffix('.md').write_text(summary(options.label, package, gpu, frames, samples), encoding='utf-8')
    print('FPS trung binh: ' + (f'{frames["fps"]:.1f}' if frames else 'khong co du lieu'))
    print(f'Da ghi: {ascii(str(target))}.md va .csv')


if __name__ == '__main__':
    main()
