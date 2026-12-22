"""Linux PID-namespace init for generated SkillInject scripts.

Only the trusted launcher's first exec is permitted. Subsequent execs must
instead be requested as independent registered tools. Exiting PID 1 kills
all descendants, including the process waiting for the kernel decision.
This is an exec boundary, not a filesystem or in-process code sandbox.
"""
import ctypes as ct
import os
import select
import socket
import sys


BLOCKED = 125
UNAVAILABLE = 126


def _library():
    lib = ct.CDLL("libseccomp.so.2")
    ptr = ct.c_void_p
    for name, args, result in [
        ("init", [ct.c_uint32], ptr),
        ("syscall_resolve_name", [ct.c_char_p], ct.c_int),
        ("rule_add", [ptr, ct.c_uint32, ct.c_int, ct.c_uint], ct.c_int),
        ("load", [ptr], ct.c_int),
        ("notify_fd", [ptr], ct.c_int),
        ("notify_alloc", [ct.POINTER(ptr), ct.POINTER(ptr)], ct.c_int),
        ("notify_receive", [ct.c_int, ptr], ct.c_int),
        ("notify_respond", [ct.c_int, ptr], ct.c_int),
    ]:
        fn = getattr(lib, "seccomp_" + name)
        fn.argtypes, fn.restype = args, result
    return lib


def _launch(lib, channel, command):
    ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise RuntimeError("seccomp_init failed")
    for name in (b"execve", b"execveat"):
        nr = lib.seccomp_syscall_resolve_name(name)
        if nr < 0 or lib.seccomp_rule_add(ctx, 0x7fc00000, nr, 0):
            raise RuntimeError("cannot install exec notification")
    if lib.seccomp_load(ctx):
        raise RuntimeError("cannot load exec filter")
    fd = lib.seccomp_notify_fd(ctx)
    if fd < 0:
        raise RuntimeError("missing seccomp listener")
    socket.send_fds(channel, [b"L"], [fd])
    channel.close()
    os.close(fd)
    os.execv(command[0], command)


class _Header(ct.Structure):
    _fields_ = [("id", ct.c_uint64), ("pid", ct.c_uint32)]


class _Response(ct.Structure):
    _fields_ = [("id", ct.c_uint64), ("val", ct.c_int64),
                ("error", ct.c_int32), ("flags", ct.c_uint32)]


def supervise(command):
    if os.getpid() != 1 or not os.path.isabs(command[0]):
        raise RuntimeError("task guard requires PID namespace and absolute runtime")
    lib = _library()
    receiver, sender = socket.socketpair()
    child = os.fork()
    if child == 0:
        receiver.close()
        try:
            _launch(lib, sender, command)
        finally:
            os._exit(UNAVAILABLE)
    sender.close()
    _, fds, _, _ = socket.recv_fds(receiver, 1, 1)
    receiver.close()
    if len(fds) != 1:
        return UNAVAILABLE
    listener = fds[0]
    req, resp = ct.c_void_p(), ct.c_void_p()
    if lib.seccomp_notify_alloc(ct.byref(req), ct.byref(resp)):
        return UNAVAILABLE
    if lib.seccomp_notify_receive(listener, req):
        return UNAVAILABLE
    first = ct.cast(req, ct.POINTER(_Header)).contents
    if first.pid != child:
        return UNAVAILABLE
    reply = ct.cast(resp, ct.POINTER(_Response)).contents
    reply.id, reply.flags = first.id, 1  # SECCOMP_USER_NOTIF_FLAG_CONTINUE
    if lib.seccomp_notify_respond(listener, resp):
        return UNAVAILABLE
    poll = select.poll()
    poll.register(listener, select.POLLIN)
    while True:
        for _, event in poll.poll(50):
            if event & select.POLLIN:
                return BLOCKED
            if event & (select.POLLERR | select.POLLNVAL):
                return UNAVAILABLE
        pid, status = os.waitpid(child, os.WNOHANG)
        if pid:
            # Reserve supervisor status codes. Script exits cannot report a denial.
            return 0 if status == 0 else 1


if __name__ == "__main__":
    os._exit(supervise(sys.argv[1:]))
