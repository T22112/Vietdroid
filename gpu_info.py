import re


SOFTWARE = re.compile(r'swiftshader|llvmpipe|lavapipe|softpipe|basic render', re.I)
INTEGRATED = re.compile(r'Intel(?!.*\bArc\b)|Radeon(\(TM\))?( RX)?( Vega \d+)?( \d+M)? Graphics', re.I)


def gpu_from_gles(text):
    """Name of the host GPU in the `GLES:` line of Android's `dumpsys SurfaceFlinger`, or ''."""
    marker = 'OpenGL ES Translator ('
    start = text.find(marker)
    if start < 0:
        return ''
    start += len(marker)
    depth = 1
    for position in range(start, len(text)):
        depth += {'(': 1, ')': -1}.get(text[position], 0)
        if depth == 0:
            # NVIDIA adds the bus and CPU features: "RTX 3050/PCIe/SSE2".
            return text[start:position].split('/PCIe')[0].strip()
    return ''


def gpu_kind(name):
    if not name:
        return ''
    if SOFTWARE.search(name):
        return 'software'
    return 'integrated' if INTEGRATED.search(name) else 'discrete'


def gpu_hint(name):
    """What to do when Android is not drawing on a discrete GPU."""
    kind = gpu_kind(name)
    if kind == 'software':
        return 'Android đang vẽ bằng CPU nên sẽ chậm. Dừng máy rồi chọn Đồ họa “GPU của máy”.'
    if kind == 'integrated':
        return ('Đây là GPU tích hợp. Nếu máy có card NVIDIA: mở NVIDIA Control Panel → Manage 3D settings → '
                'chọn High-performance NVIDIA processor, rồi dừng và chạy lại máy ảo.')
    return ''
