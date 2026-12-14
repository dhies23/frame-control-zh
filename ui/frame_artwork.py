"""Bounded artwork inputs for Steam library canvas rendering."""
import struct
import time
import zlib

SLOTS = {'grid': (600, 900), 'wide': (920, 430), 'hero': (3840, 1240),
         'logo': (1280, 480), 'icon': (256, 256)}
SLOT_ORDER = ('grid', 'wide', 'hero', 'logo', 'icon')
SLOT_INFO = {
    'grid': {'slot': 'grid', 'label': 'Vertical cover (Grid)', 'width': 600, 'height': 900,
             'aspect': '2:3', 'description': 'Library grid tile'},
    'wide': {'slot': 'wide', 'label': 'Wide capsule', 'width': 920, 'height': 430,
             'aspect': '92:43', 'description': 'Recent games & header banner'},
    'hero': {'slot': 'hero', 'label': 'Hero background', 'width': 3840, 'height': 1240,
             'aspect': '96:31', 'description': 'Game details backdrop'},
    'logo': {'slot': 'logo', 'label': 'Logo', 'width': 1280, 'height': 480,
             'aspect': '8:3', 'description': 'Transparent title overlay'},
    'icon': {'slot': 'icon', 'label': 'Icon', 'width': 256, 'height': 256,
             'aspect': '1:1', 'description': 'Small list & shortcut icon'},
}
MAX_IMAGE = 12 * 1024 * 1024
MAX_PIXELS = 4096 * 4096  # a 4K screenshot; Chromium decodes it on the Frame
MAX_SIDE = 8192
MAX_GIF_SIDE = 4096
PNG = b'\x89PNG\r\n\x1a\n'


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))


PNG_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}


def png_size(data):
    """IHDR dimensions of a PNG of any bit depth or interlace; Steam's Chromium decodes the pixels."""
    if (not isinstance(data, bytes) or not data.startswith(PNG) or len(data) < 33 or
            data[12:16] != b'IHDR' or struct.unpack_from('>I', data, 8)[0] != 13):
        raise ValueError('invalid PNG header')
    if zlib.crc32(data[12:29]) != struct.unpack_from('>I', data, 29)[0]:
        raise ValueError('invalid PNG checksum')
    w, h, depth, color, compression, filter_method, interlace = struct.unpack_from('>IIBBBBB', data, 16)
    if depth not in PNG_DEPTHS.get(color, ()) or compression != 0 or filter_method != 0 or interlace not in (0, 1):
        raise ValueError('unsupported PNG encoding')
    if not w or not h or w * h > MAX_PIXELS or w > 8192 or h > 8192:
        raise ValueError('PNG dimensions exceed limits')
    return w, h


def _gif_blocks(data, pos):
    """Position after a run of GIF data sub-blocks and its terminator."""
    while True:
        if pos >= len(data):
            raise ValueError('truncated GIF')
        size = data[pos]
        pos += 1 + size
        if not size:
            return pos


