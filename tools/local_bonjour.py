#!/usr/bin/env python3
"""Publish a scanner on macOS, visible only on this computer."""
from contextlib import contextmanager
import ctypes as C
import select
import socket
from uuid import NAMESPACE_DNS, uuid5

K_DNS_SERVICE_INTERFACE_INDEX_LOCAL_ONLY = 0xFFFFFFFF

@contextmanager
def publish(port):
    name = "Canon MB5000 WSD"
    dns = C.CDLL("/usr/lib/libSystem.B.dylib")
    ref = C.c_void_p()
    callback_type = C.CFUNCTYPE(None, C.c_void_p, C.c_uint32, C.c_int32,
                               C.c_char_p, C.c_char_p, C.c_char_p)
    reports = []
    @callback_type
    def callback(_ref, _flags, error, _name, _regtype, _domain):
        reports.append(error)
    params = [b"txtvers=1", b"vers=2.0", b"rs=eSCL", b"pdl=image/jpeg",
              b"ty=Canon MB5000 WSD", b"cs=color", b"is=platen", b"duplex=F",
              ("uuid=" + str(uuid5(NAMESPACE_DNS, "canon-mb5000-wsd-local-test"))).encode()]
    txt = b"".join(bytes([len(k)]) + k for k in params)
    dns.DNSServiceRegister.argtypes = [C.POINTER(C.c_void_p), C.c_uint32, C.c_uint32,
                                      C.c_char_p, C.c_char_p, C.c_char_p, C.c_char_p,
                                      C.c_uint16, C.c_uint16, C.c_char_p, callback_type, C.c_void_p]
    dns.DNSServiceRegister.restype = C.c_int32
    dns.DNSServiceRefSockFD.argtypes = [C.c_void_p]
    dns.DNSServiceRefSockFD.restype = C.c_int
    dns.DNSServiceProcessResult.argtypes = [C.c_void_p]
    dns.DNSServiceProcessResult.restype = C.c_int32
    dns.DNSServiceRefDeallocate.argtypes = [C.c_void_p]
    dns.DNSServiceRefDeallocate.restype = None
    code = dns.DNSServiceRegister(C.byref(ref), 0, K_DNS_SERVICE_INTERFACE_INDEX_LOCAL_ONLY,
                                   name.encode(), b"_uscan._tcp", None, b"localhost.",
                                   socket.htons(port), len(txt), txt, callback, None)
    if code:
        raise RuntimeError(f"Local Bonjour registration failed: {code}")
    try:
        fd = dns.DNSServiceRefSockFD(ref)
        if fd < 0 or not select.select([fd], [], [], 7)[0]:
            raise RuntimeError("No Bonjour confirmation")
        if dns.DNSServiceProcessResult(ref) or reports != [0]:
            raise RuntimeError(f"Bonjour error: {reports}")
        print(f"Registered {name} on macOS local-only interface", flush=True)
        yield
    finally:
        dns.DNSServiceRefDeallocate(ref)
