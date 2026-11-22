#!/usr/bin/env python3
"""Capture the X11 root window on DISPLAY as a PNG written to stdout."""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct
import sys
import zlib

ZPixmap = 2
AllPlanes = ctypes.c_ulong(-1).value


class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.POINTER(ctypes.c_ubyte)),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png(width: int, height: int, rgb_rows: list[bytes]) -> bytes:
    raw = b"".join(b"\x00" + row for row in rgb_rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=6))
        + _png_chunk(b"IEND", b"")
    )


def _mask_shift(mask: int) -> int:
    shift = 0
    while mask and (mask & 1) == 0:
        mask >>= 1
        shift += 1
    return shift


def capture_png(display_name: str | None = None) -> bytes:
    lib_path = ctypes.util.find_library("X11")
    if not lib_path:
        raise RuntimeError("libX11 not found")
    x11 = ctypes.CDLL(lib_path)

    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XGetWindowAttributes.restype = ctypes.c_int
    x11.XGetWindowAttributes.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(XWindowAttributes),
    ]
    x11.XGetImage.restype = ctypes.POINTER(XImage)
    x11.XGetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
    ]
    x11.XDestroyImage.argtypes = [ctypes.POINTER(XImage)]

    raw_name = None if display_name is None else display_name.encode()
    dpy = x11.XOpenDisplay(raw_name)
    if not dpy:
        raise RuntimeError(f"cannot open display {display_name or os.environ.get('DISPLAY')}")
    try:
        root = x11.XDefaultRootWindow(dpy)
        attrs = XWindowAttributes()
        if not x11.XGetWindowAttributes(dpy, root, ctypes.byref(attrs)):
            raise RuntimeError("XGetWindowAttributes failed")
        width, height = int(attrs.width), int(attrs.height)
        if width <= 0 or height <= 0:
            raise RuntimeError(f"invalid root size {width}x{height}")

        img_ptr = x11.XGetImage(dpy, root, 0, 0, width, height, AllPlanes, ZPixmap)
        if not img_ptr:
            raise RuntimeError("XGetImage failed")
        try:
            img = img_ptr.contents
            bpp = img.bits_per_pixel // 8
            stride = img.bytes_per_line
            buf = ctypes.string_at(img.data, stride * height)
            r_shift = _mask_shift(img.red_mask)
            g_shift = _mask_shift(img.green_mask)
            b_shift = _mask_shift(img.blue_mask)

            # Fast path for standard 32bpp little-endian BGRX (Xvfb default)
            rows: list[bytes] = []
            if bpp == 4 and img.byte_order == 0 and img.red_mask == 0xFF0000 and img.green_mask == 0x00FF00 and img.blue_mask == 0x0000FF:
                row_bytes = width * 4
                for y in range(height):
                    line = buf[y * stride : y * stride + row_bytes]
                    rgb = bytearray(width * 3)
                    rgb[0::3] = line[2::4]
                    rgb[1::3] = line[1::4]
                    rgb[2::3] = line[0::4]
                    rows.append(bytes(rgb))
            elif bpp in (3, 4):
                r_mask, g_mask, b_mask = img.red_mask, img.green_mask, img.blue_mask
                byteorder = "little" if img.byte_order == 0 else "big"
                for y in range(height):
                    base = y * stride
                    rgb = bytearray(width * 3)
                    out_i = 0
                    for x in range(width):
                        off = base + x * bpp
                        px = int.from_bytes(buf[off : off + bpp], byteorder)
                        rgb[out_i] = (px & r_mask) >> r_shift
                        rgb[out_i + 1] = (px & g_mask) >> g_shift
                        rgb[out_i + 2] = (px & b_mask) >> b_shift
                        out_i += 3
                    rows.append(bytes(rgb))
            else:
                raise RuntimeError(f"unsupported XImage bpp={img.bits_per_pixel}")
            return encode_png(width, height, rows)
        finally:
            x11.XDestroyImage(img_ptr)
    finally:
        x11.XCloseDisplay(dpy)


def main() -> int:
    try:
        png = capture_png()
        sys.stdout.buffer.write(png)
        sys.stdout.buffer.flush()
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
