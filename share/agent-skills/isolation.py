"""Sandbox the fixed worker before reading its input. No permissive fallback."""
import errno
import os
from pathlib import Path
import shutil
import sys

ENV = {'PATH': '/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin', 'LC_ALL': 'C', 'HOME': '/var/empty'}
GIT = '/usr/bin/git'
RG = shutil.which('rg', path=ENV['PATH'])
PROFILE = '(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal "/dev/null"))'


def worker_command():
    cmd = [sys.executable, '-IB', str(Path(__file__).with_name('engine.py'))]
    if sys.platform == 'darwin':
        return ['/usr/bin/sandbox-exec', '-p', PROFILE, *cmd]
    if sys.platform == 'linux':
        return cmd
    raise ValueError('requires macOS sandbox-exec or Linux Landlock and libseccomp')


def confine_linux():
    """Landlock ABI 3+ denies filesystem changes; seccomp denies new sockets."""
    import ctypes as c
    import platform
    if platform.machine() not in ('x86_64', 'aarch64', 'riscv64') or c.sizeof(c.c_void_p) != 8:
        raise ValueError('unsupported Linux syscall architecture')
    libc = c.CDLL(None, use_errno=True)
    sec = c.CDLL('libseccomp.so.2', use_errno=True)
    create, add, restrict = 444, 445, 446  # Linux UAPI landlock_* on the architectures above
    abi = libc.syscall(create, None, 0, 1)
    if abi < 3 or libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError('requires Landlock ABI >=3 and no_new_privs')
    # WRITE_FILE, REMOVE_DIR through MAKE_SYM, REFER and TRUNCATE. Reads and exec remain available.
    mask = c.c_uint64((1 << 1) | sum(1 << i for i in range(4, 15)))
    rules = libc.syscall(create, c.byref(mask), c.sizeof(mask), 0)
    if rules < 0:
        raise OSError('cannot create Landlock ruleset')
    try:
        class PathRule(c.Structure):
            _fields_ = [('allowed_access', c.c_uint64), ('parent_fd', c.c_int32)]
        with open('/dev/null', 'rb') as null:
            rule = PathRule((1 << 1) | (1 << 14), null.fileno())
            if libc.syscall(add, rules, 1, c.byref(rule), 0) or libc.syscall(restrict, rules, 0):
                raise OSError('cannot enforce read-only worker')
    finally:
        os.close(rules)

    sec.seccomp_init.restype = c.c_void_p
    sec.seccomp_init.argtypes = [c.c_uint32]
    sec.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
    sec.seccomp_load.argtypes = sec.seccomp_release.argtypes = [c.c_void_p]
    sec.seccomp_release.restype = None
    ctx = sec.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError('cannot create seccomp filter')
    try:
        # No sockets are inherited by the worker; deny creation, async I/O bypass and namespace changes.
        for call in (b'socket', b'socketpair', b'connect', b'io_uring_setup', b'mount', b'unshare', b'setns'):
            number = sec.seccomp_syscall_resolve_name(call)
            if number < 0 or sec.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, number, 0):
                raise OSError('cannot configure seccomp')
        if sec.seccomp_load(ctx):
            raise OSError('cannot enforce seccomp')
    finally:
        sec.seccomp_release(ctx)