def gif_frame(data):
    """A GIF's first frame as a minimal single-frame GIF, so no frame count or oversized frame
    reaches the Frame's Chromium. Raises ValueError for anything malformed or out of bounds."""
    if not isinstance(data, bytes) or data[:6] not in (b'GIF87a', b'GIF89a') or len(data) < 13:
        raise ValueError('invalid GIF')
    sw, sh, flags = struct.unpack_from('<HHB', data, 6)
    if not sw or not sh or sw * sh > MAX_PIXELS or max(sw, sh) > 4096:
        raise ValueError('artwork GIF has unsupported dimensions')
    pos = 13 + (3 << ((flags & 7) + 1) if flags & 0x80 else 0)
    head, control = data[:pos], b''
    if len(head) != pos:
        raise ValueError('truncated GIF')
    while True:
        if pos >= len(data):
            raise ValueError('truncated GIF')
        if data[pos] == 0x21 and pos + 1 < len(data):  # extension: keep the frame's graphic control
            end = _gif_blocks(data, pos + 2)
            if data[pos + 1] == 0xf9 and end - pos == 8 and data[pos + 2] == 4:  # GIF89a: fixed 4-byte payload
                control = data[pos:end]
            pos = end
        elif data[pos] == 0x2c and pos + 10 <= len(data):  # the first image
            x, y, w, h, local = struct.unpack_from('<HHHHB', data, pos + 1)
            if not w or not h or x + w > sw or y + h > sh:
                raise ValueError('artwork GIF frame exceeds its screen')
            if not flags & 0x80 and not local & 0x80:
                raise ValueError('GIF has no colour table')
            start = pos
            pos += 10 + (3 << ((local & 7) + 1) if local & 0x80 else 0)
            if pos >= len(data) or not 2 <= data[pos] <= 8:  # the LZW minimum code size
                raise ValueError('invalid GIF image data')
            end = _gif_blocks(data, pos + 1)
            if end - pos <= 2:  # code size then the terminator: no pixels at all
                raise ValueError('invalid GIF image data')
            return head + control + data[start:end] + b'\x3b'
        else:
            raise ValueError('invalid GIF block')


def jpeg_size(data):
    """SOF dimensions of a JPEG without an image library; raises ValueError if invalid or out of bounds."""
    if not isinstance(data, bytes) or not data.startswith(b'\xff\xd8'):
        raise ValueError('invalid JPEG header')
    pos = 2
    while pos + 2 <= len(data) and data[pos] == 255:
        while pos < len(data) and data[pos] == 255:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in (0x00, 0xd8, 0xd9, 0xda):
            break
        if marker == 0x01 or 0xd0 <= marker <= 0xd7:
            continue
        if pos + 2 > len(data):
            break
        size = struct.unpack_from('>H', data, pos)[0]
        if size < 2 or pos + size > len(data):
            break
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc) and size >= 8:
            h, w = struct.unpack_from('>HH', data, pos + 3)
            if not w or not h or w * h > MAX_PIXELS or max(w, h) > MAX_SIDE:
                raise ValueError('JPEG dimensions exceed limits')
            return w, h
        pos += size
    raise ValueError('invalid JPEG header')


def validate_slot(slot):
    if not isinstance(slot, str) or slot not in SLOTS:
        raise ValueError(f'Unknown artwork slot {slot!r}; choose one of {", ".join(SLOT_ORDER)}')
    return slot


