"""端到端加密（Mac ↔ 配对的设备）：中继（Cloudflare）只见密文。

只用系统自带的东西：AES-256-CTR 用 macOS 的 CommonCrypto（ctypes），HMAC-SHA256 用标准库；先加密后认证。
浏览器那边用 WebCrypto 做同样的事（relay/public/e2e.js），两边互通由测试核对。

密钥：配对时 Mac 为每台设备生成 32 字节主密钥，放在二维码网址的 # 后面交给设备（# 后面不会发给服务器）。
  加密密钥 = HMAC(主密钥, "hub-e2e enc")；认证密钥 = HMAC(主密钥, "hub-e2e mac")。
信封：版本 1 字节 | iv 16 字节（前 8 随机、后 8 为 0：计数器只在低 64 位走，两边实现一致）| 密文 | 标签 32 字节
  标签 = HMAC(认证密钥, 版本 | aad 长度(2) | aad | iv | 密文)；aad 不随信封发送，收方按方向和设备号自己拼
  （"m2d:<设备>" / "d2m:<设备>"），防止把消息反射回去或串到别的设备。
明文：头长度(4) | 头（JSON）| 正文（字节，可空：终端输出、文件块）。
"""
import base64
import ctypes
import hashlib
import hmac
import json
import os
import struct

VERSION = 1
_cc = ctypes.CDLL("/usr/lib/system/libcommonCrypto.dylib")
_ENC, _CTR, _AES, _NOPAD, _CTR_BE = 0, 4, 0, 0, 2
_cc.CCCryptorCreateWithMode.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
                                        ctypes.c_size_t, ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
_cc.CCCryptorCreateWithMode.restype = ctypes.c_int32
_cc.CCCryptorUpdate.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
                                ctypes.POINTER(ctypes.c_size_t)]
_cc.CCCryptorUpdate.restype = ctypes.c_int32
_cc.CCCryptorRelease.argtypes = [ctypes.c_void_p]


class BadMessage(Exception):
    pass


def _ctr(key, iv, data):
    if not data:
        return b""
    ref = ctypes.c_void_p()
    st = _cc.CCCryptorCreateWithMode(_ENC, _CTR, _AES, _NOPAD, iv, key, len(key), None, 0, 0, _CTR_BE, ctypes.byref(ref))
    if st != 0:
        raise RuntimeError(f"CommonCrypto 创建失败 {st}")
    try:
        out = ctypes.create_string_buffer(len(data))
        moved = ctypes.c_size_t()
        st = _cc.CCCryptorUpdate(ref, data, len(data), out, len(data), ctypes.byref(moved))
        if st != 0:
            raise RuntimeError(f"CommonCrypto 加密失败 {st}")
        return out.raw[:moved.value]
    finally:
        _cc.CCCryptorRelease(ref)


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Box:
    def __init__(self, key):
        if len(key) != 32:
            raise ValueError("主密钥要 32 字节")
        self.ek = hmac.new(key, b"hub-e2e enc", hashlib.sha256).digest()
        self.mk = hmac.new(key, b"hub-e2e mac", hashlib.sha256).digest()

    def _tag(self, aad, iv, ct):
        return hmac.new(self.mk, bytes([VERSION]) + struct.pack(">H", len(aad)) + aad + iv + ct, hashlib.sha256).digest()

    def seal(self, aad, plaintext):
        iv = os.urandom(8) + bytes(8)
        ct = _ctr(self.ek, iv, plaintext)
        return bytes([VERSION]) + iv + ct + self._tag(aad, iv, ct)

    def open(self, aad, env):
        if len(env) < 49 or env[0] != VERSION:
            raise BadMessage("格式不对")
        iv, ct, tag = env[1:17], env[17:-32], env[-32:]
        if iv[8:] != bytes(8) or not hmac.compare_digest(tag, self._tag(aad, iv, ct)):
            raise BadMessage("认证失败")
        return _ctr(self.ek, iv, ct)


def pack(head, body=b""):
    h = json.dumps(head, ensure_ascii=False, separators=(",", ":")).encode()
    return struct.pack(">I", len(h)) + h + body


def unpack(pt):
    if len(pt) < 4:
        raise BadMessage("太短")
    n = struct.unpack(">I", pt[:4])[0]
    if n > len(pt) - 4:
        raise BadMessage("头长度不对")
    try:
        head = json.loads(pt[4:4 + n])
    except ValueError:
        raise BadMessage("头不是 JSON")
    if not isinstance(head, dict):
        raise BadMessage("头不是对象")
    return head, pt[4 + n:]
