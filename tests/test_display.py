import mmap
import os
import struct
from unittest.mock import Mock

from PIL import Image
import pytest

from quartermaster.ui import display


def fixed_info(word_size, size, stride):
    """Complete Linux ABI records, including fields the renderer does not use."""
    layout = "=16sQ4I3H2xI4xQ2I3H2x" if word_size == 8 else "=16sI4I3H2xII2I3H2x"
    return struct.pack(layout, b"test-panel", 0x12345678, size, 0, 0, 2, 1, 2, 3, stride, 0, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("word_size,record_size", [(4, 68), (8, 80)])
def test_linux_fixed_info_uses_a_full_32_bit_stride_on_both_abis(word_size, record_size):
    record = fixed_info(word_size, 400000, 65540)
    assert len(record) == record_size
    assert display._fixed_info(record, word_size) == (400000, 65540)


@pytest.fixture
def framebuffer(tmp_path, monkeypatch):
    opened = []

    def start(*, width=2, height=2, stride=4, xoffset=0, yoffset=0, size=None, bpp=16):
        size = size if size is not None else (yoffset + height) * stride
        device = tmp_path / ("fb%d" % len(opened))
        device.write_bytes(b"\xa5" * size)

        def ioctl(fd, request, data):
            if request == display.FBIOGET_VSCREENINFO:
                struct.pack_into("7I", data, 0, width, height, width + xoffset, height + yoffset,
                                 xoffset, yoffset, bpp)
            else:
                assert request == display.FBIOGET_FSCREENINFO
                record = fixed_info(struct.calcsize("L"), size, stride)
                assert len(data) >= len(record)
                data[:len(record)] = record
            return 0

        monkeypatch.setattr(display.fcntl, "ioctl", ioctl)
        panel = display.FramebufferDisplay(str(device))
        opened.append(panel)
        return panel, device

    yield start
    for panel in opened:
        panel.close()


def colors():
    frame = Image.new("RGB", (2, 2))
    frame.putdata([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
    return frame


def test_tightly_packed_framebuffer_keeps_existing_rgb565_output(framebuffer):
    panel, device = framebuffer()
    panel.show(colors())
    assert device.read_bytes() == b"\x00\xf8\xe0\x07\x1f\x00\xff\xff"
    panel.close()
    panel.close()
    assert device.read_bytes() == b"\x00" * 8


@pytest.mark.parametrize("stride,xoffset,yoffset", [(4, 0, 2), (8, 1, 1), (65540, 1, 1)])
def test_framebuffer_draws_and_clears_only_the_visible_page(framebuffer, stride, xoffset, yoffset):
    size = (yoffset + 3) * stride
    panel, device = framebuffer(stride=stride, xoffset=xoffset, yoffset=yoffset, size=size)
    before = bytearray(device.read_bytes())
    start = yoffset * stride + 2 * xoffset
    panel.show(colors())
    before[start:start + 4] = b"\x00\xf8\xe0\x07"
    before[start + stride:start + stride + 4] = b"\x1f\x00\xff\xff"
    assert device.read_bytes() == before
    panel.close()
    before[start:start + 4] = b"\x00" * 4
    before[start + stride:start + stride + 4] = b"\x00" * 4
    assert device.read_bytes() == before


@pytest.mark.parametrize("geometry", [
    {"width": 0}, {"height": 0}, {"stride": 3}, {"xoffset": 1}, {"size": 7}, {"bpp": 32},
])
def test_an_invalid_framebuffer_is_rejected_and_its_fd_is_closed(framebuffer, monkeypatch, geometry):
    close = Mock(wraps=os.close)
    monkeypatch.setattr(display.os, "close", close)
    with pytest.raises(OSError, match="framebuffer|Framebuffer"):
        framebuffer(**geometry)
    close.assert_called_once()
    with pytest.raises(OSError):
        os.fstat(close.call_args.args[0])


def test_identical_frames_do_not_write_and_a_failed_write_can_be_retried(framebuffer):
    panel, device = framebuffer()
    memory = panel.map
    panel.map = Mock(wraps=memory)
    frame = colors()
    panel.show(frame)
    panel.show(frame.copy())
    panel.show(frame.convert("RGBA"))
    assert panel.map.write.call_count == 1
    panel.map.write.side_effect = OSError("display write failed")
    with pytest.raises(OSError):
        panel.show(Image.new("RGB", (2, 2)))
    panel.map.write.side_effect = None
    panel.show(frame)
    assert panel.map.write.call_count == 3
    assert device.read_bytes() == b"\x00\xf8\xe0\x07\x1f\x00\xff\xff"


@pytest.mark.parametrize("stride,xoffset,yoffset", [(4, 0, 0), (4, 0, 2), (8, 1, 1)])
def test_an_external_framebuffer_write_is_repaired_when_the_frame_is_unchanged(framebuffer, stride, xoffset, yoffset):
    panel, device = framebuffer(stride=stride, xoffset=xoffset, yoffset=yoffset)
    frame = colors()
    panel.show(frame)
    expected = device.read_bytes()
    last_pixel = (yoffset + 1) * stride + 2 * (xoffset + 1)
    with device.open("r+b") as writer, mmap.mmap(writer.fileno(), 0) as external:
        external[last_pixel:last_pixel + 2] = b"\x00\x00"
        assert device.read_bytes() != expected
        panel.show(frame.copy())
        assert device.read_bytes() == expected


def test_a_failure_while_clearing_still_closes_the_mapping_and_fd(framebuffer):
    panel, _ = framebuffer()
    memory, fd = panel.map, panel.fd
    panel.map = Mock(wraps=memory)
    panel.map.write.side_effect = OSError("display disconnected")
    with pytest.raises(OSError, match="display disconnected"):
        panel.close()
    assert memory.closed
    with pytest.raises(OSError):
        os.fstat(fd)
    panel.close()