def validate_custom_image(data):
    """Strictly validate user-uploaded custom artwork bytes.

    Returns (ext, width, height, normalized_bytes) or raises ValueError with an actionable message."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError('Image file is empty. Upload a PNG, JPEG, or GIF image.')
    data = bytes(data)
    if len(data) > MAX_IMAGE:
        mib = len(data) / (1024 * 1024)
        raise ValueError(f'Image is too large ({mib:.1f} MiB). Maximum file size is {MAX_IMAGE // (1024 * 1024)} MiB.')
    if data.startswith(PNG):
        try:
            w, h = png_size(data)
        except ValueError as e:
            if 'dimensions' in str(e):
                raise ValueError(f'PNG dimensions exceed limits (max {MAX_SIDE}px per side and 4096×4096 total pixels).') from e
            raise ValueError(f'Invalid PNG image: {e}.') from e
        return 'png', w, h, data
    if data[:6] in (b'GIF87a', b'GIF89a'):
        try:
            normalized = gif_frame(data)
        except ValueError as e:
            if 'dimensions' in str(e):
                raise ValueError(f'GIF dimensions exceed limits (max {MAX_GIF_SIDE}px per side and 4096×4096 total pixels).') from e
            raise ValueError(f'Invalid GIF image: {e}.') from e
        sw, sh = struct.unpack_from('<HH', normalized, 6)
        return 'gif', sw, sh, normalized
    if data.startswith(b'\xff\xd8'):
        try:
            w, h = jpeg_size(data)
        except ValueError as e:
            if 'dimensions' in str(e):
                raise ValueError(f'JPEG dimensions exceed limits (max {MAX_SIDE}px per side and 4096×4096 total pixels).') from e
            raise ValueError('Invalid or corrupted JPEG image.') from e
        return 'jpg', w, h, data
    raise ValueError('Unsupported image format. Upload a PNG, JPEG, or GIF image (max 12 MiB).')


def image_type(data):
    if not isinstance(data, bytes) or len(data) > MAX_IMAGE:
        raise ValueError('artwork must be image bytes or an HTTP(S) URL, at most 12 MiB')
    if data.startswith(PNG):
        png_size(data)
        return 'png'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        gif_frame(data)
        return 'gif'
    if data.startswith(b'\xff\xd8'):
        try:
            jpeg_size(data)
            return 'jpg'
        except ValueError:
            pass
    raise ValueError('artwork must be a supported PNG, JPEG or GIF')


def fetch(value, deadline=None):
    if isinstance(value, str):
        from apk_sources import _images
        # Public addresses only, at most three redirects, within the overall deadline.
        value = _images.fetch(value, deadline=deadline, limit=MAX_IMAGE)[0]
    kind = image_type(value)
    return kind, gif_frame(value) if kind == 'gif' else value


def prepare(label, icon_png=None, artwork=None, budget=90, custom=None, use_provider=True):
    """Gather inputs; the Frame's Chromium canvas renders every final slot.

    Every source is optional: any failure falls back to generated art, within budget seconds overall.
    Slots supplied in `custom` are user-uploaded overrides: source art and SteamGridDB never replace them."""
    import frame_steamgriddb
    artwork = {} if artwork is None else artwork
    allowed = set(SLOTS) | {'banner', 'feature_graphic', 'screenshots', 'screenshot'}
    if not isinstance(artwork, dict) or set(artwork) - allowed:
        raise ValueError('unknown artwork slot')
    custom = {} if custom is None else custom
    if not isinstance(custom, dict) or set(custom) - set(SLOTS):
        raise ValueError('unknown custom artwork slot')
    deadline = time.monotonic() + budget
    supplied, warnings = {}, []

    def get(value):
        try:
            return fetch(value, deadline)
        except Exception:  # an optional source never blocks the install; generated art covers it
            return None

    custom_images = {}
    for slot, value in custom.items():
        if value is None:
            continue
        image = get(value)
        if image:
            custom_images[slot] = image
        else:
            warnings.append('Custom ' + slot + ' unavailable; using fallback art')

    for slot, value in artwork.items():
        if slot in custom_images:
            continue
        values = value if slot == 'screenshots' and isinstance(value, (list, tuple)) else [value]
        for candidate in values[:4]:
            image = get(candidate)
            if image:
                supplied['screenshot' if slot == 'screenshots' else slot] = image
                break
        else:
            warnings.append('Source ' + slot + ' unavailable; using fallback art')
    if 'icon' not in supplied and 'icon' not in custom_images and icon_png:
        image = get(icon_png)
        if image:
            supplied['icon'] = image
    if use_provider and (set(SLOTS) - set(custom_images)):
        try:
            provider, provider_warnings = frame_steamgriddb.lookup(label, deadline)
        except Exception:
            provider, provider_warnings = {}, ['SteamGridDB unavailable; using source or generated art']
        if not isinstance(provider, dict):
            provider = {}
        if isinstance(provider_warnings, (list, tuple)):
            warnings.extend(str(w) for w in provider_warnings)
        for slot, value in provider.items():
            if slot not in SLOTS or slot in custom_images:
                continue
            image = get(value)
            if image:
                supplied[slot] = image
            else:
                warnings.append('SteamGridDB ' + slot + ' download failed; using fallback art')
    supplied.update(custom_images)
    return supplied, warnings
