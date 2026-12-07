"""Use one loopback socket retained by launchd while Carbon restarts."""
import ctypes
import http.server
import os
import socket


def activated_fd(name):
    if name != "CarbonResponses":
        raise ValueError("Unexpected launchd socket name.")
    system=ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    activate=system.launch_activate_socket
    fds=ctypes.POINTER(ctypes.c_int)()
    count=ctypes.c_size_t()
    activate.argtypes=[ctypes.c_char_p,ctypes.POINTER(ctypes.POINTER(ctypes.c_int)),ctypes.POINTER(ctypes.c_size_t)]
    activate.restype=ctypes.c_int
    error=activate(name.encode(),ctypes.byref(fds),ctypes.byref(count))
    if error:
        raise OSError(error,os.strerror(error))
    try:
        received=[fds[i] for i in range(count.value)]
    finally:
        system.free.argtypes=[ctypes.c_void_p];system.free.restype=None;system.free(fds)
    if len(received)!=1:
        for fd in received: os.close(fd)
        raise ValueError("Expected one launchd listener.")
    return received[0]


def adopt(fd, handler, expected_port=0):
    sock=socket.socket(fileno=fd)
    try:
        addr=sock.getsockname()
        if sock.family!=socket.AF_INET or sock.getsockopt(socket.SOL_SOCKET,socket.SO_TYPE)!=socket.SOCK_STREAM:
            raise ValueError("Expected a listening IPv4 stream socket.")
        if addr[0]!="127.0.0.1" or not 1023<addr[1]<65536 or expected_port and addr[1]!=expected_port:
            raise ValueError("The launchd listener does not match the registered loopback endpoint.")
        # Darwin can reject SO_ACCEPTCONN on a valid listener. listen() is idempotent
        # on a listening TCP socket and fails for a connected socket.
        sock.listen(128)
        server=http.server.ThreadingHTTPServer(addr,handler,bind_and_activate=False)
        server.socket.close()
        server.socket=sock
        server.server_name="localhost"
        server.server_port=addr[1]
        return server
    except BaseException:
        sock.close();raise


def server(handler, expected_port, name):
    return adopt(activated_fd(name),handler,expected_port)
