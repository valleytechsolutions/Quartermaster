"""The CardputerZero screen: a 320x170 RGB565 framebuffer."""

import fcntl
import mmap
import os
import struct

FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602
_HIGH_RED = [v & 0xF8 for v in range(256)]
_HIGH_GREEN = [v >> 5 for v in range(256)]
_LOW_GREEN = [v << 3 & 0xE0 for v in range(256)]
_LOW_BLUE = [v >> 3 for v in range(256)]


def to_rgb565(img):
    """The picture as the screen takes it, made with Pillow alone. It never touches numpy, which the alert tones
    load on their own thread: a frame drawn while that import is still running would fail."""
    from PIL import Image, ImageChops
    r, g, b = img.convert("RGB").split()
    high = ImageChops.add(r.point(_HIGH_RED), g.point(_HIGH_GREEN))
    low = ImageChops.add(g.point(_LOW_GREEN), b.point(_LOW_BLUE))
    return Image.merge("LA", (low, high)).tobytes()


def _fixed_info(data, word_size=None):
    """Read the fields needed from Linux's 32-bit or 64-bit fb_fix_screeninfo.

    smem_start is an unsigned long, but smem_len and line_length are always uint32.
    The three uint16 pan fields before line_length also leave two bytes of padding.
    """
    word_size = struct.calcsize("L") if word_size is None else word_size
    return (struct.unpack_from("I", data, 16 + word_size)[0],
            struct.unpack_from("I", data, 40 + word_size)[0])


class FramebufferDisplay:
    def __init__(self, device=None):
        self.device = device or os.environ.get("APPLAUNCH_LINUX_FBDEV_DEVICE", "/dev/fb0")
        self.fd = os.open(self.device, os.O_RDWR)
        try:
            var = bytearray(160)
            fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, var)
            self.width, self.height, _, _, xoffset, yoffset, self.bpp = struct.unpack_from("7I", var, 0)
            # 80 bytes on a 64-bit kernel, 68 on a 32-bit kernel. Supply the complete
            # structure, even though the app only reads its memory size and stride.
            fix = bytearray(80)
            fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, fix)
            self.size, self.stride = _fixed_info(fix)
            if self.bpp != 16:
                raise OSError("Expected a 16-bit framebuffer")
            self._row = self.width * 2
            self._offset = yoffset * self.stride + xoffset * 2
            if not self.width or not self.height or (xoffset + self.width) * 2 > self.stride or \
                    self._offset + (self.height - 1) * self.stride + self._row > self.size:
                raise OSError("Framebuffer visible area is outside its memory")
            self.map = mmap.mmap(self.fd, self.size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
            self._last = None
        except Exception:
            os.close(self.fd)
            raise

    def show(self, img):
        if img.size != (self.width, self.height):
            img = img.resize((self.width, self.height))
        data = to_rgb565(img)
        if data == self._last and self._matches(data):
            return
        self._last = None
        self._write(data)
        self._last = data

    def _matches(self, data):
        """The framebuffer is shared with the launcher: cached pixels may have been overwritten."""
        if self.stride == self._row:
            self.map.seek(self._offset)
            return self.map.read(len(data)) == data
        for y in range(self.height):
            self.map.seek(self._offset + y * self.stride)
            if self.map.read(self._row) != data[y * self._row:(y + 1) * self._row]:
                return False
        return True

    def _write(self, data):
        if self.stride == self._row:
            self.map.seek(self._offset)
            self.map.write(data)
        else:
            for y in range(self.height):
                self.map.seek(self._offset + y * self.stride)
                self.map.write(data[y * self._row:(y + 1) * self._row])

    def close(self):
        if self.fd is None:
            return
        try:
            try:
                self._write(b"\x00" * (self._row * self.height))
            finally:
                self.map.close()
        finally:
            fd, self.fd = self.fd, None
            self._last = None
            os.close(fd)
